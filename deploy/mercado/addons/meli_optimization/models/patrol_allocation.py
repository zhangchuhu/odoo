"""Classify a verified variant, then reserve one intact composition gallery."""
from collections import Counter
from datetime import timedelta
from uuid import uuid4

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from ..domain import media_store
from ..domain.patrol_allocation import CATEGORY_CODES, category_code, category_evidence, rank_groups
from ..domain.visual_ranking import metric_bounds
from . import optimization
from .garment_generation import _check_image, _id
from .optimization import ExactJson, PREFIX, bounded
from .patrol_policy import _identity
from .patrol_run import ACTIVE_LINES, LINE
from .patrol_usage import USAGE, _object, _ref


_FACTS_GUARD = object()


class PatrolFactsTask(models.Model):
    _inherit = PREFIX + 'task'

    @api.model_create_multi
    def create(self, vals_list):
        # The worker may read a verified reference from another company-owned
        # case. A browser must never be able to supply that list of images.
        if self.env.context.get('_patrol_facts_guard') is not _FACTS_GUARD:
            default = self.env.context.get('default_payload')
            if any('patrol_images' in _object(v.get('payload', default)) for v in vals_list):
                raise AccessError('巡检分类图片由系统核验')
        return super().create(vals_list)


class AllocationLine(models.Model):
    _inherit = LINE

    receipts = ExactJson()
    _receipt_index = models.Index('USING gin (receipts)')
    _correction_index = models.Index("(company_id, snapshot_id) WHERE state = 'classified'")


def _finish(line, state, reason, **details):
    decision = dict(line.decision, **details)
    decision.update(eligible=False, reasons=[reason], allocation=None)
    line._set(dict(state=state, reasons=[reason], next_retry_at=False, decision=decision))


