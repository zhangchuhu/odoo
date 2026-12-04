"""Durable, single-dispatch publication of a confirmed title candidate."""
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from ..domain import canonical_hash
from .optimization import ExactJson, PREFIX


MODEL = PREFIX + 'title.publication'
BACKOFF = (1, 3, 10, 30)


class TitlePublication(models.Model):
    _name = MODEL
    _inherit = PREFIX + 'protected'
    _description = 'Title publication audit'
    _internal_only = True
    _parent_field = ('case_id', 'case')

    case_id = fields.Many2one(PREFIX + 'case', required=True, index=True, ondelete='restrict')
    actor_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    proposal_id = fields.Many2one(PREFIX + 'proposal', required=True, ondelete='restrict')
    preview = ExactJson(required=True)
    preview_digest = fields.Char(required=True)
    target_key = fields.Char(required=True)
    state = fields.Selection([(s, s) for s in (
        'queued', 'sending', 'pending', 'published', 'already_current', 'failed', 'conflict')],
        required=True, default='queued', index=True)
    reason = fields.Char()
    readback_title = fields.Char()
    readback_at = fields.Datetime()
    next_check = fields.Datetime(index=True)
    checks = fields.Integer()
    audit = ExactJson()
    _one_active = models.UniqueIndex("(target_key) WHERE state IN ('queued','sending','pending')",
                                     '此商品已有发布任务，请先完成核对')
    _one_preview = models.Constraint('UNIQUE(proposal_id, preview_digest)', '此标题预览已经提交')

    def _view(self):
        return dict(id=self.id, proposal_id=self.proposal_id.id, state=self.state,
                    reason=self.reason, current_title=self.preview['current_title'],
                    desired_title=self.preview['desired_title'], readback_title=self.readback_title,
                    operator_name=self.actor_id.display_name, create_date=fields.Datetime.to_string(self.create_date),
                    readback_at=self.readback_at, updated_at=self.write_date)

    def _transition(self, state, reason='', **values):
        event = dict(state=state, reason=reason, at=fields.Datetime.to_string(fields.Datetime.now()),
                     uid=self.env.uid)
        self.sudo()._set(dict(values, state=state, reason=reason, audit=(self.audit or []) + [event]))

    def _actor_case(self):
        case = self.case_id.with_user(self.actor_id).with_context(allowed_company_ids=[self.company_id.id])
        return case._wb_case(case.id, True)

    def _reconcile(self, case):
        count = self.checks + 1
        values = dict(checks=count, next_check=False)
        try:
            title = case._title_publish_readback(self.preview)
        except Exception:
            title = None
        if isinstance(title, str) and title:
            values.update(readback_title=title, readback_at=fields.Datetime.now())
        if title == self.preview['desired_title']:
            return self._transition('published', '平台回读已确认', **values)
        if title and title != self.preview['current_title']:
            return self._transition('conflict', '平台回读标题与原值和目标均不同', **values)
        if count < len(BACKOFF):
            values['next_check'] = fields.Datetime.now() + timedelta(minutes=BACKOFF[count])
        self._transition('pending', '等候平台回读' if values['next_check'] else '请手动核对平台标题', **values)

    def _process_queued(self):
        try:
            case = self._actor_case()
            case._lock()
            fresh = case.workbench_title_publish_preview(case.id, self.proposal_id.id, self.proposal_id.digest)
            if fresh['status'] == 'already_current' and fresh['shop_id'] == self.preview['shop_id'] and fresh['item_id'] == self.preview['item_id']:
                self._transition('already_current', '平台标题已一致', readback_title=fresh['current_title'],
                                 readback_at=fields.Datetime.now(), next_check=False)
                return
            if fresh['preview_digest'] != self.preview_digest or fresh['status'] != 'ready':
                self._transition('conflict', fresh.get('reason') or '预览已变化', next_check=False)
                return
        except (AccessError, ValidationError, ValueError):
            self._transition('failed', '授权或方案检查失败，请重新预览', next_check=False)
            return
        self._transition('sending', '已记录发送意图', next_check=fields.Datetime.now() + timedelta(minutes=2))
        self.env.cr.commit()
        # Reacquire locks and repeat stale checks after the durable intent boundary.
        self._lock()
        if self.state != 'sending':
            return
        case._lock()
        try:
            fresh = case.workbench_title_publish_preview(case.id, self.proposal_id.id, self.proposal_id.digest)
            if fresh['preview_digest'] != self.preview_digest:
                self._transition('conflict', '发送前平台或方案已变化', next_check=False)
                return
            outcome = case._title_publish_write(self.preview)
        except Exception:
            outcome = dict(status='ambiguous', reason='发送结果未知')
        if outcome['status'] == 'rejected':
            self._transition('failed', outcome['reason'], next_check=False)
        else:
            self._transition('pending', outcome.get('reason') or '等候平台回读',
                             next_check=fields.Datetime.now() + timedelta(minutes=BACKOFF[0]))

    @api.model
    def _cron_process(self):
        for _ in range(20):
            self.flush_model(['state', 'next_check'])
            self.env.cr.execute("""
                SELECT id FROM meli_optimization_title_publication
                WHERE state = 'queued' OR (state IN ('sending','pending') AND next_check <= %s)
                ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1
            """, [fields.Datetime.now()])
            result = self.env.cr.fetchone()
            if not result:
                break
            row = self.browse(result[0])
            row.invalidate_recordset()
            if row.state == 'queued':
                row._process_queued()
            else:
                try:
                    case = row._actor_case()
                except AccessError:
                    row._transition('pending', '需要有权限的操作员手动核对', next_check=False)
                else:
                    row._reconcile(case)
            self.env.cr.commit()


