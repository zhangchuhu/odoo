"""Human review of one frozen generation attempt, independent of publication."""
from functools import cache

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from ..domain.patrol_filter import evaluate
from ..domain.patrol_target import verified_targets
from .garment_generation import _id
from .optimization import PREFIX, bounded
from .patrol_policy import _identity, _utc
from .patrol_run import LINE
from .patrol_scan import _order_page, _WEEK
from .workbench import _PATROL_APPROVAL


def _selection(slots, available, charts):
    if not isinstance(slots, list) or not slots or len(slots) > len(available):
        raise ValidationError('请至少选择一张商品图')
    by_id = {slot['artifact_id']: slot for slot in available}
    seen = set()
    ordered = []
    for slot in slots:
        if (not isinstance(slot, dict) or not _id(slot.get('task_id'))
                or not isinstance(slot.get('artifact_id'), str) or by_id.get(slot['artifact_id']) != slot
                or slot['digest'] in seen):
            raise ValidationError('图片不属于当前清单、质检未通过或重复')
        seen.add(slot['digest'])
        ordered.append(by_id[slot['artifact_id']])
    first = ordered[0]
    if first['kind'] != 'generated' or first['task_id'] in charts:
        raise ValidationError('尺码表不能作为主图')
    return ordered


class PatrolReview(models.Model):
    _inherit = PREFIX + 'case'

    def _patrol_review_line(self, line_id, *, writer=False):
        self._authorize()
        if self.env.su or not _id(line_id) or (writer and not self.env.user.has_group('meli_bff.group_writer')):
            raise AccessError('请使用有店铺写入权限的操作员账号审批')
        line = self.env[LINE].sudo().search([('id', '=', line_id), ('company_id', '=', self.env.company.id)])
        if (not line or line.run_id.company_id != self.env.company or line.run_id.mode == 'preview'
                or line.run_id.state != 'complete' or not line.case_id):
            raise AccessError('无权审批此巡检明细')
        self._check_wb_owner(line.shop_id.id)
        shop = self._patrol_shop(line.shop_id.id, _identity(line.run_id))
        case = self._wb_case(line.case_id.id, True)
        if case.shop_id != shop or case.company_id != self.env.company or case.variant_item_id != line.item_id:
            raise AccessError('商品或店铺归属不匹配')
        return line

    def _patrol_scope(self, line):
        """Return a publication target before any proposal exists. Verify site SKUs on the same reads."""
        shop = self._patrol_shop(line.shop_id.id, _identity(line.run_id))
        case = self._wb_case(line.case_id.id, True)
        snapshot = self._wb_snapshot(case)
        if (case.company_id != self.env.company or line.company_id != self.env.company
                or case.shop_id != shop or case.variant_identity != line.variant_identity
                or case.variant_members != line.members or not snapshot or snapshot != line.snapshot_id
                or snapshot.payload.get('item_id') != line.item_id
                or case.revision != line.decision['expected_revision'] or case.collection or case.collection_archived):
            raise ValidationError('商品或快照已变化，请重新核对')

        @cache
        def get(path):
            return self._image_publish_read(shop, path)

        scope = self._image_publish_scope(case, snapshot, shop, line.members[0] if line.members else None, get=get)
        info = dict(_identity(shop), company_id=shop.company_id.id, shop_id=shop.id, account_type=shop.account_type)
        groups = verified_targets(info, get('/marketplace/items/' + line.item_id),
                                  get('/marketplace/items/' + scope['parent_id']), scope)
        matches = [g['target'] for g in groups if not g['reason'] and g['target']['variant_key'] == line.variant_key]
        if (len(matches) != 1 or sorted(scope.get('selected_group_variant_ids', [])) != line.members
                or sorted(scope.get('allowed_variant_ids', [])) != line.members
                or any(matches[0].get(k) != v for k, v in line.decision['target'].items() if k != 'thumbnail')):
            raise ValidationError('平台在售状态、影响范围或原图已变化，请重新核对')
        return scope

    def _patrol_manifest(self, line, usage, scope, rev, slots=None, *, editing=False):
        result = self._patrol_collect(line)
        if result['state'] != 'review':
            raise ValidationError('任务、快照或图库绑定已变化，请重新核对')
        available = result['slots']
        tasks = self.env[PREFIX + 'task'].browse([s['task_id'] for s in available if s['kind'] == 'generated'])
        charts = [t.id for t in tasks if t.result['image'].get('role') == 'size_chart']
        if slots is None:
            slots = (line.manifest or {}).get('slots', available)
        if editing:
            slots = _selection(slots, available, charts)
        capacity, code = self._image_publish_capacity(line.case_id, dict(scope), len(slots))
        if not line.members and len(scope['picture_ids']) + len(slots) > min(50, scope['picture_limit']):
            code = 'temporary_picture_limit'
        if editing and (code or len(slots) > 50):
            raise ValidationError('图片数量超过平台限制，请调整清单')
        manifest = dict(line_id=line.id, revision=rev, attempt=line.attempt, case_id=line.case_id.id,
                        snapshot_id=line.snapshot_id.id, case_revision=line.case_id.revision, shop_id=line.shop_id.id,
                        plan_id=usage.plan_id.id, plan_digest=usage.plan_id.digest, scope=scope, slots=slots,
                        default_slots=available, chart_task_ids=charts, failed=result['failed'], skipped=result['skipped'],
                        result_hashes=[bounded(t.result) for t in tasks], capacity=capacity, limit_code=code)
        manifest['digest'] = bounded(manifest)
        return manifest

    @api.model
    def workbench_patrol_review(self, line_id: int) -> dict:
        line = self._patrol_review_line(line_id)
        if line.state != 'review' and not (line.confirmation_id and line.manifest):
            raise ValidationError('当前巡检明细没有可审批的图片')
        usage = self._patrol_current_usage(line)
        self._patrol_check_attempt(line, usage)
        manifest = line.manifest
        if line.state == 'review':
            manifest = self._patrol_manifest(line, usage, self._patrol_scope(line), line.revision)
        plan = usage.plan_id.payload
        reference = usage.reference
        changed = bool(reference['garment_id'] and self.env[PREFIX + 'garment'].browse(
            reference['garment_id']).current_version_id.id != reference['version_id'])
        return dict(manifest, state=line.state, revision=line.revision, shop_name=line.shop_id.name,
                    run_id=line.run_id.id, target=line.decision['target'], reference=reference,
                    reference_artifact_ids=plan['source_artifact_ids'], version_changed=changed,
                    allocation=line.decision['allocation'], target_artifact_ids=plan['target_artifact_ids'],
                    confirmation_id=line.confirmation_id.id, proposal_id=line.proposal_id.id,
                    can_approve=line.state == 'review' and self.env.user.has_group('meli_bff.group_writer'),
                    publish_enabled=self._store_feature('patrol_publish_enabled'))

    def _patrol_review_action(self, action, line_id, rev, key, **inputs):
        if not _id(rev):
            raise ValidationError('审批版本无效')
        line = self._patrol_review_line(line_id, writer=action in ('draft', 'approve'))
        ui, key, request, prior = self._patrol_request(action, key, line_id, rev, inputs)
        if prior:
            return prior
        if line.state != 'review' or line.revision != rev:
            raise ValidationError('审批单已变化，请刷新')
        line = line.with_env(ui.env).sudo()
        scope = ui._patrol_scope(line) if action in ('draft', 'approve') else None
        redo = ui._patrol_redo_eligibility(line) if action == 'redo' else None

        # Read the marketplace before acquiring any product lock. Serialize with
        # changes to binding, SKU membership, task results and other reviewers.
        ui._binding_guard_stores([line.shop_id.id])
        ui._variant_creation_lock(line.shop_id, line.item_id)
        line._lock()
        if line.state != 'review' or line.revision != rev or line.confirmation_id or line.lease_id:
            raise ValidationError('审批单已变化，请刷新')
        usage = ui._patrol_current_usage(line)
        ui._patrol_check_attempt(line, usage)
        usage._lock()
        case = ui._wb_case(line.case_id.id, True)
        case._lock()
        if usage.state != 'used' or not usage.plan_id:
            raise ValidationError('生成计划已失效')
        if binding_id := usage.reference.get('target_binding_id', usage.reference['binding_id']):
            ui._bindings().browse(binding_id)._lock()
        vals = dict(revision=rev + 1, next_retry_at=False, retry_count=0, reasons=[])
        event = dict(action=action, actor_id=ui.env.uid, at=fields.Datetime.to_string(fields.Datetime.now()))
        if action in ('draft', 'approve'):
            draft = action == 'draft'
            manifest = ui._patrol_manifest(line, usage, scope, rev + int(draft), inputs.get('slots'), editing=True)
            vals.update(manifest=manifest, manifest_revision=manifest['revision'])
            if not draft:
                if manifest['digest'] != inputs['digest']:
                    raise ValidationError('审批清单或影响范围已变化，请重新预览')
                if (manifest['failed'] or manifest['skipped']) and not inputs['accept_partial']:
                    raise ValidationError('请确认排除失败和跳过的构图')
                ui._patrol_confirm_manifest(line, usage, manifest, vals, event, inputs['accept_partial'])
        else:
            generation = ui._patrol_collect(line)
            if generation['pending']:
                raise ValidationError('生成任务仍在处理中，请等待结果核对完成')
            event.update(generation=generation, manifest=line.manifest)
            usage._set(dict(decision=event))
            if action == 'skip':
                vals.update(state='skipped')
            else:
                decision = dict(line.decision, redo=redo)
                for name in ('reference', 'allocation', 'category', 'generation', 'candidate_count', 'expected_revision'):
                    decision.pop(name, None)
                vals.update(state='preparing', decision=decision, manifest=None, manifest_revision=0)
        line._set(vals)
        response = dict(state=line.state, revision=line.revision, confirmation_id=line.confirmation_id.id,
                        digest=(line.manifest or {}).get('digest'), publish_enabled=ui._store_feature('patrol_publish_enabled'))
        return ui._patrol_receipt(line, key, request, response)

    def _patrol_confirm_manifest(self, line, usage, manifest, vals, event, accept_partial):
        tasks, charts = [], []
        for index, slot in enumerate(manifest['slots']):
            if slot['kind'] == 'generated':
                tasks.append(slot['task_id'])
            else:
                charts.append(dict(index=index, task_id=slot['task_id'], artifact_id=slot['artifact_id']))
        approver = self.with_context(_patrol_approval=_PATROL_APPROVAL)
        proposal = approver.workbench_image_plan_propose(line.case_id.id, usage.plan_id.id, tasks, source_charts=charts)
        confirmation = approver.workbench_confirm(line.case_id.id, proposal['id'], proposal['digest'])
        vals.update(state='approved', approved_by=self.env.uid, approved_at=event['at'],
                    proposal_id=proposal['id'], confirmation_id=confirmation)
        usage._set(dict(confirmation_id=confirmation, decision=dict(event, accept_partial=accept_partial,
                        manifest=manifest, proposal_id=proposal['id'], proposal_digest=proposal['digest'])))

    def _patrol_redo_eligibility(self, line):
        """Keep the original scan evidence intact. Redo uses a new complete 168-hour window."""
        shop = self._patrol_shop(line.shop_id.id, _identity(line.run_id))
        groups = self._patrol_targets(shop.id, line.item_id)
        self._patrol_check_target(line, self._wb_case(line.case_id.id, True), groups)
        current = next(g for g in groups if not g['reason'] and g['target']['variant_key'] == line.variant_key)
        end = _utc(fields.Datetime.now())
        cp = dict(items=[line.item_id], stage='orders', offset=0, orders={}, splits=[],
                  windows=[[(end - _WEEK).isoformat(), end.isoformat()]])
        try:
            read = self._screen_reader(shop)
            self._screen_verify_identity(shop, read)
            while cp['stage'] == 'orders':
                _order_page(line.run_id, cp, read)
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise ValidationError('近期订单无法核验，请稍后重试') from exc
        orders = cp['orders'].get(line.item_id, 0)
        history = self._patrol_last_change(current['target'])
        result = evaluate(current['sku_qty'], orders, history['verified_at'], end, line.run_id.criteria)
        if history['unknown'] or not result['eligible']:
            raise ValidationError('商品已不符合巡检条件')
        return dict(result, orders=orders, sku_qty=current['sku_qty'], checked_at=end.isoformat())

    @api.model
    def workbench_patrol_save_draft(self, line_id: int, slots: list[dict], rev: int, key: str) -> dict:
        if not isinstance(slots, list):
            raise ValidationError('清单格式无效')
        return self._patrol_review_action('draft', line_id, rev, key, slots=slots)

    @api.model
    def workbench_patrol_approve(self, line_id: int, digest: str, accept_partial: bool, rev: int, key: str) -> dict:
        if not isinstance(digest, str) or type(accept_partial) is not bool:
            raise ValidationError('审批摘要或部分成功确认无效')
        return self._patrol_review_action('approve', line_id, rev, key, digest=digest, accept_partial=accept_partial)

    @api.model
    def workbench_patrol_redo(self, line_id: int, rev: int, key: str) -> dict:
        return self._patrol_review_action('redo', line_id, rev, key)

    @api.model
    def workbench_patrol_skip(self, line_id: int, rev: int, key: str) -> dict:
        return self._patrol_review_action('skip', line_id, rev, key)
