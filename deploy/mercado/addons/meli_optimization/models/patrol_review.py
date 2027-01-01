"""Human review of one frozen generation attempt, independent of publication."""
from copy import deepcopy
from datetime import timedelta
from functools import cache

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from ..domain.patrol_target import verified_targets
from ..domain.screening import ScreeningCheckError, timestamp
from .garment_generation import _id, _ids
from .optimization import PREFIX, bounded
from .patrol_generation import _composition_changed
from .patrol_policy import _identity, _utc
from .patrol_run import LINE
from .patrol_scan import _groups, _order_page, restart_orders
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

    def _patrol_scope(self, line, *, preview=False, capture=None):
        """Return a publication target before any proposal exists. Verify site SKUs on the same reads."""
        shop = self._patrol_shop(line.shop_id.id, _identity(line.run_id))
        case = self._wb_case(line.case_id.id, True)
        snapshot = self._wb_snapshot(case)
        changed = snapshot != line.snapshot_id
        synced = changed and case._first_gallery_sync(
            line.snapshot_id, snapshot, self._patrol_current_usage(line).plan_id.payload)
        if (case.company_id != self.env.company or line.company_id != self.env.company
                or case.shop_id != shop or case.variant_identity != line.variant_identity
                or case.variant_members != line.members or not snapshot or not line.snapshot_id
                or snapshot.payload.get('item_id') != line.item_id
                or line.snapshot_id.payload.get('item_id') != line.item_id
                or case.collection or case.collection_archived
                or (changed and not synced and not preview)
                or (not changed and case.revision != line.decision['expected_revision'])):
            raise ValidationError('商品或快照已变化，请重新核对')

        @cache
        def get(path):
            return self._image_publish_read(shop, path)

        scope = self._image_publish_scope(case, snapshot if synced else line.snapshot_id, shop, line.members[0] if line.members else None, get=get, capture=capture)
        info = dict(_identity(shop), company_id=shop.company_id.id, shop_id=shop.id, account_type=shop.account_type)
        groups = verified_targets(info, get('/marketplace/items/' + line.item_id),
                                  get('/marketplace/items/' + scope['parent_id']), scope)
        matches = [g['target'] for g in groups if not g['reason'] and g['target']['variant_key'] == line.variant_key]
        if (len(matches) != 1 or sorted(scope.get('selected_group_variant_ids', [])) != line.members
                or sorted(scope.get('allowed_variant_ids', [])) != line.members
                or any(matches[0].get(k) != v for k, v in line.decision['target'].items() if k != 'thumbnail')):
            raise ValidationError('平台在售状态、影响范围或原图已变化，请重新核对')
        return scope

    def _patrol_manifest(self, line, usage, scope, rev, *, editing=False, check_data=True):
        result = self._patrol_collect(line, check_data=check_data)
        if result['state'] != 'review':
            raise ValidationError('暂无可审批的生成结果，请刷新后重试')
        available = result['slots']
        tasks = self.env[PREFIX + 'task'].browse([s['task_id'] for s in available if s['kind'] == 'generated'])
        charts = [t.id for t in tasks if t.result['image'].get('role') == 'size_chart']
        slots = (line.manifest or {}).get('slots', available)
        manifest = dict(line_id=line.id, revision=rev, attempt=line.attempt, case_id=line.case_id.id,
                        snapshot_id=line.snapshot_id.id, case_revision=line.case_id.revision, shop_id=line.shop_id.id,
                        plan_id=usage.plan_id.id, plan_digest=usage.plan_id.digest, scope=scope,
                        default_slots=available, chart_task_ids=charts, failed=result['failed'], skipped=result['skipped'],
                        result_hashes=[bounded(t.result) for t in tasks])
        # Include warnings in the approval digest. A subsequent change requires
        # a new preview, while existing unchanged approvals keep their digest.
        if usage.plan_id.payload.get('styling_mode', 'strict') != 'strict':
            summary = self._styling_summary(usage.plan_id)
            # Sign the original approval fields only. UI progress can change independently.
            fields_to_sign = ('mode', 'requested', 'state', 'switch_reason', 'look', 'votes', 'reasons',
                              'checks', 'anchor_id', 'diagnostic', 'accepted', 'review_ids', 'digest')
            manifest['styling_digest'] = bounded({key: summary[key] for key in fields_to_sign})
        if usage.restyle_of_usage_id:
            observed = line.decision.get('selection', {}).get('fingerprint', bounded({}))
            if observed != bounded(self._library_preferences(line.decision['target'])):
                manifest['library_preference_changed'] = True
        if 'binding_change' in result:
            manifest['binding_change'] = result['binding_change']
        if result.get('snapshot_changed'):
            manifest['snapshot_changed'] = True
        elif (current := self._wb_snapshot(line.case_id)) != line.snapshot_id:
            manifest['publication_snapshot_id'] = current.id
        return self._patrol_order_manifest(line, manifest, slots, editing=editing)

    def _patrol_order_manifest(self, line, manifest, slots, *, editing):
        if editing:
            slots = _selection(slots, manifest['default_slots'], manifest['chart_task_ids'])
        scope = manifest['scope']
        capacity, code = self._image_publish_capacity(line.case_id, dict(scope), len(slots))
        if not line.members and len(scope['picture_ids']) + len(slots) > min(50, scope['picture_limit']):
            code = 'temporary_picture_limit'
        if editing and (code or len(slots) > 50):
            raise ValidationError('图片数量超过平台限制，请调整清单')
        manifest.update(slots=slots, capacity=capacity, limit_code=code)
        manifest.pop('digest', None)
        manifest['digest'] = bounded(manifest)
        return manifest

    def _patrol_manual_reviews(self, slots):
        # Display metadata only. Do not change the signed approval manifest or
        # associate the original size chart with the task's generated image.
        artifacts = {s['task_id']: s['artifact_id'] for s in slots if s['kind'] == 'generated'}
        reviews = {}
        for task in self.env[PREFIX + 'task'].browse(list(artifacts)):
            qc = (task.result or {}).get('visual_qc') or {}
            if qc.get('status') == 'manual_accepted':
                reviews[artifacts[task.id]] = dict(composition_changed=_composition_changed(qc.get('report') or {}))
        return reviews

    @api.model
    def workbench_patrol_review(self, line_id: int) -> dict:
        line = self._patrol_review_line(line_id)
        if line.state != 'review' and not (line.confirmation_id and line.manifest):
            raise ValidationError('当前巡检明细没有可审批的图片')
        usage = self._patrol_current_usage(line)
        self._patrol_check_attempt(line, usage)
        manifest = line.manifest
        if line.state == 'review':
            manifest = self._patrol_manifest(line, usage, self._patrol_scope(line, preview=True), line.revision)
        plan = usage.plan_id.payload
        reference = usage.reference
        changed = bool(reference['garment_id'] and self.env[PREFIX + 'garment'].browse(
            reference['garment_id']).current_version_id.id != reference['version_id'])
        return dict(manifest, state=line.state, revision=line.revision, shop_name=line.shop_id.name,
                    **self._patrol_versions(line, usage, manifest),
                    manual_reviews=self._patrol_manual_reviews(manifest['default_slots']),
                    run_id=line.run_id.id, target=line.decision['target'], reference=reference,
                    reference_artifact_ids=plan['source_artifact_ids'], version_changed=changed,
                    allocation=line.decision['allocation'], target_artifact_ids=plan['target_artifact_ids'],
                    confirmation_id=line.confirmation_id.id, proposal_id=line.proposal_id.id,
                    can_approve=(line.state == 'review' and not manifest.get('snapshot_changed')
                                 and self.env.user.has_group('meli_bff.group_writer')),
                    publish_enabled=self._store_feature('patrol_publish_enabled'))

    @api.model
    def workbench_patrol_prepare_review(self, line_id, plan_id, snapshot_id, order, exclude):
        """Save a partial draft only after explicit exclusion of stalled reviews."""
        if (not _id(plan_id) or not _id(snapshot_id) or not _ids(exclude) or not exclude
                or not isinstance(order, list) or not order or not all(isinstance(k, str) for k in order)):
            raise ValidationError('请核对待排除的任务和图片顺序')
        line = self._patrol_review_line(line_id, writer=True)
        scope = self._patrol_scope(line)
        self._binding_guard_stores([line.shop_id.id])
        self._variant_creation_lock(line.shop_id, line.item_id)
        line._lock()
        usage = self._patrol_current_usage(line)
        self._patrol_check_attempt(line, usage)
        usage._lock()
        case = self._wb_case(line.case_id.id, True)
        case._lock()
        if (line.state != 'generating' or line.lease_id or line.confirmation_id or line.publication_id
                or usage.plan_id.id != plan_id or usage.state != 'used' or self._wb_snapshot(case).id != snapshot_id):
            raise ValidationError('巡检计划已变化或正在更新，请刷新重试')
        tasks = self._patrol_plan_tasks(usage.plan_id)
        outstanding = []
        for task in tasks:
            task._lock()
            if task.state in ('succeeded', 'skipped', 'failed', 'cancelled'):
                continue
            if (task.state != 'running' or (task.status_detail or {}).get('code') != 'host_review_required'
                    or not task.lease_expires_at or task.lease_expires_at > fields.Datetime.now()):
                raise ValidationError('仍有任务正在处理，请稍后再试')
            outstanding.append(task.id)
        if sorted(exclude) != sorted(outstanding):
            raise ValidationError('待复核图片已变化，请重新预览')
        handoff = dict(plan_id=plan_id, task_ids=outstanding, actor_id=self.env.uid,
                       at=fields.Datetime.to_string(fields.Datetime.now()))
        with self.env.cr.savepoint():
            if usage.restyle_of_usage_id:
                self._patrol_finish_restyle(line, 'review')
            line._set(dict(state='review', revision=line.revision + 1, next_retry_at=False,
                           decision=dict(line.decision, partial_review=handoff)))
            manifest = self._patrol_manifest(line, usage, scope, line.revision)
            by_id = {slot['artifact_id']: slot for slot in manifest['default_slots']}
            if not all(k in by_id for k in order):
                raise ValidationError('图片选择已变化，请重新预览')
            manifest = self._patrol_order_manifest(line, manifest, [by_id[k] for k in order], editing=True)
            generation = dict(state='review', pending=[], skipped=manifest['skipped'],
                              failed=manifest['failed'], slots=manifest['default_slots'])
            line._set(dict(manifest=manifest, manifest_revision=line.revision,
                           decision=dict(line.decision, generation=generation)))
        return dict(line_id=line.id, state=line.state)

    def _patrol_review_action(self, action, line_id, rev, key, **inputs):
        if not _id(rev):
            raise ValidationError('审批版本无效')
        line = self._patrol_review_line(line_id, writer=action in ('draft', 'approve', 'restyle', 'select_version'))
        ui, key, request, prior = self._patrol_request(action, key, line_id, rev, inputs)
        if prior:
            return prior
        if line.state != 'review' or line.revision != rev:
            raise ValidationError('审批单已变化，请刷新')
        line = line.with_env(ui.env).sudo()
        scope = ui._patrol_scope(line) if action in ('draft', 'approve', 'restyle', 'select_version') else None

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
        if action in ('restyle', 'select_version'):
            ui._patrol_change_version(action, line, usage, scope, inputs, event, key, vals)
        elif action in ('draft', 'approve'):
            draft = action == 'draft'
            # Compare all displayed evidence, including omitted slots, before
            # applying edits to the same collection of validated results.
            manifest = ui._patrol_manifest(line, usage, scope, rev, editing=not draft)
            if manifest['digest'] != inputs['digest']:
                raise ValidationError('审批清单或影响范围已变化，请重新预览')
            if draft:
                manifest['revision'] = rev + 1
                manifest = ui._patrol_order_manifest(line, manifest, inputs['slots'], editing=True)
            vals.update(manifest=manifest, manifest_revision=manifest['revision'])
            if not draft:
                if (manifest['failed'] or manifest['skipped']) and not inputs['accept_partial']:
                    raise ValidationError('请确认排除失败和跳过的构图')
                case._check_styling_approval(usage.plan_id, manifest['slots'])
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
                # Keep the active variant exclusion until the worker verifies
                # fresh evidence. The receipt never waits on marketplace IO.
                decision = dict(line.decision, eligible=False, redo=dict(stage='queued'))
                vals.update(state='preparing', decision=decision, manifest=None, manifest_revision=0,
                            redo_checkpoint=dict(stage='queued', usage_id=usage.id))
        line._set(vals)
        if action in ('restyle', 'redo', 'skip'):
            ui._styling_feedback(usage.plan_id, action, key)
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

    def _patrol_reference_step(self, line):
        if not line.redo_checkpoint:
            return super()._patrol_reference_step(line)
        # Each advance runs under the existing preparing lease. The dispatcher
        # fences the checkpoint by stage, token, deadline and line revision.
        run = line.run_id
        usage = self._patrol_current_usage(line)
        self._patrol_check_attempt(line, usage)
        if (line.state != 'preparing' or self.env.uid != run.actor_id.id or line.confirmation_id
                or usage.state != 'used' or line.redo_checkpoint['usage_id'] != usage.id
                or (usage.decision or {}).get('action') != line.redo_checkpoint.get('kind', 'redo')):
            raise AccessError('巡检重做状态或执行人不匹配')
        now = fields.Datetime.now()
        if not self._store_feature('patrol_enabled'):
            line._set(dict(next_retry_at=now + timedelta(minutes=5)))
            return dict(blocked=True, code='patrol_disabled')
        cp = deepcopy(line.redo_checkpoint)
        if cp['stage'] == 'queued':
            end = _utc(now)
            cp.update(items=[line.item_id], end=end.isoformat())
            restart_orders(cp, end)
        try:
            shop = self._patrol_shop(line.shop_id.id, _identity(run))
            read = self._screen_reader(shop)
            cached = cache(read)
            self._screen_verify_identity(shop, cached)
            if cp['stage'] == 'orders':
                # _order_page can mutate its input before a transient failure.
                # Persist only completed pages or bounded order-detail batches.
                progress = deepcopy(cp)
                _order_page(run, progress, read)
                if progress['stage'] == 'verify_catalog':
                    progress['stage'] = 'target'
                decision = dict(line.decision, redo=dict(stage=progress['stage'], checked_at=cp['end']))
                line._set(dict(redo_checkpoint=progress, decision=decision, reasons=[],
                               retry_count=0, next_retry_at=False))
                return dict(state=line.state)
            if cp['stage'] != 'target' or cp['windows']:
                raise ValueError
            groups = _groups(run, line.item_id, cached)
            return self._patrol_finish_redo(line, cp, groups)
        except (ValidationError, ValueError, TypeError, KeyError, AttributeError) as exc:
            code = 'redo_unverified'
            if isinstance(exc, ScreeningCheckError):
                code = exc.code
                status = exc.details.get('http_status', 0)
                if line.retry_count < 2 and (code == 'platform_request_failed' or status in (408, 429) or status >= 500):
                    delay = max(5 * 2**line.retry_count, exc.details.get('retry_after', 0))
                    line._set(dict(redo_checkpoint=cp, reasons=[code], retry_count=line.retry_count + 1,
                                   next_retry_at=fields.Datetime.now() + timedelta(seconds=delay)))
                    return dict(state=line.state, code=code)
            if cp.get('kind') == 'restyle':
                self._patrol_finish_restyle(line, 'check')
                if isinstance(exc, ValidationError):
                    code = 'generation_changed'
            decision = dict(line.decision, eligible=False, reasons=[code], redo=dict(stage='incomplete', code=code))
            if code == 'generation_changed':
                decision.update(generation_error=str(exc))
            line._set(dict(state='check', reasons=[code], decision=decision, redo_checkpoint=None, next_retry_at=False))
            return dict(state=line.state, code=code)

    def _patrol_finish_redo(self, line, cp, groups):
        target = line.decision['target']
        matches = [g for g in groups if not g['reason'] and g['target']['variant_key'] == line.variant_key]
        case = self._wb_case(line.case_id.id, True)
        if (len(matches) != 1 or any(matches[0]['target'].get(k) != v for k, v in target.items() if k != 'thumbnail')
                or case.revision != line.decision['expected_revision'] or case.shop_id != line.shop_id
                or case.variant_identity != line.variant_identity or self._wb_snapshot(case) != line.snapshot_id
                or case.collection or case.collection_archived):
            raise ValidationError('目标或商品已变化')
        qty = matches[0]['sku_qty']
        orders = cp['orders'].get(line.item_id, 0)
        result, _, state = self._patrol_screen(target, qty, orders, timestamp(cp['end']), line.run_id.criteria)
        redo = dict(result, stage='complete', orders=orders, sku_qty=qty, checked_at=cp['end'])
        decision = dict(line.decision, eligible=result['eligible'], reasons=result['reasons'], redo=redo)
        if cp.get('kind') == 'restyle':
            if result['eligible']:
                try:
                    with self.env.cr.savepoint():
                        return self._patrol_reserve_restyle(line, cp, decision)
                except (AccessError, ValidationError, OSError) as exc:
                    raise ValidationError('原素材或授权已变化，请重新选图') from exc
            self._patrol_finish_restyle(line, 'missed')
        if result['eligible']:
            state = 'preparing'
            for name in ('reference', 'allocation', 'selection', 'category', 'generation', 'candidate_count', 'expected_revision'):
                decision.pop(name, None)
        line._set(dict(state=state, reasons=result['reasons'], decision=decision, redo_checkpoint=None,
                       retry_count=0, next_retry_at=False))
        return dict(state=line.state)

    @api.model
    def workbench_patrol_save_draft(self, line_id: int, slots: list[dict], digest: str, rev: int, key: str) -> dict:
        if not isinstance(slots, list) or not isinstance(digest, str):
            raise ValidationError('清单格式无效')
        return self._patrol_review_action('draft', line_id, rev, key, slots=slots, digest=digest)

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