class PatrolAllocation(models.Model):
    _inherit = PREFIX + 'case'

    def _patrol_guard_manual(self, case):
        """Run before acquiring the case lock in both manual submission paths."""
        if not case.shop_id:
            return
        snapshot = self._wb_snapshot(case)
        payload = _object(snapshot.payload)
        item = case.variant_item_id or payload.get('item_id') or payload.get('id')
        if not item:
            return
        self._variant_creation_lock(case.shop_id.sudo(), item)
        active = self.env[LINE].sudo().search([
            ('company_id', '=', case.company_id.id), ('shop_id', '=', case.shop_id.id),
            ('item_id', '=', item), ('state', 'in', ACTIVE_LINES)])
        scope = _object(payload.get('variant_scope'))
        signature = scope.get('attribute_signature') if case.variant_members else 'default'
        reservations = self.env[USAGE].sudo().search([
            ('company_id', '=', case.company_id.id), ('shop_id', '=', case.shop_id.id),
            ('item_id', '=', item), ('state', '=', 'reserved')])
        for line in active | reservations.line_id:
            if (line.case_id == case or not case.variant_identity or not signature or not line.members
                    or not case.variant_members or line.variant_key == signature
                    or set(case.variant_members).intersection(line.members)
                    or set(scope.get('site_variant_ids') or []).intersection(line.site_members)):
                raise ValidationError('该图片变体正在巡检，请先处理已有任务')

    @api.model
    def workbench_patrol_category(self, line_id: int, code: str, rev: int, key: str) -> dict:
        if not _id(line_id) or not _id(rev) or not isinstance(code, str) or code not in CATEGORY_CODES:
            raise ValidationError('请选择明确的服装类别')
        ui, key, digest, prior = self._patrol_request('category', key, line_id, code, rev)
        line = ui.env[LINE].sudo().search([('company_id', '=', ui.env.company.id), ('id', '=', line_id)])
        if not line or line.run_id.company_id != ui.env.company:
            raise AccessError('无权访问此巡检明细')
        self._check_wb_owner(line.shop_id.id)
        shop = ui._patrol_shop(line.shop_id.id, _identity(line.run_id))
        if prior:
            return prior
        ui._variant_creation_lock(shop, line.item_id)
        line._lock()
        if (line.state not in ('waiting_category', 'waiting_library', 'classified') or line.revision != rev
                or line.run_id.state != 'complete' or line.run_id.mode == 'preview'):
            raise ValidationError('巡检明细已变化，请刷新')
        case = ui._wb_case(line.case_id.id, True)
        if (case.shop_id != shop or case.variant_identity != line.variant_identity
                or ui._wb_snapshot(case) != line.snapshot_id):
            raise ValidationError('商品快照已变化，请重新巡检')
        ui._patrol_save_category(line, dict(code=code, source='manual'))
        return ui._patrol_receipt(line, key, digest, dict(state=line.state, revision=line.revision, code=code))

    def _patrol_save_category(self, line, evidence):
        correction = dict(evidence, snapshot_id=line.snapshot_id.id, actor_id=self.env.uid,
                          at=fields.Datetime.to_string(fields.Datetime.now()), line_id=line.id,
                          revision=line.revision + 1)
        decision = dict(line.decision, category=correction, reasons=[], eligible=False,
                        corrections=[*line.decision.get('corrections', []), correction])
        # Waiting released the variant. Do not bypass a fresh eligibility scan.
        line._set(dict(state='classified', decision=decision, reasons=[], revision=line.revision + 1))

    def _patrol_refresh_category(self, line):
        """Reclassify a historical line using only the same verified inputs."""
        line = self._patrol_review_line(line.id)
        self._variant_creation_lock(line.shop_id, line.item_id)
        line._lock()
        if (line.state != 'waiting_category' or line.run_id.actor_id.id != self.env.uid
                or line.case_id.variant_identity != line.variant_identity
                or self._wb_snapshot(line.case_id) != line.snapshot_id
                or self._patrol_reference(line, preview=True) != line.decision.get('reference')):
            raise ValidationError('巡检明细或参考图已变化，请重新巡检')
        evidence = self._patrol_category(line, line.snapshot_id, preview=True)
        if not evidence['code'] or evidence['source'] == 'manual':
            raise ValidationError('无法自动确认唯一类别')
        self._patrol_save_category(line, evidence)
        return evidence['code']

    def _patrol_facts_images(self, ref):
        originals = self.env[PREFIX + 'artifact'].browse(ref['artifact_ids'])
        originals._authorize('worker')
        return [dict(artifact_id=str(a.id), case_id=a.case_id.id, digest=digest)
                for a, digest in zip(originals, ref['digests'], strict=True)]

    def _patrol_facts_task(self, line, snapshot):
        ref = line.decision['reference']
        if (ref.get('kind') == 'snapshot' and ref.get('artifact_ids')
                and list(map(str, ref['artifact_ids'])) == snapshot.payload.get('source_image_artifact_ids')
                and not snapshot.payload.get('source_images')):
            return self.workbench_task(snapshot.case_id.id, 'product.facts', {})
        # A fresh binding has no archived listing images. Recheck the frozen
        # choice without downloading bytes while holding the product lock.
        if not ref.get('artifact_ids') or ref != self._patrol_reference(line, preview=True):
            return None
        images = self._patrol_facts_images(ref)
        tasks = self.env[PREFIX + 'task'].with_context(
            {}, allowed_company_ids=[self.env.company.id], _patrol_facts_guard=_FACTS_GUARD)
        return tasks.create(dict(case_id=snapshot.case_id.id, snapshot_id=snapshot.id,
            task_type='product.facts', payload=dict(schema_version='1', product_snapshot_id=str(snapshot.id),
                                                    patrol_images=images))).id

    def _patrol_category(self, line, snapshot, *, preview):
        if not snapshot:
            return dict(code=None, source='missing')
        corrected = self.env[LINE].sudo().search([
            ('company_id', '=', self.env.company.id), ('shop_id', '=', line.shop_id.id if line else snapshot.case_id.shop_id.id),
            ('snapshot_id', '=', snapshot.id), ('state', '=', 'classified')], order='write_date desc, id desc')
        # Only a human correction overrides newer facts or a changed gallery binding.
        corrected = next((row for row in corrected if row.decision['category']['source'] == 'manual'), None)
        if corrected:
            return corrected.decision['category']
        payload = _object(snapshot.payload)
        explicit, descriptions = category_evidence(payload.items())
        profile_codes, profile_descriptions = category_evidence(_object(payload.get('visual_profile')).items())
        explicit.extend(profile_codes)
        descriptions.extend(profile_descriptions)
        snapshot_codes = bool(explicit)
        snapshot_labels = bool(descriptions)
        tasks = self.env[PREFIX + 'task'].search([
            ('company_id', '=', self.env.company.id), ('case_id', '=', snapshot.case_id.id),
            ('snapshot_id', '=', snapshot.id), ('task_type', '=', 'product.facts')], order='id desc')
        # The listing snapshot can outlive several bindings. Scope every task
        # state to its actual inputs before considering results or pending work.
        if not line:
            # A listing binding can precede its first patrol. Only use snapshot-wide facts.
            tasks = tasks.filtered(lambda task: 'patrol_images' not in task.payload)
        elif any('patrol_images' in task.payload for task in tasks):
            ref = line.decision['reference']
            if not preview and ref != self._patrol_reference(line, preview=True):
                return dict(code=None, source='reference_changed')
            images = self._patrol_facts_images(ref)
            tasks = tasks.filtered(lambda task: 'patrol_images' not in task.payload
                                   or task.payload['patrol_images'] == images)
        for task in tasks.filtered(lambda t: t.state == 'succeeded'):
            facts = _object(task.result).get('facts') or []
            task_codes, task_descriptions = category_evidence(
                (f.get('name'), f.get('value')) for f in facts if isinstance(f, dict))
            explicit.extend(task_codes)
            descriptions.extend(task_descriptions)
        codes = explicit or descriptions
        source = 'snapshot' if snapshot_codes or (not explicit and snapshot_labels) else 'product.facts'
        evidence = dict(snapshot_id=snapshot.id, task_ids=tasks.ids, code=None, source=source)
        if codes:
            if len(set(codes)) == 1 and codes[0]:
                evidence.update(code=codes[0])
            else:
                evidence.update(source='ambiguous')
        elif any(t.state in ('queued', 'running', 'waiting') for t in tasks):
            evidence.update(pending=True)
        elif not preview and (not tasks or (
                not payload.get('source_image_artifact_ids') and not payload.get('source_images')
                and not any(t.payload.get('patrol_images') for t in tasks))):
            task_id = self._patrol_facts_task(line, snapshot)
            if task_id:
                evidence.update(task_ids=[task_id], pending=True)
            else:
                evidence.update(source='reference_changed')
        else:
            evidence.update(source='missing')
        return evidence

    def _patrol_available_targets(self, artifacts):
        if not artifacts:
            return {}
        cr = self.env.cr
        available = set()
        mode = optimization._image_mode(cr) if self.env.company.id == 1 else 'database'
        if mode != 'cos_only':
            artifacts.flush_recordset(['data'])
            cr.execute('''SELECT id FROM meli_optimization_artifact
                          WHERE id=ANY(%s) AND octet_length(data)>0''', [artifacts.ids])
            available.update(row[0] for row in cr.fetchall())
        if mode != 'database':
            cr.execute("SELECT to_regclass('mercado_cos_link'), to_regclass('mercado_cos_object')")
            if all(cr.fetchone()):
                cr.execute('''
                    SELECT l.artifact_id FROM mercado_cos_link l
                    JOIN mercado_cos_object o USING(company_id, digest, public)
                    JOIN meli_optimization_artifact a ON a.id=l.artifact_id
                        AND a.company_id=l.company_id AND a.digest=l.digest
                    WHERE l.company_id=%s AND l.artifact_id=ANY(%s) AND o.bucket=%s
                      AND o.verified_at IS NOT NULL AND o.size_bytes BETWEEN 1 AND %s
                ''', [self.env.company.id, artifacts.ids, media_store.BUCKET, media_store.MAX])
                available.update(row[0] for row in cr.fetchall())
        return {a.id: a for a in artifacts if a.id in available}

    def _patrol_catalog(self, codes, *, library_id=None, preferred=None):
        """Project candidate metadata first. Read no image bytes during allocation."""
        self._authorize('worker')
        domain = [
            ('company_id', '=', self.env.company.id), ('collection_archived', '=', False),
            ('case_id.collection_archived', '=', False), ('gallery_state', '!=', 'primary_only')]
        if library_id is not None:
            # Include replacement siblings so a superseded record cannot pass revalidation.
            source = self.env[PREFIX + 'library'].search(domain + [('id', '=', library_id)])
            if not source:
                return []
            domain.extend([('case_id', '=', source.case_id.id), ('snapshot_id', '=', source.snapshot_id.id),
                           ('name', '=', source.name)])
        entries = self._visible_library_entries(domain)
        if library_id is not None:
            entries = entries.filtered(lambda e: e.id == library_id)
        summaries = self._library_summaries(entries)
        candidates = {i: _object(s.get('research_candidate')) for i, s in summaries.items()}
        categories = {}
        for i, candidate in candidates.items():
            review = summaries[i].get('style_review')
            code = review.get('category') if review else candidate.get('visual_category')
            categories[i] = category_code(code)
        preferred = preferred or {}
        items = {item for item, _ in preferred.values()}
        entries = entries.filtered(lambda e: categories.get(e.id) in codes or (
            items and str(candidates[e.id].get('item_id') or e.payload.get('reference_item_id') or '').strip() in items))
        galleries, refs = {}, set()
        for entry in entries:
            images = _object(entry.payload).get('images')
            if (entry.case_id.company_id != self.env.company or entry.snapshot_id.case_id != entry.case_id
                    or entry.snapshot_id.company_id != self.env.company or not isinstance(images, list)
                    or not 1 <= len(images) <= 100):
                continue
            ids = [_ref(_object(img).get('artifact_id')) for img in images]
            if all(ids):
                galleries[entry.id] = (entry, images, ids)
                refs.update(ids)
        artifacts = self.env[PREFIX + 'artifact'].search_fetch([
            ('company_id', '=', self.env.company.id), ('id', 'in', list(refs))],
            ['digest', 'mime_type', 'case_id', 'company_id', 'garment_role'])
        by_id = self._patrol_available_targets(artifacts)
        groups = []
        for entry, images, ids in galleries.values():
            try:
                for row, ref in zip(images, ids):
                    if not isinstance(row.get('sha256'), str):
                        raise ValidationError('图片摘要缺失')
                    _check_image(by_id.get(ref), entry.case_id, row['sha256'], row.get('mime_type'))
            except ValidationError:
                continue
            group = self._patrol_group(entry)
            if not group or group['source_platform'] == 'unknown':
                continue
            if categories[entry.id] not in codes and group['group_key'] not in preferred:
                continue
            candidate = candidates[entry.id]
            bounds = metric_bounds(candidate)
            rating = candidate.get('rating')
            if type(rating) not in (float, int) or not 0 <= rating <= 5:
                rating = bounds['rating']
            groups.append(dict(group, category=categories[entry.id], library_id=entry.id,
                               result_hash=entry.result_hash, indices=list(range(len(images))),
                               digests=[img['sha256'] for img in images],
                               sold=bounds['sold_lower_bound'], rating=rating))
        return groups

    def _patrol_counts(self, run):
        cutoff = fields.Datetime.now() - timedelta(days=30)
        self.env[USAGE].flush_model()
        self.env[LINE].flush_model(['run_id'])
        self.env.cr.execute("""
            SELECT u.group_key, count(*) FILTER (WHERE l.run_id=%s),
                   count(*) FILTER (WHERE u.used_at >= %s OR
                        (u.state='reserved' AND l.run_id IS DISTINCT FROM %s))
              FROM meli_optimization_patrol_usage u
              LEFT JOIN meli_optimization_patrol_line l ON l.id=u.line_id
             WHERE u.company_id=%s AND u.restyle_of_usage_id IS NULL AND u.state IN ('used','reserved')
               AND (l.run_id=%s OR u.used_at >= %s OR u.state='reserved')
             GROUP BY u.group_key
        """, [run.id, cutoff, run.id, self.env.company.id, run.id, cutoff])
        current, recent = Counter(), Counter()
        for group, n, m in self.env.cr.fetchall():
            current[group], recent[group] = n, m
        return dict(current=current, recent=recent)

    def _patrol_options(self, line, *, preview):
        target = line.decision['target']
        history = self._patrol_history(target)
        snapshot = line.snapshot_id
        if history['reserved']:
            history['unresolved'] = True
        if preview and not history['unresolved']:
            case = self.browse(self._patrol_lineage(target)['case_ids'])
            snapshot = self._wb_snapshot(case) if case else None
        if history['unresolved']:
            return dict(code=None, source='unresolved'), history
        preferred = self._library_preferences(target)
        # A valid explicit composition needs no AI classification job.
        category = self._patrol_category(line, snapshot, preview=preview or bool(preferred))
        return category, dict(history, category=category['code'], preferred=preferred)

    def _patrol_pool(self, history):
        code = history.get('category')
        preferred = history.get('preferred', {})
        if history.get('unresolved') or not (code or preferred):
            return []
        return self._patrol_catalog({code} if code else set(), preferred=preferred)

    def _patrol_selection(self, pool, history, ranked, counts):
        links = history.get('preferred', {})
        selected = ranked[0] if ranked else {}
        key = selected.get('group_key')
        used = set(history.get('groups', [])) & links.keys()
        digests = set(history.get('digests', []))
        used.update(row['group_key'] for row in pool if row['group_key'] in links
                    and digests.intersection(row['digests']))
        bound = key in links
        return dict(mode='binding' if bound else 'automatic', total=len(links), used=len(used),
                    available=len(ranked) if bound else 0, binding_id=links[key][1] if bound else None,
                    fingerprint=bounded(links), current=counts['current'].get(key, 0),
                    recent=counts['recent'].get(key, 0))

    def _patrol_candidates(self, line, *, preview: bool) -> list[dict]:
        category, history = self._patrol_options(line, preview=preview)
        return rank_groups(self._patrol_pool(history), dict(history, **self._patrol_counts(line.run_id)))

    def _patrol_simulate(self, run, lines):
        options = [(line, *self._patrol_options(line, preview=True)) for line in lines]
        codes = {c['code'] for _, c, _ in options if c['code']}
        preferred = {k: v for _, _, h in options for k, v in h.get('preferred', {}).items()}
        groups = self._patrol_catalog(codes, preferred=preferred) if codes or preferred else []
        counts = self._patrol_counts(run)
        result = dict(generatable=0, estimated_images=0, waiting_library=0, waiting_category=0)
        for line, category, history in sorted(options, key=lambda r: (len(rank_groups(groups, r[2])), r[0].id)):
            ranked = rank_groups(groups, dict(history, **counts))
            selection = self._patrol_selection(groups, history, ranked, counts)
            if ranked:
                selected = ranked[0]
                counts['current'][selected['group_key']] += 1
                result['generatable'] += 1
                result['estimated_images'] += len(selected['indices'])
                line._set(dict(decision=dict(line.decision, category=category, selection=selection, allocation=selected)))
            elif history['unresolved']:
                _finish(line, 'check', 'history_unknown', category=category)
            else:
                state = 'waiting_library' if category['code'] else 'waiting_category'
                result[state] += 1
                _finish(line, state, state, category=category, selection=selection)
        return result

    def _patrol_reserve(self, line) -> int | None:
        line.ensure_one()
        run = line.run_id
        shop = self._patrol_shop(line.shop_id.id, _identity(run))
        if (self.env.su or self.env.uid != run.actor_id.id or line.company_id != self.env.company
                or run.company_id != self.env.company):
            raise AccessError('巡检执行人或公司不匹配')
        if (run.mode == 'preview' or run.state != 'complete' or line.state != 'ready'
                or _object(line.decision.get('reference')).get('kind') not in ('bound', 'same_source', 'snapshot')):
            raise ValidationError('仅可为已核对参考图的巡检明细预占')
        if not self._store_feature('patrol_enabled'):
            line._set(dict(next_retry_at=fields.Datetime.now() + timedelta(minutes=5)))
            return
        self._variant_creation_lock(shop, line.item_id)
        line._lock()
        case = self._wb_case(line.case_id.id, True)
        case._lock()
        if (case.shop_id != shop or case.variant_identity != line.variant_identity
                or self._wb_snapshot(case) != line.snapshot_id):
            return _finish(line, 'check', 'snapshot_changed')
        category, history = self._patrol_options(line, preview=False)
        if history['unresolved']:
            return _finish(line, 'check', 'history_unknown')
        if category['source'] == 'reference_changed':
            return _finish(line, 'check', 'reference_changed')
        pool = self._patrol_pool(history)
        candidates = rank_groups(pool, history)
        if not candidates and history.get('preferred'):
            category = self._patrol_category(line, line.snapshot_id, preview=False)
            if category['source'] == 'reference_changed':
                return _finish(line, 'check', 'reference_changed')
        if not candidates and category.get('pending'):
            line._set(dict(decision=dict(line.decision, category=category),
                           next_retry_at=fields.Datetime.now() + timedelta(seconds=30)))
            return
        code = category['code']
        if not candidates:
            state = 'waiting_library' if code else 'waiting_category'
            selection = self._patrol_selection(pool, history, [], dict(current={}, recent={}))
            return _finish(line, state, state, category=category, selection=selection)
        # Measuring availability does not reserve anything. Once all eligible
        # peers have a count, the dispatcher claims the smallest one first.
        decision = dict(line.decision, category=category)
        if 'candidate_count' not in decision and line.search_count([
                ('run_id', '=', run.id), ('state', '=', 'ready'), ('id', '!=', line.id)], limit=1):
            count = len(candidates)
            line._set(dict(decision=dict(decision, candidate_count=count), next_retry_at=False))
            return
        # Updating the row (not merely locking it) forces a stale snapshot
        # to fail with 40001. The worker retries on a fresh cursor.
        # Bound pools may span categories. Serialize against regular allocations too.
        for bucket in sorted({row['category'] or 'unclassified' for row in candidates}):
            self.env.cr.execute("""
                INSERT INTO meli_optimization_patrol_category AS fence (company_id, code)
                VALUES (%s, %s) ON CONFLICT (company_id, code) DO UPDATE SET version=fence.version+1
            """, [self.env.company.id, bucket])
        counts = self._patrol_counts(run)
        groups = rank_groups(pool, dict(history, **counts))
        selected = groups[0]
        decision['selection'] = self._patrol_selection(pool, history, groups, counts)
        attempt = self._patrol_next_attempt(line)
        usage = self.env[USAGE].sudo()._append(dict(
            company_id=self.env.company.id, shop_id=shop.id, case_id=case.id, item_id=line.item_id,
            variant_identity=line.variant_identity, variant_key=line.variant_key, line_id=line.id,
            attempt=attempt, origin='patrol', state='reserved', request_key=str(uuid4()),
            reference=decision['reference'], **{k: selected[k] for k in (
                'source_platform', 'source_item_id', 'group_key', 'library_id', 'result_hash', 'indices', 'digests')}))
        line._set(dict(state='reserved', attempt=attempt, reasons=[], next_retry_at=False, retry_count=0,
                       decision=dict(decision, candidate_count=len(groups), allocation=selected,
                                     expected_revision=case.revision)))
        return usage.id
