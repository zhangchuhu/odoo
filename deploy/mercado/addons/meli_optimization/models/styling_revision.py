"""Branch from an approved-for-review gallery without running allocation again."""
from uuid import uuid4

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .garment_generation import _id, _targets
from .optimization import ExactJson, PREFIX, bounded
from .patrol_run import LINE
from .patrol_usage import USAGE


REVISION = PREFIX + 'styling.revision'


class StylingRevision(models.Model):
    _name = REVISION
    _inherit = PREFIX + 'protected'
    _description = 'Patrol styling revision and original review snapshot'
    _internal_only = True

    root_plan_id = fields.Many2one(PREFIX + 'artifact', required=True, ondelete='restrict', index=True)
    parent_plan_id = fields.Many2one(PREFIX + 'artifact', required=True, ondelete='restrict')
    plan_id = fields.Many2one(PREFIX + 'artifact', ondelete='restrict')
    line_id = fields.Many2one(LINE, required=True, ondelete='restrict', index=True)
    usage_id = fields.Many2one(USAGE, ondelete='restrict')
    actor_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    request_key = fields.Char(required=True)
    styling_mode = fields.Char(required=True)
    allow_fallback = fields.Boolean(default=False)
    previous_manifest = ExactJson(required=True)
    previous_decision = ExactJson(required=True)
    state = fields.Selection([(s, s) for s in ('pending', 'complete', 'failed')], required=True, default='pending')

    _one_pending = models.UniqueIndex("(root_plan_id) WHERE state = 'pending'", '已有待完成的重做请求')
    _one_child = models.Constraint('UNIQUE(plan_id)', '该版本已登记')
    _one_request = models.Constraint('UNIQUE(company_id, request_key)', '重复提交')


