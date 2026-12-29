"""Resume a single reserved gallery and inspect the existing image worker's results."""
from collections import defaultdict
from datetime import timedelta

from odoo import fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.meli_platform_adapter.transport import BffError

from ..domain.patrol_filter import evaluate
from .garment_generation import _targets
from .optimization import ImageUnavailable, PREFIX, bounded
from .patrol_policy import _identity, _utc
from .patrol_reference import _Pending
from .patrol_usage import USAGE, _object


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
        digest = bounded(dict(line_id=line.id, attempt=line.attempt, case_id=case.id,
                              snapshot_id=line.snapshot_id.id, expected_revision=line.decision['expected_revision'],
                              reference=usage.reference, allocation=line.decision['allocation']))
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
                self._patrol_check_target(line, case, groups)
                response = self._patrol_submit_reserved(line, usage, case, digest)
        except (_Pending, ImageUnavailable, OSError, AccessError):
            return self._patrol_retry_before_generation(line, 'generation_unavailable')
        except _VersionChanged:
            usage._set(dict(state='released'))
            decision = dict(line.decision)
            for key in ('reference', 'allocation', 'category', 'candidate_count', 'expected_revision'):
                decision.pop(key, None)
            line._set(dict(state='preparing', decision=decision, reasons=['version_changed'], next_retry_at=False))
            return dict(state=line.state, code='version_changed')
        except ValidationError as exc:
            if 'COS' in str(exc):
                return self._patrol_retry_before_generation(line, 'generation_unavailable')
            usage._set(dict(state='released'))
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
        history = self._patrol_last_change(target)
        current = evaluate(matches[0]['sku_qty'], line.orders, history['verified_at'], _utc(run.started_at), run.criteria)
        if history['unknown'] or not current['eligible']:
            raise ValidationError('商品已不符合巡检条件')

    def _patrol_binding_changed(self, line, ref):
        lookup = self._patrol_binding(line.decision['target'])
        binding = lookup['binding']
        current = (binding.id, binding.revision) if binding else (None, None)
        observed = (ref.get('target_binding_id', ref['binding_id']), ref.get('target_binding_rev', ref['binding_rev']))
        return bool(lookup['reason'] or ref['garment_id'] in lookup['excluded_garment_ids'] or current != observed)

    def _patrol_submit_reserved(self, line, usage, case, digest):
        library = self.env[PREFIX + 'library'].browse(usage.library_id.id)
        library._authorize('worker')
        library._lock()
        ref = usage.reference
        if ref['garment_id']:
            garment = self._garment_for_edit(ref['garment_id'])
            garment._lock()
        if binding_id := ref.get('target_binding_id', ref['binding_id']):
            self._bindings().browse(binding_id)._lock()
        if self._patrol_binding_changed(line, ref):
            raise ValidationError('图库绑定已变化')
        if ref['garment_id'] and garment.current_version_id.id != ref['version_id']:
            raise _VersionChanged('图库版本已变化')
        resolved = self._patrol_resolve_inputs(line, ref)
        code = line.decision['category']['code']
        groups = self._patrol_catalog({code}, library_id=library.id)
        selected = line.decision['allocation']
        if (self._patrol_category(line, line.snapshot_id, preview=True)['code'] != code
                or selected not in groups or library.id != selected['library_id']
                or any(usage[k] != selected[k] for k in (
                    'source_platform', 'source_item_id', 'group_key', 'result_hash', 'indices', 'digests'))):
            raise ValidationError('类别、爆款图库或构图清单已变化')
        resolved.update(targets=_targets(library, usage.indices), task_count=len(usage.indices))
        bounded(resolved)
        return case._submit_garment_plan(library, usage.indices, resolved, usage.request_key, digest, usage_id=usage.id)

    def _patrol_collect(self, line):
        usage = self._patrol_current_usage(line)
        self._patrol_check_attempt(line, usage)
        if line.state == 'generating' and self.env.uid != line.run_id.actor_id.id:
            raise AccessError('巡检执行人不匹配')
        try:
            return self._patrol_collect_results(line, usage)
        except ImageUnavailable:
            # A read-only review must never mutate an existing approval.
            if line.state != 'generating':
                raise
            return _defer(line, 'generation_unavailable')

    def _patrol_collect_results(self, line, usage):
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
        slots, failed, skipped, pending = [], [], [], []
        for index, target in zip(usage.indices, plan.payload['target_artifact_ids'], strict=True):
            attempts = by_target[target]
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
                case._require_passed_image_qc(task, [image], snapshot=line.snapshot_id)
            except ImageUnavailable:
                raise
            except ValidationError:
                failed.append(index)
                continue
            slots.append(_slot('generated', task.id, image))
        if slots:
            passed = tasks.browse([s['task_id'] for s in slots])
            for row in self._default_source_charts(passed):
                image = case._source_chart_image(plan.id, line.snapshot_id, row['task_id'], row['artifact_id'])
                slots.append(_slot('source_chart', row['task_id'], image))
        state = 'generating' if pending else 'review' if slots else 'failed'
        reasons = []
        if not pending:
            if self._patrol_binding_changed(line, usage.reference):
                state, reasons = 'needs_review', ['binding_changed']
            elif self._wb_snapshot(case) != line.snapshot_id:
                state, reasons = 'needs_review', ['snapshot_changed']
        result = dict(slots=slots, failed=failed, skipped=skipped, pending=pending, state=state)
        # Approval reuses this method as a read-only validity check under its own lock.
        if line.state == 'generating':
            line._set(dict(state=state, reasons=reasons, decision=dict(line.decision, generation=result),
                           next_retry_at=fields.Datetime.now() + timedelta(seconds=30) if pending else False))
        return result
