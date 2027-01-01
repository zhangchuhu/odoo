"""Manual version changes are serialized with image confirmation on the case."""
from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .garment_generation import _id
from .optimization import ExactJson, PREFIX, bounded
from .patrol_usage import USAGE


EVENT = PREFIX + 'styling.manual.event'


class StylingManualEvent(models.Model):
    _name = EVENT
    _inherit = PREFIX + 'protected'
    _description = 'Manual styling version selection and receipt'
    _internal_only = True

    root_usage_id = fields.Many2one(USAGE, required=True, ondelete='restrict', index=True)
    parent_usage_id = fields.Many2one(USAGE, required=True, ondelete='restrict')
    selected_usage_id = fields.Many2one(USAGE, required=True, ondelete='restrict')
    request_key = fields.Char(required=True)
    request_hash = fields.Char(required=True)
    actor_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    response = ExactJson(required=True)

    _one_request = models.Constraint('UNIQUE(company_id, request_key)', '版本请求已登记')


class ManualStylingVersion(models.Model):
    _inherit = PREFIX + 'case'

    def _manual_usage(self, plan_id):
        self.ensure_one()
        return self.env[USAGE].sudo().search([
            ('case_id', '=', self.id), ('company_id', '=', self.company_id.id),
            ('origin', '=', 'garment'), ('plan_id', '=', plan_id)])

    def _manual_version_state(self, root):
        change = self.env[EVENT].sudo().search([('root_usage_id', '=', root.id)], order='id desc', limit=1)
        selected = change.selected_usage_id or root
        # No state changes on reads. Failed children fall back only when every
        # request is settled, never while a host is still reconciling a result.
        while selected.restyle_of_usage_id:
            if self._styling_job(selected.plan_id).state == 'abandoned':
                selected = selected.restyle_of_usage_id
                continue
            tasks = self._patrol_plan_tasks(selected.plan_id)
            if (not tasks or any(t.state not in ('failed', 'cancelled', 'skipped') for t in tasks)
                    or self.env[PREFIX + 'external.request'].sudo().search_count([
                        ('task_id', 'in', tasks.ids), ('retry_superseded', '=', False),
                        ('state', 'in', ('unknown', 'dispatched'))], limit=1)):
                break
            selected = selected.restyle_of_usage_id
        return selected, change.id or 0

    def _manual_version_stamp(self, plan_id):
        usage = self._manual_usage(plan_id)
        if not usage:
            return {}
        selected, revision = self._manual_version_state(self._styling_root(usage))
        if usage != selected:
            raise ValidationError('请先选择此版本并重新预览')
        return dict(styling_revision=revision) if revision else {}

    def _check_manual_version(self, plan, payload=None):
        stamp = self._manual_version_stamp(plan.id)
        if payload is not None and stamp.get('styling_revision') != payload.get('styling_revision'):
            raise ValidationError('版本已变化，请重新生成审批清单')
        if stamp:
            self._require_settled_styling_plan(self._manual_usage(plan.id))

    def _manual_styling_versions(self):
        self.ensure_one()
        rows = self.env[USAGE].sudo().search([
            ('company_id', '=', self.env.company.id), ('case_id', '=', self.id),
            ('origin', '=', 'garment'), ('state', '=', 'used')], order='id')
        groups = {}
        for usage in rows:
            root = self._styling_root(usage)
            groups.setdefault(root, []).append(usage)
        result = {}
        modes = self._styling_modes(self.shop_id.id)
        tasks = self.env[PREFIX + 'task'].sudo().browse([tid for row in rows for tid in row.task_ids])
        states = {t.id: t.state for t in tasks}
        for root, family in groups.items():
            selected, revision = self._manual_version_state(root)
            digest = bounded([root.plan_id.id, selected.plan_id.id, self.revision, revision,
                              [row.plan_id.digest for row in family]])
            terminal = all(states.get(tid) in ('succeeded', 'failed', 'skipped', 'cancelled')
                           for tid in selected.task_ids)
            editable = (terminal and not self._manual_family_confirmed(family)
                        and self._styling_summary(selected.plan_id)['state'] in ('strict', 'reviewed', 'needs_review', 'abandoned'))
            for number, usage in enumerate(family, 1):
                plan = usage.plan_id
                active = selected == usage
                mode = self._styling_summary(plan)['mode']
                result[str(plan.id)] = dict(root_plan_id=root.plan_id.id, revision=revision, digest=digest,
                                            active=active, version=number, styling_mode=mode,
                                            can_select=editable and not active and any(
                                                states.get(tid) == 'succeeded' for tid in usage.task_ids),
                                            can_restyle=editable and active and plan.payload.get('input_revision') == self.revision
                                            and any(m != mode for m in modes))
        return result

    def _manual_restyle_inputs(self, usage):
        plan = usage.plan_id
        p = plan.payload
        library = usage.library_id.with_env(self.env)
        library._authorize('worker')
        library._lock()
        if (plan.case_id != self or plan.company_id != self.company_id or plan.digest != bounded(p)
                or p.get('selection_version') != 2 or p['input_revision'] != self.revision
                or p['snapshot_id'] != self._wb_snapshot(self).id or p['library_id'] != library.id
                or p['library_result_hash'] != library.result_hash or p['selected_indices'] != usage.indices
                or self._patrol_plan_targets(plan, library) != usage.digests):
            raise ValidationError('商品、快照或爆款图组已变化，请重新选图')
        frozen = p['source_manifest']
        origins = [o for row in frozen for o in row['origins']]
        company = [o for o in origins if 'garment_id' in o]
        garment = None
        if company:
            garment = dict(id=company[0]['garment_id'], version_id=company[0]['version_id'],
                           line_ids=[o['line_id'] for o in company])
            self._garment_for_edit(garment['id'])._lock()
        anchor = next((r['ref'] for r in frozen if r['artifact_id'] == p['anchor_artifact_id']), None)
        selection = dict(case_id=self.id, expected_revision=self.revision, snapshot_id=p['snapshot_id'],
                         indices=usage.indices, library_id=library.id, garment=garment, anchor_ref=anchor,
                         snapshot_ids=[int(o['artifact_id']) for o in origins if 'snapshot_id' in o])
        resolved = self._garment_resolve(selection)
        if (resolved['blockers'] or resolved['target_color'] != p['target_color'] or resolved['anchor_ref'] != anchor
                or [r['digest'] for r in resolved['targets']] != usage.digests
                or [r['origins'] for r in frozen] != [r['origins'] for r in resolved['sources']]):
            raise ValidationError('服装来源或同色依据已变化，请重新选图')
        return library, resolved

    def _manual_version_lock(self, root):
        self._patrol_guard_manual(self)
        self._lock()
        root._lock()
        self._bump_qc_revision()
        family = self._styling_family(root)
        if self._manual_family_confirmed(family):
            raise ValidationError('此图组已经确认，不能再切换版本')
        return family

    def _manual_family_confirmed(self, family):
        plans = {row.plan_id.id for row in family}
        tasks = {tid for usage in family for tid in usage.task_ids}
        confirmations = self.env[PREFIX + 'confirmation'].sudo().search([('proposal_id.case_id', '=', self.id)])
        for proposal in confirmations.proposal_id:
            p = proposal.payload
            if p.get('action') == 'images' and (p.get('generation_plan_id') in plans or p.get('task_id') in tasks):
                return True
        return False

    @api.model
    def workbench_restyle_plan(self, case_id, plan_id, expected_revision, styling_mode, key, allow_fallback=False):
        if (not all(map(_id, (case_id, plan_id, expected_revision))) or not isinstance(styling_mode, str)
                or type(allow_fallback) is not bool):
            raise ValidationError('商品、生成版本或模式无效')
        case = self._wb_case(case_id, True)
        usage = case._manual_usage(plan_id)
        if not usage or case.company_id != self.env.company:
            raise AccessError('无权操作此生成计划')
        return case._manual_version_action(usage, expected_revision, key, styling_mode=styling_mode,
                                           allow_fallback=allow_fallback)

    def _select_manual_styling_version(self, root_plan_id, plan_id, revision, digest, key):
        if not _id(revision):
            raise ValidationError('生成版本无效')
        usage = self.env[USAGE].sudo().search([
            ('company_id', '=', self.env.company.id), ('plan_id', '=', plan_id), ('origin', '=', 'garment')])
        if not usage or self._styling_root(usage).plan_id.id != root_plan_id:
            raise ValidationError('请选择同一图组的版本')
        case = self._wb_case(usage.case_id.id, True)
        return case._manual_version_action(usage, revision, key, digest=digest)

    def _manual_version_action(self, usage, revision, key, *, styling_mode=None, digest=None, allow_fallback=False):
        action = 'manual_restyle' if styling_mode is not None else 'manual_select'
        inputs = [self.id, usage.plan_id.id, revision, styling_mode, digest]
        if allow_fallback:
            inputs.append(dict(allow_fallback=True))
        ui, key, request, _ = self._patrol_request(action, key, *inputs)
        events = ui.env[EVENT].sudo()
        prior = events.search([('company_id', '=', ui.company_id.id), ('request_key', '=', key)])
        if prior:
            if prior.request_hash != request:
                raise ValidationError('此请求标识已用于其他版本')
            return dict(prior.response)
        root = ui._styling_root(usage)
        family = ui._manual_version_lock(root)
        active, current = ui._manual_version_state(root)
        ui._require_settled_styling_plan(active)
        if styling_mode is not None:
            if (usage != active or ui.revision != revision
                    or ui._styling_summary(usage.plan_id)['mode'] == styling_mode):
                raise ValidationError('商品或模式已变化，请重新预览')
            ui._garment_access(write=True)
            options = ui._check_styling_options(ui.shop_id.id, dict(styling_mode=styling_mode,
                                                                     allow_fallback=allow_fallback))
            if ui.env[PREFIX + 'garment.request'].sudo().search_count([
                    ('company_id', '=', ui.company_id.id), ('request_key', '=', key)], limit=1):
                raise ValidationError('此请求标识已经使用')
            library, resolved = ui._manual_restyle_inputs(active)
            resolved.update(options)
            with self.env.cr.savepoint():
                response = ui._submit_garment_plan(library, usage.indices, resolved, key, request)
                selected = ui._manual_usage(response['generation_plan_id'])
                selected._set(dict(restyle_of_usage_id=active.id))
                ui._invalidate_styling_confirmation(active.plan_id)
                response.update(state='generating')
        else:
            info = ui._manual_styling_versions().get(str(usage.plan_id.id))
            if (not info or active == usage or usage not in family or revision != current or info['digest'] != digest):
                raise ValidationError('生成版本已变化，请重新预览')
            ui._require_settled_styling_plan(usage)
            ui._manual_restyle_inputs(usage)
            if not any(t.state == 'succeeded' for t in ui._patrol_plan_tasks(usage.plan_id)):
                raise ValidationError('此版本没有可用候选')
            selected = usage
            ui._invalidate_styling_confirmation(selected.plan_id)
            response = dict(state='review', generation_plan_id=selected.plan_id.id)
        events._append(dict(company_id=ui.company_id.id, actor_id=ui.env.uid, root_usage_id=root.id,
                            parent_usage_id=active.id, selected_usage_id=selected.id,
                            request_key=key, request_hash=request, response=response))
        return response
