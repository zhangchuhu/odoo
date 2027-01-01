"""Resume a single reserved gallery and inspect the existing image worker's results."""
from collections import defaultdict
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.meli_platform_adapter.transport import BffError

from .garment_generation import _targets
from .optimization import ImageUnavailable, PREFIX, bounded
from .patrol_policy import _identity, _utc
from .patrol_reference import _Pending
from .patrol_scan import _mark_missed
from .patrol_usage import USAGE, _object


def _composition_changed(report):
    defects = {'layout_changed', 'background_changed', 'pose_changed', 'identity_changed',
               'missing_infographic_instance'}
    for name in ('skill_report', 'comparison_report'):
        assessment = _object(report.get(name))
        if (assessment.get('primary_defect') in defects
                or defects.intersection(assessment.get('critical_defects') or [])):
            return True
    return any(check.get('name') in ('identity_pose', 'scene_lighting_framing') and check.get('status') == 'failed'
               for check in report.get('checks') or [])


class _PreferenceChanged(ValidationError):
    """Release only an undispatched reservation and choose a fresh composition."""


class _VersionChanged(ValidationError):
    """An undispatched selection needs fresh clothing evidence and classification."""


def _defer(line, code, **values):
    line._set(dict(reasons=[code], next_retry_at=fields.Datetime.now() + timedelta(minutes=1), **values))
    return dict(state=line.state, code=code)


def _matches_attempt(line, usage):
    return (usage and usage.company_id == line.company_id and usage.origin == 'patrol'
            and usage.line_id == line and usage.attempt == line.attempt
            and usage.case_id == line.case_id and usage.shop_id == line.shop_id
            and usage.item_id == line.item_id and usage.variant_key == line.variant_key
            and usage.variant_identity == line.variant_identity and usage.reference == line.decision['reference'])


def _slot(kind, task_id, image):
    return dict(kind=kind, task_id=task_id, artifact_id=str(image['artifact_id']), digest=image['sha256'])