class PatrolStylingVersion(models.Model):
    _inherit = PREFIX + 'case'

    def _patrol_versions(self, line, usage, manifest):
        family = self._styling_family(usage)
        versions = []
        for number, row in enumerate(family, 1):
            saved = (row.decision or {}).get('manifest') or {}
            current = row == usage
            state = 'current' if current else 'available' if saved else 'failed'
            summary = self._styling_summary(row.plan_id)
            versions.append(dict(version=number, plan_id=row.plan_id.id, state=state, styling_mode=summary['mode'],
                                 slots=(manifest if current else saved).get('slots', [])))
        selected = {s['task_id'] for s in manifest['slots'] if s['kind'] == 'generated'}
        targets = {t.payload['target_artifact_id'] for t in self.env[PREFIX + 'task'].browse(list(selected))}
        excluded = [i for i, target in enumerate(usage.plan_id.payload['target_artifact_ids']) if target not in targets]
        styling = self._styling_summary(usage.plan_id)
        modes = self._styling_modes(line.shop_id.id)
        return dict(root_plan_id=family[0].plan_id.id, versions=versions, excluded_indices=excluded,
                    styling=styling, styling_mode=styling['mode'], styling_modes=modes,
                    can_restyle=(line.state == 'review' and not manifest.get('snapshot_changed')
                                 and any(mode != styling['mode'] for mode in modes)
                                 and self.env.user.has_group('meli_bff.group_writer')))

    def _require_settled_styling_plan(self, usage):
        if usage.plan_id.payload.get('styling_mode', 'strict') != 'strict':
            job = self._styling_job(usage.plan_id)
            if not job or job.state not in ('reviewed', 'needs_review', 'abandoned'):
                raise ValidationError('请等待整组搭配核对完成')
        tasks = self._patrol_plan_tasks(usage.plan_id)
        for task in tasks:
            task._lock()
        if (not tasks or any(t.state not in ('succeeded', 'failed', 'skipped', 'cancelled') for t in tasks)
                or self.env[PREFIX + 'external.request'].sudo().search_count([
                    ('task_id', 'in', tasks.ids), ('retry_superseded', '=', False),
                    ('state', 'in', ('unknown', 'dispatched'))], limit=1)):
            raise ValidationError('生成任务仍在处理中，请等待结果核对完成')

    @api.model
    def workbench_patrol_restyle(self, line_id, plan_id, rev, digest, styling_mode, key, allow_fallback=False):
        if (not _id(plan_id) or not isinstance(styling_mode, str) or not isinstance(digest, str)
                or type(allow_fallback) is not bool):
            raise ValidationError('请核对生成计划、模式和审批版本')
        inputs = dict(plan_id=plan_id, styling_mode=styling_mode, digest=digest)
        if allow_fallback:
            inputs['allow_fallback'] = True
        return self._patrol_review_action('restyle', line_id, rev, key, **inputs)

    @api.model
    def workbench_select_styling_version(self, root_plan_id, plan_id, revision, digest, key):
        if not _id(root_plan_id) or not _id(plan_id) or not isinstance(digest, str):
            raise ValidationError('生成版本无效')
        self._authorize()
        root = self.env[USAGE].sudo().search([
            ('company_id', '=', self.env.company.id), ('plan_id', '=', root_plan_id)])
        if not root or root.restyle_of_usage_id:
            raise AccessError('无权操作此生成版本')
        if not root.line_id:
            return self._select_manual_styling_version(root_plan_id, plan_id, revision, digest, key)
        return self._patrol_review_action('select_version', root.line_id.id, revision, key,
                                          root_plan_id=root_plan_id, plan_id=plan_id, digest=digest)

    def _patrol_change_version(self, action, line, usage, scope, inputs, event, key, vals):
        if (line.publication_id or line.proposal_id or usage.confirmation_id
                or self._wb_snapshot(line.case_id) != line.snapshot_id):
            raise ValidationError('商品快照或审批状态已变化')
        self._require_settled_styling_plan(usage)
        manifest = self._patrol_manifest(line, usage, scope, line.revision)
        if inputs['digest'] != manifest['digest']:
            raise ValidationError('审批清单或影响范围已变化，请重新预览')
        root = self._styling_root(usage)
        event.update(manifest=manifest, source_decision=line.decision, plan_id=inputs['plan_id'])
        if action == 'restyle':
            mode = inputs['styling_mode']
            options = self._check_styling_options(line.shop_id.id, inputs)
            if usage.plan_id.id != inputs['plan_id'] or self._styling_summary(usage.plan_id)['mode'] == mode:
                raise ValidationError('请选择当前版本以外的生成模式')
            version = self.env[REVISION].sudo()._append(dict(
                company_id=line.company_id.id, line_id=line.id, actor_id=self.env.uid, request_key=key,
                root_plan_id=root.plan_id.id, parent_plan_id=usage.plan_id.id, styling_mode=mode,
                allow_fallback=options['allow_fallback'], previous_manifest=manifest, previous_decision=line.decision))
            cp = dict(kind='restyle', stage='queued', usage_id=usage.id, revision_id=version.id)
            event.update(styling_mode=mode, allow_fallback=version.allow_fallback, revision_id=version.id)
            vals.update(state='preparing', manifest=None, manifest_revision=0, redo_checkpoint=cp,
                        decision=dict(line.decision, eligible=False, redo=dict(kind='restyle', stage='queued')))
        else:
            selected = self._styling_family(usage).filtered(lambda row: row.plan_id.id == inputs['plan_id'])
            saved = selected.decision if selected else {}
            if (root.plan_id.id != inputs['root_plan_id'] or not selected or selected == usage
                    or selected.confirmation_id or not (saved or {}).get('source_decision')):
                raise ValidationError('当前版本不可选择，请重新核对')
            selected._lock()
            self._require_settled_styling_plan(selected)
            with self.env.cr.savepoint():
                line._set(dict(attempt=selected.attempt, decision=saved['source_decision'], manifest=saved['manifest']))
                self._patrol_check_attempt(line, selected)
                self._patrol_restyle_sources(line, selected)
                self._invalidate_styling_confirmation(selected.plan_id)
                preview = self._patrol_manifest(line, selected, scope, vals['revision'])
                if preview['default_slots'] != saved['manifest']['default_slots']:
                    raise ValidationError('历史版本候选已变化，请重新核对')
                vals.update(manifest=preview, manifest_revision=preview['revision'])
        usage._set(dict(decision=event))

    def _patrol_restyle_sources(self, line, usage):
        """Validate the original gallery, independent of a later ranking or preference."""
        plan = usage.plan_id
        payload = plan.payload
        library = usage.library_id.with_env(self.env)
        library._authorize('worker')
        library._lock()
        if usage.reference['garment_id']:
            self._garment_for_edit(usage.reference['garment_id'])._lock()
        preferred = {usage.group_key: [usage.source_item_id, None]}
        if (plan.case_id != line.case_id or plan.digest != bounded(payload)
                or payload.get('selection_version') != 2 or payload['snapshot_id'] != line.snapshot_id.id
                or payload['library_id'] != library.id or payload['library_result_hash'] != library.result_hash
                or payload['selected_indices'] != usage.indices or self._patrol_plan_targets(plan, library) != usage.digests
                or line.decision['allocation'] not in self._patrol_catalog(set(), library_id=library.id, preferred=preferred)):
            raise ValidationError('原爆款图组或构图已变化，请重新选图')
        actor = self._patrol_actor(line.run_id, line.run_id.actor_id)
        resolved = actor._patrol_resolve_inputs(line.with_env(actor.env).sudo(), usage.reference)
        frozen = payload['source_manifest']
        anchor = next((r['ref'] for r in frozen if r['artifact_id'] == payload['anchor_artifact_id']), None)
        if (resolved['target_color'] != payload['target_color'] or resolved['anchor_ref'] != anchor
                or [r['origins'] for r in resolved['sources']] != [r['origins'] for r in frozen]
                or [r['digest'] for r in resolved['sources']] != [r['digest'] for r in frozen]):
            raise ValidationError('原服装依据或同色参考已变化，请重新选图')
        resolved.update(targets=_targets(library, usage.indices), task_count=len(usage.indices))
        return library, resolved

    def _patrol_pending_restyle(self, line):
        version = self.env[REVISION].sudo().search([
            ('company_id', '=', line.company_id.id), ('line_id', '=', line.id), ('state', '=', 'pending')])
        version.ensure_one()
        return version

    def _patrol_reserve_restyle(self, line, cp, decision):
        self._binding_guard_stores([line.shop_id.id])
        self._variant_creation_lock(line.shop_id, line.item_id)
        line._lock()
        original = self._patrol_current_usage(line)
        original._lock()
        line.case_id._lock()
        version = self._patrol_pending_restyle(line)
        if (version.id != cp['revision_id'] or original.plan_id != version.parent_plan_id
                or original.id != cp['usage_id'] or line.confirmation_id or line.publication_id):
            raise ValidationError('生成版本已变化')
        self._require_settled_styling_plan(original)
        self._patrol_restyle_sources(line, original)
        self._check_styling_options(line.shop_id.id, dict(styling_mode=version.styling_mode,
                                                         allow_fallback=version.allow_fallback))
        attempt = self._patrol_next_attempt(line)
        usage = self.env[USAGE].sudo()._append(dict(
            company_id=line.company_id.id, line_id=line.id, case_id=line.case_id.id, shop_id=line.shop_id.id,
            library_id=original.library_id.id, restyle_of_usage_id=original.id, attempt=attempt, request_key=str(uuid4()),
            state='reserved', origin='patrol', **{k: original[k] for k in (
                'item_id', 'variant_key', 'variant_identity', 'source_item_id', 'source_platform',
                'group_key', 'result_hash', 'reference', 'digests', 'indices')}))
        version._set(dict(usage_id=usage.id))
        decision.update(redo=dict(decision['redo'], kind='restyle'), styling_revision_id=version.id)
        for name in ('generation', 'partial_review'):
            decision.pop(name, None)
        line._set(dict(state='reserved', decision=decision, attempt=attempt, reasons=[], redo_checkpoint=None,
                       next_retry_at=False, retry_count=0))
        return dict(state='reserved')

    def _patrol_submit_restyle(self, line, usage, case, digest):
        version = self._patrol_pending_restyle(line)
        parent = usage.restyle_of_usage_id
        if (version.usage_id != usage or version.parent_plan_id != parent.plan_id or parent.line_id != line
                or parent.reference != usage.reference or line.decision['styling_revision_id'] != version.id):
            raise ValidationError('生成版本与预占不匹配')
        actor = self._patrol_actor(line.run_id, version.actor_id)
        actor._patrol_review_line(line.id, writer=True)
        self._require_settled_styling_plan(parent)
        library, resolved = self._patrol_restyle_sources(line, parent)
        resolved.update(styling_mode=version.styling_mode, allow_restyle=False, allow_fallback=version.allow_fallback)
        bounded(resolved)
        response = case._submit_garment_plan(library, usage.indices, resolved, usage.request_key, digest, usage_id=usage.id)
        version._set(dict(plan_id=response['generation_plan_id']))
        return response

    def _patrol_finish_restyle(self, line, state):
        version = self._patrol_pending_restyle(line)
        version._set(dict(state='complete' if state == 'review' else 'failed'))
        if state != 'failed':
            return
        # Return the draft only. The next review rebuilds scope, slots and digest
        # from current evidence before any approval or change of version.
        parent = self.env[USAGE].sudo().search([
            ('line_id', '=', line.id), ('plan_id', '=', version.parent_plan_id.id)])
        self._invalidate_styling_confirmation(parent.plan_id)
        line._set(dict(state='review', attempt=parent.attempt, decision=version.previous_decision,
                       manifest=version.previous_manifest, manifest_revision=0, revision=line.revision + 1,
                       redo_checkpoint=None, reasons=['restyle_failed'], retry_count=0, next_retry_at=False))
