"""Read back a committed publication checkpoint. Never send a replacement request."""
from datetime import timedelta

from odoo import api, fields, models
from odoo.addons.meli_platform_adapter.transport import BffError
from odoo.exceptions import AccessError, ValidationError

from .garment_generation import _id
from .image_publish import _PATROL_RECOVERY
from ..domain import canonical_hash
from .optimization import ExactJson, PREFIX
from ..domain.image_batch_plan import plan_global_batches
from .patrol_publish import _checkpoint, _gallery
from .patrol_run import LINE


class PatrolRecoveryLine(models.Model):
    _inherit = LINE

    recovery_hold = fields.Boolean()
    recovery_log = ExactJson()


class PatrolConfirmation(models.Model):
    _inherit = PREFIX + 'confirmation'

    patrol_retired = fields.Boolean()

    def _append(self, vals):
        # A browser-supplied default must never retire a manual confirmation.
        return super()._append(dict(vals, patrol_retired=False))

    def is_valid(self):
        return super().is_valid() and not self.patrol_retired


def _never_dispatched(row):
    progress = row.progress
    if progress.get('uploaded') != [] or any(progress.get(k) for k in (
            'linked', 'batch', 'diagnostics', 'dispatched', 'dispatched_at', 'last_completed_at', 'reconciled_at')):
        return False
    return ((row.state == 'queued' and progress.get('phase') == 'ready') or
            (row.state == 'uploading' and progress.get('phase') == 'in_flight' and progress.get('nonce')
             and progress.get('operation') == 'upload' and progress.get('index') == 0))


def _verifiable(line):
    row = line.publication_id
    progress = row.progress or {}
    return bool(row.state in ('published', 'failed', 'reconciliation_required') or progress.get('dispatched')
                or (line.state == 'unknown' and (progress.get('linked') or (progress.get('batch') or {}).get('index'))))


def _wait(progress):
    if not progress.get('dispatched'):
        return 0
    sent = fields.Datetime.to_datetime(progress.get('dispatched_at'))
    if not sent:
        raise ValidationError('缺少请求发送时间，无法排除在途请求')
    return max(0, int((sent + timedelta(seconds=180) - fields.Datetime.now()).total_seconds()))


_MESSAGES = {
    'verified': '已核验平台图序，发布成功。',
    'closed_unapplied': '已关闭旧凭证，须重新审批才能发布。',
    'dispatch_in_progress': '平台请求可能仍在执行，发送满 180 秒后再核对。',
    'upload_outcome_unknown': '上传未返回图片 ID。请原发布人核查平台记录，只有未绑定的上传可以放弃。',
    'authorization_or_identity': '原发布人的授权或店铺身份已变化，暂停写入。',
    'step_complete': '本步已核验，后台将按原审批继续。',
    'partial_hold': '部分图片已生效，母商品仍锁定。请人工处理后复核。',
    'restored': '已核实完整原图序，可以关闭旧凭证并重新审批。',
    'no_dispatch': '没有在途请求，需关闭旧凭证后重新审批。',
    'platform_unavailable': '暂时无法读取平台，请稍后重试。',
    'publication_check_required': '未能确认整组图片和关联范围，保留母商品锁。',
}