class PatrolGeneration(models.Model):
    _inherit = PREFIX + 'case'

    @api.model
    def workbench_patrol_recover_image(self, line_id, task_id, epoch):
        """Prioritize one checkpoint on its original host, without releasing its request."""
        if type(task_id) is not int or type(epoch) is not int or epoch < 1:
            raise ValidationError('图片任务编号或版本无效')
        line = self._patrol_review_line(line_id)
        line._lock()
        self._patrol_check_attempt(line, self._patrol_current_usage(line))
        case = self._wb_case(line.case_id.id, True)
        case._lock()
        task = self.env[PREFIX + 'task'].search([('id', '=', task_id), ('case_id', '=', case.id)])
        if not task or self._wb_snapshot(case) != line.snapshot_id:
            raise ValidationError('商品快照或任务已变化')
        task._authorize('editor')
        task._lock()
        progress = self._patrol_image_progress(line, details=True).get(line.id, {})
        item = next((item for item in progress.get('interruptions', [])
                     if item['task_id'] == task_id and item['epoch'] == epoch), None)
        if not item or not (item['can_recover'] or item['requested']):
            raise ValidationError('任务已恢复或不属于当前图片组，请刷新')
        if not item['requested']:
            task._set({'status_detail': {'code': 'image_recovery_requested', 'actor_id': self.env.uid}})
        return {'task_id': task.id, 'state': 'requested'}

    def _patrol_image_progress(self, lines, *, details=False, stamp=None):
        """Read live attempts in one batch, without running QC or advancing a patrol."""
        if not lines:
            return {}
        # The caller has scoped lines to visible runs. Project only state and IDs
        # here, loading review evidence through the editor's ORM on the visible page.
        lines.flush_recordset(['case_id', 'snapshot_id', 'attempt', 'shop_id', 'state'])
        self.env[USAGE].flush_model(['line_id', 'plan_id', 'attempt', 'origin', 'state', 'task_ids'])
        self.env[PREFIX + 'task'].flush_model(['company_id', 'case_id', 'snapshot_id', 'task_type',
                                              'payload', 'state', 'status_detail', 'lease_expires_at', 'lease_epoch'])
        self.env[PREFIX + 'styling.plan'].flush_model([
            'plan_id', 'state', 'diagnostic', 'issue', 'look', 'mode_override', 'failures', 'next_at'])
        self.env.cr.execute("""
            SELECT DISTINCT ON (l.id, pos.n) l.id, pos.n, t.id, t.state,
                   t.status_detail->>'code', t.lease_expires_at, t.status_detail->>'review_report_hash', t.lease_epoch,
                   style.state, COALESCE(style.issue, style.diagnostic),
                   COALESCE(style.look->>'effective_mode', style.mode_override, plan.payload->>'styling_mode'),
                   style.look->>'switch_reason', style.failures, style.next_at
              FROM meli_optimization_patrol_line l
              JOIN meli_optimization_patrol_usage u ON u.line_id=l.id AND u.attempt=l.attempt
               AND u.company_id=l.company_id AND u.case_id=l.case_id AND u.shop_id=l.shop_id
               AND u.origin='patrol' AND u.state='used'
              LEFT JOIN meli_optimization_styling_plan style ON style.plan_id=u.plan_id AND style.company_id=l.company_id
              LEFT JOIN meli_optimization_artifact plan ON plan.id=style.plan_id AND plan.company_id=l.company_id
              CROSS JOIN LATERAL jsonb_array_elements_text(u.task_ids) WITH ORDINALITY pos(id,n)
              JOIN meli_optimization_task original ON original.id=pos.id::integer
              JOIN meli_optimization_task t ON t.case_id=l.case_id AND t.company_id=l.company_id
               AND t.snapshot_id=l.snapshot_id AND t.task_type='image.generate'
               AND t.payload->>'generation_plan_id'=u.plan_id::text
               AND t.payload->>'target_artifact_id'=original.payload->>'target_artifact_id'
             WHERE l.id=ANY(%s) AND l.company_id=%s AND l.state='generating'
             ORDER BY l.id, pos.n, t.id DESC
        """, [lines.ids, self.env.company.id])
        now = fields.Datetime.now()
        results, reviews = {}, []
        for (lid, number, tid, state, code, expires, report_hash, epoch, stage, issue,
             mode, switch, failures, retry_at) in self.env.cr.fetchall():
            row = results.setdefault(lid, dict(total=0, succeeded=0, failed=0, skipped=0, queued=0,
                                               running=0, review=0, waiting=0, reviews=[], interruptions=[]))
            if stage and 'styling_state' not in row:
                row.update(styling_state=stage, styling_issue=issue, styling_mode=mode,
                           styling_switch_reason=switch, styling_failures=failures,
                           styling_next_at=fields.Datetime.to_string(retry_at) if retry_at else False)
                if stamp is not None:
                    stamp.append([lid, stage, issue, mode, switch, failures, row["styling_next_at"]])
            row['total'] += 1
            if state == 'running' and code == 'host_review_required':
                key = 'review'
                if details or stamp is not None:
                    reviews.append((lid, number, tid))
            elif state == 'running' and (not expires or expires <= now):
                key = 'waiting'
            elif state in ('queued', 'running', 'skipped', 'succeeded', 'waiting'):
                key = state
            else:
                key = 'failed'
            if key == 'waiting' and details:
                requested = code == 'image_recovery_requested'
                reason = ('无法确认商品颜色，请重新选择服装参考图并核对同色依据。' if code == 'host_color_required'
                          else '图片服务未及时续约，正在等待原服务查找生成进度。' if state == 'running'
                          else '原图片文件或记录校验失败，已暂停自动重试，请核对原任务。' if code == 'image_checkpoint_invalid'
                          else '生成结果未返回，等待重新排队。' if code == 'image_result_unknown'
                          else '图片服务暂不可用，等待恢复。' if code == 'image_capability_unavailable'
                          else '任务已暂停，请在商品任务队列中核对。')
                row['interruptions'].append(dict(number=number, task_id=tid, epoch=epoch,
                    reason=reason, requested=requested, expired_at=fields.Datetime.to_string(expires) if expires else None,
                    can_recover=bool(state == 'running' and not code and epoch and expires)))
            row[key] += 1
            if stamp is not None:
                # Include retries and lease expiry, but not routine heartbeat extensions.
                stamp.append([lid, number, tid, key,
                              [code, epoch] if key == 'waiting' else report_hash,
                              bool(expires and expires > now) if key == 'review' else None])
        for row in results.values():
            row['state'] = ('image_review' if row['review'] else 'generating' if row['running']
                            else 'image_queued' if row['queued'] else 'image_waiting' if row['waiting']
                            else 'image_finishing')
        if reviews:
            tasks = self.env[PREFIX + 'task'].browse([tid for _, _, tid in reviews])
            if details:
                tasks._authorize('editor')
            tasks.fetch(['case_id'])
            latest = dict((case.id, sid) for case, sid in self.env[PREFIX + 'snapshot']._read_group(
                [('case_id', 'in', tasks.case_id.ids)], ['case_id'], ['id:max']))
            if stamp is not None:
                stamp.append([[cid, latest[cid]] for cid in sorted(latest)])
            if not details:
                return results
            by_id = {task.id: task for task in tasks}
            for lid, number, tid in reviews:
                task = by_id[tid]
                results[lid]['reviews'].append(self._patrol_image_review(task, number, latest, now))
        return results

    def _patrol_image_review(self, task, number, latest, now):
        detail = task.status_detail or {}
        evidence = _object(detail.get('review_evidence'))
        report = _object(evidence.get('report'))
        wrong = any(r.get('primary_defect') == 'wrong_color' or 'wrong_color' in (r.get('critical_defects') or [])
                    for r in (_object(report.get('skill_report')), _object(report.get('comparison_report'))))
        item = dict(task_id=task.id, number=number, artifact_id=evidence.get('candidate_artifact_id'),
                    target_id=task.payload['target_artifact_id'], seq=evidence.get('review_seq'),
                    sha256=evidence.get('candidate_sha256'), hash=detail.get('review_report_hash'),
                    wrong_color=wrong, composition_changed=_composition_changed(report),
                    length_status=report.get('length_status'),
                    reference_ids=_object(report.get('usage')).get('selected_reference_ids', []),
                    checks=[dict(name=c['name'], status=c['status'], evidence=c.get('evidence', ''))
                            for c in report.get('checks', []) if c.get('status') != 'passed'])
        if latest.get(task.case_id.id) != task.snapshot_id.id:
            item['blocked'] = '商品快照已变化，请核对商品'
        elif not (task.lease_expires_at and detail.get('review_evidence_event_id') and report
                  and item['artifact_id'] and item['seq'] and item['sha256'] and item['hash']):
            item['blocked'] = ('正在等待候选图与质检报告' if task.lease_expires_at and task.lease_expires_at > now
                               else '原任务未完整保存候选图和质检报告，请核对原任务')
        item['can_decide'] = not item.get('blocked')
        return item

    def _patrol_current_usage(self, line):
        return self.env[USAGE].sudo().search([
            ('company_id', '=', self.env.company.id), ('line_id', '=', line.id), ('attempt', '=', line.attempt)])

    def _patrol_check_attempt(self, line, usage):
        line.ensure_one()
        run = line.run_id
        if (self.env.su or line.company_id != self.env.company or run.company_id != self.env.company
                or run.mode == 'preview' or run.state != 'complete'):
            raise AccessError('巡检明细不可执行')
        self._patrol_shop(line.shop_id.id, _identity(run))
        if not _matches_attempt(line, usage):
            raise ValidationError('本次巡检预占不匹配')

    def _patrol_retry_before_generation(self, line, code):
        # The dispatcher can retire an unused reservation even when it can no
        # longer impersonate the actor. Never submit or replay as that dispatcher.
        stage = line.state
        if (stage not in ('preparing', 'ready', 'reserved') or line.run_id.company_id != line.company_id
                or line.run_id.mode == 'preview' or line.run_id.state != 'complete'
                or (not self.env.su and self.env.uid != line.run_id.actor_id.id)):
            raise AccessError('巡检预占或执行人不匹配')
        if line.retry_count < 2:
            return _defer(line, code, retry_count=line.retry_count + 1)
        self._binding_guard_stores([line.shop_id.id])
        self._variant_creation_lock(line.shop_id, line.item_id)
        line._lock()
        usage = self.with_company(line.company_id)._patrol_current_usage(line)
        if usage:
            usage._lock()
        case = line.case_id
        if case:
            case._lock()
        if (line.state != stage or not case or case.company_id != line.company_id
                or case.shop_id != line.shop_id or line.confirmation_id or line.publication_id):
            return _defer(line, code)
        checkpoint = line.redo_checkpoint or {}
        if stage == 'preparing' and checkpoint.get('kind') == 'restyle':
            # The existing plan is the settled parent, not evidence of a
            # submitted child. Retire only the pending recheck.
            version = self._patrol_pending_restyle(line)
            if (version.id != checkpoint.get('revision_id') or version.usage_id or version.plan_id
                    or not _matches_attempt(line, usage) or usage.id != checkpoint.get('usage_id')
                    or usage.state != 'used' or version.parent_plan_id != usage.plan_id):
                return _defer(line, code)
            self._patrol_finish_restyle(line, 'check')
            line._set(dict(state='check', reasons=[code], redo_checkpoint=None, next_retry_at=False,
                           decision=dict(line.decision, eligible=False, reasons=[code])))
            return dict(state=line.state, code=code)
        # Submission persists the request, plan and tasks atomically. Refuse
        # release on any evidence, including a request without a response.
        if usage and (usage.plan_id or usage.task_ids or usage.unresolved or not usage.request_key
                      or self.env[PREFIX + 'garment.request'].sudo().search_count([
                          ('company_id', '=', line.company_id.id), ('request_key', '=', usage.request_key)])):
            return _defer(line, code)
        if stage == 'reserved':
            if not _matches_attempt(line, usage) or usage.state != 'reserved':
                return _defer(line, code)
            usage._set(dict(state='released'))
            if usage.restyle_of_usage_id:
                self._patrol_finish_restyle(line, 'check')
        elif not self._patrol_preparation_idle(line, usage):
            return _defer(line, code)
        line._set(dict(state='check', reasons=[code], next_retry_at=False,
                       decision=dict(line.decision, eligible=False, reasons=[code])))
        return dict(state=line.state, code=code)

    def _patrol_preparation_idle(self, line, usage):
        # A version refresh can leave a released attempt. A redo or stale
        # checkpoint can still own a dispatched plan. Keep ambiguous work fenced.
        if (line.snapshot_id.case_id != line.case_id or line.case_id.variant_identity != line.variant_identity
                or line.redo_checkpoint or bool(line.attempt) != bool(usage)
                or (usage and (usage.state != 'released' or usage.case_id != line.case_id))
                or self.env[USAGE].sudo().search_count([
                    ('line_id', '=', line.id), '|', ('state', '=', 'reserved'),
                    ('attempt', '>', line.attempt)], limit=1)):
            return False
        category = _object(line.decision.get('category'))
        facts = category.get('task_ids') or []
        tasks = self.env[PREFIX + 'task'].sudo()
        domain = [('company_id', '=', line.company_id.id), ('case_id', '=', line.case_id.id)]
        if category.get('pending') and (not facts or tasks.search_count(domain + [
                ('id', 'in', facts), ('task_type', '=', 'product.facts')]) != len(facts)):
            return False
        return not tasks.search_count(domain + [
            '|', ('id', 'in', facts), ('task_type', 'in', ('image.generate', 'image.qc')),
            '|', ('state', 'in', ('queued', 'running', 'waiting')),
            ('request_ids', 'any', [('retry_superseded', '=', False), ('state', 'in', ('unknown', 'dispatched'))]),
        ], limit=1)

    def _patrol_generate_step(self, line):
        return self._patrol_generate(line, self._patrol_current_usage(line))

    def _patrol_generate(self, line, usage):
        self._patrol_check_attempt(line, usage)
        if self.env.uid != line.run_id.actor_id.id:
            raise AccessError('巡检执行人或预占不匹配')
        case = self._wb_case(line.case_id.id, True)
        if case.company_id != self.env.company or case.shop_id != line.shop_id:
            raise AccessError('商品归属已变化')
        attributes = dict(line_id=line.id, attempt=line.attempt, case_id=case.id,
                          snapshot_id=line.snapshot_id.id, expected_revision=line.decision['expected_revision'],
                          reference=usage.reference, allocation=line.decision['allocation'])
        if usage.restyle_of_usage_id:
            version = self.env[PREFIX + 'styling.revision'].sudo().search([('usage_id', '=', usage.id)])
            attributes.update(parent_plan_id=version.parent_plan_id.id, styling_mode=version.styling_mode,
                              allow_restyle=False, manifest_digest=version.previous_manifest['digest'])
            # Revisions created before fallback was introduced have no flag in the request hash.
            if version.allow_fallback:
                attributes['allow_fallback'] = True
        elif 'styling_mode' in line.run_id.criteria:
            attributes.update(styling_mode=line.run_id.criteria['styling_mode'],
                              allow_restyle=line.run_id.criteria.get('allow_restyle', False))
            if 'allow_fallback' in line.run_id.criteria:
                attributes['allow_fallback'] = line.run_id.criteria['allow_fallback']
        digest = bounded(attributes)
        # A completed request wins even after the switches, gallery or binding change.
        request = self.env[PREFIX + 'garment.request'].sudo().search([
            ('company_id', '=', self.env.company.id), ('request_key', '=', usage.request_key)])
        if request:
            line._lock()
            if (request.case_id != case or request.request_hash != digest or request.actor_id.id != self.env.uid
                    or not request.response or request.response['generation_plan_id'] != request.plan_id.id):
                raise ValidationError('生成请求与本次巡检不匹配')
            self._patrol_record_plan(request.plan_id, usage.id)
            if line.state == 'reserved':
                line._set(dict(state='generating', next_retry_at=False, retry_count=0, reasons=[]))
            return dict(request.response)
        if line.state != 'reserved' or usage.state != 'reserved' or usage.plan_id or usage.task_ids:
            raise ValidationError('不能重复派发生成任务')
        if not self._store_feature('patrol_enabled'):
            return _defer(line, 'patrol_disabled')

        try:
            self._garment_access(write=True)
            # Do not lock while reading the marketplace.
            groups = self._patrol_targets(line.shop_id.id, line.item_id)
        except (AccessError, BffError, OSError, ValidationError):
            return self._patrol_retry_before_generation(line, 'target_unverified')

        self._binding_guard_stores([line.shop_id.id])
        self._variant_creation_lock(line.shop_id, line.item_id)
        line._lock()
        usage._lock()
        case._lock()
        try:
            # No external dispatch. A failed savepoint leaves no request, plan or queued task.
            with self.env.cr.savepoint():
                missed = self._patrol_check_target(line, case, groups)
                if missed:
                    usage._set(dict(state='released'))
                    if usage.restyle_of_usage_id:
                        self._patrol_finish_restyle(line, 'missed')
                    return missed
                response = self._patrol_submit_reserved(line, usage, case, digest)
        except (_Pending, ImageUnavailable, OSError, AccessError):
            return self._patrol_retry_before_generation(line, 'generation_unavailable')
        except _PreferenceChanged:
            usage._set(dict(state='released'))
            decision = dict(line.decision)
            for key in ('allocation', 'selection', 'category', 'candidate_count', 'expected_revision'):
                decision.pop(key, None)
            line._set(dict(state='ready', decision=decision, reasons=[], next_retry_at=False, retry_count=0))
            return dict(state='ready', code='binding_changed')
        except _VersionChanged:
            usage._set(dict(state='released'))
            decision = dict(line.decision)
            for key in ('reference', 'allocation', 'selection', 'category', 'candidate_count', 'expected_revision'):
                decision.pop(key, None)
            line._set(dict(state='preparing', decision=decision, reasons=['version_changed'], next_retry_at=False))
            return dict(state=line.state, code='version_changed')
        except ValidationError as exc:
            if 'COS' in str(exc):
                return self._patrol_retry_before_generation(line, 'generation_unavailable')
            usage._set(dict(state='released'))
            if usage.restyle_of_usage_id:
                self._patrol_finish_restyle(line, 'check')
            line._set(dict(state='needs_review', reasons=['generation_changed'], next_retry_at=False,
                           decision=dict(line.decision, generation_error=str(exc))))
            return dict(state=line.state, code='generation_changed')
        line._set(dict(state='generating', next_retry_at=False, retry_count=0, reasons=[]))
        return response

    def _patrol_check_target(self, line, case, groups):
        run = line.run_id
        target = line.decision['target']
        matches = [g for g in groups if not g['reason'] and g['target']['variant_key'] == line.variant_key]
        if (len(matches) != 1 or any(matches[0]['target'].get(k) != v for k, v in target.items() if k != 'thumbnail')
                or case.revision != line.decision['expected_revision'] or case.collection or case.collection_archived):
            raise ValidationError('目标或商品版本已变化')
        qty = matches[0]['sku_qty']
        result, verified, state = self._patrol_screen(target, qty, line.orders, _utc(run.started_at), run.criteria)
        if state == 'missed':
            return _mark_missed(line, qty, result, verified)
        if state:
            raise ValidationError('商品已不符合巡检条件')

    def _patrol_binding_change(self, line, ref):
        lookup = self._patrol_binding(line.decision['target'])
        binding = lookup['binding']
        current = (binding.id, binding.revision) if binding else (None, None)
        observed = (ref.get('target_binding_id', ref['binding_id']), ref.get('target_binding_rev', ref['binding_rev']))
        if lookup['reason'] or ref['garment_id'] in lookup['excluded_garment_ids'] or current != observed:
            return dict(binding_id=current[0], revision=current[1], reason=lookup['reason'])
        return None

    def _patrol_submit_reserved(self, line, usage, case, digest):
        if usage.restyle_of_usage_id:
            return self._patrol_submit_restyle(line, usage, case, digest)
        selection = _object(line.decision.get('selection'))
        selected = line.decision['allocation']
        bound = selection.get('mode') == 'binding'
        links = self._library_preferences(line.decision['target'])
        if selection.get('fingerprint', bounded({})) != bounded(links):
            raise _PreferenceChanged('绑定或图组已变化，请重新选图')
        library = self.env[PREFIX + 'library'].browse(usage.library_id.id)
        library._authorize('worker')
        library._lock()
        ref = usage.reference
        if ref['garment_id']:
            garment = self._garment_for_edit(ref['garment_id'])
            garment._lock()
        if binding_id := ref.get('target_binding_id', ref['binding_id']):
            self._bindings().browse(binding_id)._lock()
        if self._patrol_binding_change(line, ref):
            raise ValidationError('图库绑定已变化')
        if ref['garment_id'] and garment.current_version_id.id != ref['version_id']:
            raise _VersionChanged('图库版本已变化')
        resolved = self._patrol_resolve_inputs(line, ref)
        code = line.decision['category']['code']
        if bound:
            if links.get(usage.group_key) != [usage.source_item_id, selection.get('binding_id')]:
                raise _PreferenceChanged('绑定或图组已变化，请重新选图')
            groups = self._patrol_catalog(set(), preferred=links, library_id=library.id)
            if selected not in groups:
                raise _PreferenceChanged('绑定或图组已变化，请重新选图')
        else:
            groups = self._patrol_catalog({code}, library_id=library.id)
        if ((not bound and self._patrol_category(line, line.snapshot_id, preview=True)['code'] != code)
                or selected not in groups or library.id != selected['library_id']
                or any(usage[k] != selected[k] for k in (
                    'source_platform', 'source_item_id', 'group_key', 'result_hash', 'indices', 'digests'))):
            raise ValidationError('类别、爆款图库或构图清单已变化')
        criteria = line.run_id.criteria
        if 'styling_mode' in criteria:
            resolved.update(case._check_styling_options(case.shop_id.id, criteria))
        resolved.update(targets=_targets(library, usage.indices), task_count=len(usage.indices))
        bounded(resolved)
        return case._submit_garment_plan(library, usage.indices, resolved, usage.request_key, digest, usage_id=usage.id)

    def _patrol_collect(self, line, *, check_data=True):
        usage = self._patrol_current_usage(line)
        self._patrol_check_attempt(line, usage)
        if line.state == 'generating' and self.env.uid != line.run_id.actor_id.id:
            raise AccessError('巡检执行人不匹配')
        try:
            generating = line.state == 'generating'
            result = self._patrol_collect_results(line, usage, check_data=check_data)
            if generating and usage.restyle_of_usage_id and line.state in ('review', 'failed'):
                self._patrol_finish_restyle(line, line.state)
            return result
        except ImageUnavailable:
            # A read-only review must never mutate an existing approval.
            if line.state != 'generating':
                raise
            return _defer(line, 'generation_unavailable')

    def _patrol_collect_results(self, line, usage, *, check_data=True):
        if usage.state != 'used' or not usage.plan_id:
            raise ValidationError('找不到已提交的生成计划')
        case = self._wb_case(line.case_id.id, True)
        plan = usage.plan_id.with_env(self.env)
        plan._authorize('worker')
        if (case.company_id != self.env.company or case.shop_id != line.shop_id or plan.case_id != case
                or plan.company_id != self.env.company or plan.digest != bounded(plan.payload)
                or plan.payload['snapshot_id'] != line.snapshot_id.id or plan.payload['selected_indices'] != usage.indices):
            raise ValidationError('生成计划与巡检明细不匹配')
        tasks = self._patrol_plan_tasks(plan)
        tasks._authorize('worker')
        by_target = defaultdict(list)
        for task in tasks:
            if task.snapshot_id != line.snapshot_id:
                raise ValidationError('生成任务与巡检快照不匹配')
            by_target[task.payload['target_artifact_id']].append(task)
        unresolved = set(self.env[PREFIX + 'external.request'].sudo().search([
            ('task_id', 'in', tasks.ids), ('retry_superseded', '=', False),
            ('state', 'in', ('dispatched', 'unknown'))]).task_id.ids)
        handoff = line.decision.get('partial_review') or {}
        omitted = handoff['task_ids'] if handoff.get('plan_id') == plan.id else []
        slots, failed, skipped, pending = [], [], [], []
        for index, target in zip(usage.indices, plan.payload['target_artifact_ids'], strict=True):
            attempts = by_target[target]
            # Operator exclusions never resolve a request or convert a candidate to success.
            if len(attempts) == 1 and attempts[0].id in omitted:
                skipped.append(index)
                continue
            if not attempts or any(t.id in unresolved or t.state not in ('succeeded', 'failed', 'cancelled', 'skipped')
                                   for t in attempts):
                pending.append(index)
                continue
            task = attempts[-1]
            if task.state == 'skipped':
                skipped.append(index)
                continue
            image = _object(_object(task.result).get('image'))
            try:
                case._require_passed_image_qc(task, [image], snapshot=line.snapshot_id, check_data=check_data)
            except ImageUnavailable:
                raise
            except ValidationError:
                failed.append(index)
                continue
            slots.append(_slot('generated', task.id, image))
        if slots:
            passed = tasks.browse([s['task_id'] for s in slots])
            for row in self._default_source_charts(passed):
                image = case._source_chart_image(plan.id, line.snapshot_id, row['task_id'], row['artifact_id'],
                                                 check_data=check_data)
                slots.append(_slot('source_chart', row['task_id'], image))
        if plan.payload.get('styling_mode', 'strict') != 'strict' and case._styling_job(plan).state == 'abandoned':
            slots, failed = [], usage.indices
        state = 'generating' if pending else 'review' if slots else 'failed'
        result = dict(slots=slots, failed=failed, skipped=skipped, pending=pending, state=state)
        reasons = []
        # Keep the plan's original inputs. Surface changes to the reviewer without
        # overriding a pending task, an empty result or an otherwise usable set.
        if state == 'review':
            if change := self._patrol_binding_change(line, usage.reference):
                reasons.append('binding_changed')
                result['binding_change'] = change
            current = self._wb_snapshot(case)
            if current != line.snapshot_id and not case._first_gallery_sync(line.snapshot_id, current, plan.payload):
                reasons.append('snapshot_changed')
                result['snapshot_changed'] = True
        # Approval reuses this method as a read-only validity check under its own lock.
        if line.state == 'generating':
            line._set(dict(state=state, reasons=reasons, decision=dict(line.decision, generation=result),
                           next_retry_at=fields.Datetime.now() + timedelta(seconds=30) if pending else False))
        return result