class TitlePublishWorkbench(models.Model):
    _inherit = PREFIX + 'case'

    def _title_proposal(self, proposal_id, digest):
        proposal = self.env[PREFIX + 'proposal'].browse(proposal_id).exists() if type(proposal_id) is int else None
        if not proposal or proposal.case_id != self or proposal.digest != digest:
            raise ValidationError('标题方案无效')
        proposal._authorize()
        payload = proposal.payload
        snapshot = self._wb_snapshot(self)
        task = self.env[PREFIX + 'task'].browse(payload.get('task_id') or 0).exists()
        if (payload.get('action') != 'title' or proposal.input_revision != self.revision or
                payload.get('snapshot_id') != snapshot.id or not task or task.case_id != self or
                task.snapshot_id != snapshot or task.task_type != 'title.generate' or
                task.state != 'succeeded' or canonical_hash(task.result) != payload.get('result_hash')):
            raise ValidationError('标题方案或候选结果已变化')
        indices = payload.get('indices')
        choices = task.result.get('candidates') or []
        if (not isinstance(indices, list) or len(indices) != 1 or type(indices[0]) is not int
                or not 0 <= indices[0] < len(choices) or choices[indices[0]].get('text') != payload.get('desired_value')
                or payload.get('before_value') != snapshot.payload.get('title')
                or payload.get('scope') != snapshot.payload.get('item_id')):
            raise ValidationError('标题候选与方案不一致')
        confirmation = self.env[PREFIX + 'confirmation'].search([
            ('proposal_id', '=', proposal.id), ('digest', '=', digest), ('user_id', '=', self.env.uid)], limit=1)
        if not confirmation or not confirmation.is_valid():
            raise ValidationError('请先确认标题方案')
        return proposal

    @api.model
    def workbench_title_publish_preview(self, case_id, proposal_id, digest):
        case = self._wb_case(case_id, True)
        proposal = case._title_proposal(proposal_id, digest)
        data = dict(case._title_publish_preview_data(proposal))
        # A fresh operator preview after a definite rejection authorizes a new attempt.
        # Replaying the original RPC still resolves to its original publication.
        previous = self.env[MODEL].sudo().search([
            ('proposal_id', '=', proposal.id), ('state', '=', 'failed')], order='id desc', limit=1)
        data['preview_digest'] = canonical_hash([case.id, proposal.id, digest, previous.id or None, data])
        return data

    @api.model
    def workbench_title_publish_start(self, case_id, proposal_id, digest, preview_digest):
        case = self._wb_case(case_id, True)
        case._lock()
        proposal = case._title_proposal(proposal_id, digest)
        model = self.env[MODEL].sudo()
        existing = model.search([('proposal_id', '=', proposal.id), ('preview_digest', '=', preview_digest)], limit=1)
        if existing:
            return existing._view()
        preview = case.workbench_title_publish_preview(case.id, proposal_id, digest)
        if preview_digest != preview['preview_digest'] or preview['status'] not in ('ready', 'already_current'):
            raise ValidationError(preview.get('reason') or '预览已改变，请重新预览')
        key = canonical_hash([case.company_id.id, preview['shop_id'], preview['item_id']])
        if model.search_count([('target_key', '=', key), ('state', 'in', ['queued', 'sending', 'pending'])]):
            raise ValidationError('此商品已有发布任务，请先完成核对')
        state = 'already_current' if preview['status'] == 'already_current' else 'queued'
        row = model.with_context({})._append(dict(case_id=case.id, company_id=case.company_id.id,
            actor_id=self.env.uid, proposal_id=proposal.id, preview=preview, preview_digest=preview_digest,
            target_key=key, state=state, reason=preview.get('reason'),
            readback_title=preview['current_title'] if state == 'already_current' else False,
            readback_at=fields.Datetime.now() if state == 'already_current' else False))
        return row._view()

    @api.model
    def workbench_title_publish_reconcile(self, case_id, publication_id):
        case = self._wb_case(case_id, True)
        row = self.env[MODEL].sudo().browse(publication_id).exists() if type(publication_id) is int else None
        if not row or row.case_id.id != case.id:
            raise ValidationError('标题发布任务无效')
        row._lock()
        if row.state == 'sending' and row.next_check and row.next_check > fields.Datetime.now():
            return row._view()
        if row.state in ('sending', 'pending'):
            row.with_user(self.env.user)._reconcile(case)
        return row._view()

    @api.model
    def workbench_detail(self, case_id):
        data = super().workbench_detail(case_id)
        rows = self.env[MODEL].sudo().search([('case_id', '=', data['id'])], order='id desc')
        data['title_publications'] = [row._view() for row in rows]
        snapshot = (data.get('snapshot') or {}).get('payload') or {}
        current_rows = rows.filtered(lambda r: r.readback_at and r.preview.get('item_id') == snapshot.get('item_id')
                                     and (not data.get('shop_id') or r.preview.get('shop_id') == data['shop_id'])
                                     and (not snapshot.get('site_id') or r.preview.get('site_id') == snapshot['site_id']))
        latest = current_rows.sorted(key=lambda r: (r.readback_at, r.id), reverse=True)[:1]
        data['latest_title_readback'] = latest._view() if latest else False
        data['current_title'] = latest.readback_title if latest else None
        return data