class PatrolRecovery(models.Model):
    _inherit = PREFIX + 'case'

    def _patrol_recovery_allowed(self, line):
        if not self.env.user.has_group('meli_bff.group_writer'):
            return False
        if line.approved_by.id == self.env.uid:
            return True
        if not self.env.user.has_group('base.group_system'):
            return False
        # A system administrator can take over verification only when the
        # approving operator cannot access this shop as a writer.
        try:
            actor = self._patrol_actor(line.run_id, line.approved_by)
            actor._patrol_review_line(line.id, writer=True)
        except (AccessError, ValidationError):
            return True
        return False

    def _patrol_recovery_check(self, line):
        if not self._patrol_recovery_allowed(line):
            raise AccessError('仅原发布人或失权后有该店写权限的系统管理员可核对')
        row = line.publication_id
        confirmation = line.confirmation_id
        if (not confirmation or confirmation.patrol_retired or confirmation.user_id != line.approved_by
                or confirmation.proposal_id != line.proposal_id or line.proposal_id.case_id != line.case_id
                or confirmation.digest != line.proposal_id.digest):
            raise ValidationError('巡检确认凭证不匹配')
        if row:
            preview = row.preview
            if (row.proposal_id != line.proposal_id or row.case_id != line.case_id or row.company_id != line.company_id
                    or row.actor_id != line.approved_by or preview['shop_id'] != line.shop_id.id
                    or preview['seller_id'] != line.run_id.seller_id or preview['target']['item_id'] != line.item_id
                    or preview['target']['parent_id'] != line.parent_id or preview['snapshot_id'] != line.snapshot_id.id
                    or preview['proposal_digest'] != confirmation.digest
                    or preview['desired_value'] != line.proposal_id.payload['desired_value']):
                raise ValidationError('发布记录与审批不匹配')

    def _patrol_recheck_partial(self, line, row):
        # An administrator may have verified a step without permission to
        # continue the plan. Never reserve a nonce or simulate a receipt here.
        shop = self._wb_store(line.shop_id.id, screening=True)
        current = self._patrol_current_gallery(line, row, shop)
        target = row.preview['target']
        initial = _gallery(target)
        if current == initial:
            return _checkpoint(line, 'unknown', 'restored', delay=300)
        progress = dict(row.progress)
        uploaded = progress['uploaded']
        if len(uploaded) != len(row.preview['desired_value']):
            raise ValidationError('无法确认完整上传清单')
        if line.members:
            batch = dict(progress['batch'])
            plan = plan_global_batches(target['picture_ids'], target['variants'], target['selected_group_variant_ids'],
                                       uploaded, min(50, target['picture_limit']), target['variant_picture_limit'],
                                       enforce_root_limit=target.get('picture_limit_policy') != 'variant_only_v1')
            if batch['initial'] != initial or batch['plan'] != plan or not 0 < batch['index'] < len(plan):
                raise ValidationError('无法确认发布计划')
            previous, final = [{k: step[k] for k in ('root', 'variants')}
                               for step in (plan[batch['index'] - 1], plan[-1])]
            batch.update(phase='published', index=len(plan))
            batch.pop('nonce', None)
            batch.pop('dispatched', None)
            progress.update(batch=batch)
        else:
            previous = dict(initial, root=initial['root'] + progress['linked'])
            final = dict(initial, root=uploaded)
        if current != final:
            code = 'partial_hold' if current == previous else 'publication_check_required'
            return _checkpoint(line, 'unknown', code, delay=300)
        for name in ('nonce', 'operation', 'index', 'dispatched'):
            progress.pop(name, None)
        progress.update(phase='published', code='verified', verified_after_hold=True,
                        reconciled_at=fields.Datetime.to_string(fields.Datetime.now()))
        row._set(dict(state='published', progress=progress))
        return self._patrol_publish_result(line, dict(state='published', progress=progress))

    def _patrol_reconcile(self, line) -> dict:
        line.ensure_one()
        try:
            with self.env.cr.savepoint():
                self._patrol_review_line(line.id, writer=True)
                self._patrol_recovery_check(line)
                row = line.publication_id
                progress = row.progress or {}
                if row.state in ('published', 'failed'):
                    return self._patrol_publish_result(line, dict(state=row.state))
                if not progress.get('dispatched') and row.state != 'reconciliation_required':
                    if _verifiable(line):
                        return self._patrol_recheck_partial(line, row)
                    return _checkpoint(line, 'unknown', 'no_dispatch', delay=300)
                if wait := _wait(progress):
                    return _checkpoint(line, 'unknown', 'dispatch_in_progress', delay=wait)
                ui = self.with_context(_patrol_recovery=_PATROL_RECOVERY)
                result = ui.workbench_image_publish_reconcile(line.case_id.id, row.id)
                if result['state'] == 'reconciliation_required':
                    return _checkpoint(line, 'unknown', result['code'], delay=300)
                if result['state'] != 'published' and (line.recovery_hold or self.env.uid != line.approved_by.id):
                    return _checkpoint(line, 'unknown', 'partial_hold', delay=300)
                return self._patrol_publish_result(line, result)
        except AccessError:
            line._set(dict(recovery_hold=True))
            return _checkpoint(line, 'unknown', 'authorization_or_identity', delay=300)
        except (OSError, BffError):
            return _checkpoint(line, 'unknown', 'platform_unavailable', delay=60)
        except (ValueError, ValidationError):
            return _checkpoint(line, 'unknown', 'publication_check_required', delay=300)

    def _patrol_close_unapplied(self, line):
        row = line.publication_id
        if row:
            progress = row.progress
            if row.state in ('published', 'failed') or _wait(progress):
                raise ValidationError('发布已结束或可能仍有在途请求，不能关闭')
            upload = progress.get('operation') == 'upload' and progress.get('dispatched')
            if upload and row.actor_id.id != self.env.uid:
                raise AccessError('只有原发布人可以放弃未知上传')
            if _never_dispatched(row):
                self.env.context['_patrol_evidence'].update(proof='never_dispatched')
            else:
                # A previous step may have applied even when this nonce never left
                # reserve. Require the full original scope, not just the target SKU.
                shop = self._wb_store(line.shop_id.id, screening=True)
                try:
                    self._patrol_dispatch_scope(line, row, shop, initial=True)
                except (ValueError, ValidationError, BffError, OSError) as exc:
                    raise ValidationError('无法证明平台图片与发布前完全一致，不能关闭') from exc
            if upload:
                ui = self.with_context(_patrol_recovery=_PATROL_RECOVERY)
                if progress['phase'] == 'in_flight':
                    ui.workbench_image_publish_reconcile(line.case_id.id, row.id)
                ui.workbench_image_publish_abandon(line.case_id.id, row.id)
            else:
                row._set(dict(state='failed', progress=dict(progress, phase='failed', code='closed_unapplied')))
        elif self.env[PREFIX + 'image.publication'].sudo().search_count([('proposal_id', '=', line.proposal_id.id)]):
            raise ValidationError('存在未关联的发布记录，请先核对')
        line.confirmation_id._set(dict(patrol_retired=True))
        line._set(dict(approved_by=False, approved_at=False, confirmation_id=False, proposal_id=False,
                       publication_id=False, recovery_hold=False))
        return _checkpoint(line, 'review', 'closed_unapplied')

    @api.model
    def workbench_patrol_resolve(self, line_id: int, action: str, reason: str, rev: int, key: str) -> dict:
        if (action not in ('verify', 'close_unapplied') or not _id(rev) or not isinstance(reason, str)
                or not reason.strip() or len(reason) > 500):
            raise ValidationError('请提供有效的核对操作、版本和原因')
        line = self._patrol_review_line(line_id, writer=True)
        ui, key, request, prior = self._patrol_request('resolve', key, line_id, action, reason, rev)
        if prior:
            return prior
        line._lock()
        if (line.lease_id or line.revision != rev or line.state not in ('approved', 'publishing', 'unknown', 'needs_review')):
            raise ValidationError('审批状态已变化或后台正在处理，请刷新')
        ui._patrol_recovery_check(line)
        row = line.publication_id
        if row:
            line.case_id._lock()
            row._lock()
        event = dict(action=action, reason=reason.strip(), operator_id=self.env.uid, actor_id=line.approved_by.id,
                     confirmation_id=line.confirmation_id.id, proposal_id=line.proposal_id.id, publication_id=row.id,
                     operation=(row.progress or {}).get('operation'), before=row.state, revision=rev)
        ui = ui.with_context(_patrol_recovery=_PATROL_RECOVERY, _patrol_evidence=event)
        if action == 'close_unapplied':
            event.update(approval=ui._patrol_current_usage(line).decision)
            result = ui._patrol_close_unapplied(line)
        else:
            if not _verifiable(line):
                raise ValidationError('没有待核对的已发送请求')
            if self.env.uid != line.approved_by.id:
                line._set(dict(recovery_hold=True))
            result = ui._patrol_reconcile(line)
        event.update(at=fields.Datetime.to_string(fields.Datetime.now()), after=row.state,
                     code=result['code'], progress_digest=canonical_hash(row.progress) if row else None)
        line._set(dict(recovery_log=[*(line.recovery_log or []), event], revision=rev + 1))
        response = dict(result, revision=line.revision, message=_MESSAGES.get(result['code'], '请核对发布记录。'))
        return ui._patrol_receipt(line, key, request, response)

    @api.model
    def workbench_patrol_review(self, line_id: int) -> dict:
        detail = super().workbench_patrol_review(line_id)
        if detail['state'] not in ('approved', 'publishing', 'unknown', 'needs_review'):
            return detail
        line = self._patrol_review_line(line_id)
        row = line.publication_id
        progress = row.progress or {}
        allowed = self._patrol_recovery_allowed(line) and not line.lease_id
        upload = progress.get('operation') == 'upload' and bool(progress.get('dispatched'))
        code = next(iter(line.reasons or []), '')
        verifiable = _verifiable(line)
        if (line.state in ('approved', 'publishing') and not verifiable
                and (not allowed or line.approved_by.id == self.env.uid)):
            return detail
        try:
            if _wait(progress):
                code, allowed = 'dispatch_in_progress', False
            elif upload:
                code = 'upload_outcome_unknown'
        except (ValueError, ValidationError):
            code, allowed = 'publication_check_required', False
        detail['recovery'] = dict(actor=line.approved_by.name, publication_id=row.id, upload=upload,
                                  message=_MESSAGES.get(code, '请核对平台记录和原审批。'),
                                  can_verify=allowed and verifiable,
                                  can_close=allowed and row.state not in ('published', 'failed')
                                  and (not upload or line.approved_by.id == self.env.uid))
        return detail
