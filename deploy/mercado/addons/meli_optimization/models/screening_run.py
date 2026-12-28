"""Company and operator-scoped plans. Each line owns one immutable preview."""
import re
from datetime import datetime, timezone, timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.meli_platform_adapter.transport import BffError
from .optimization import PREFIX, ExactJson, bounded
from ..domain.screening_run import freeze, freeze_mx, summary

RUN = PREFIX + 'screening.run'
LINE = RUN + '.line'
TOTALS = ('matched', 'created', 'existing', 'unresolved', 'diagnostics', 'evaluated')


class ScreeningRun(models.Model):
    _name = RUN
    _inherit = PREFIX + 'protected'
    _internal_only = True
    _description = 'Multi-store screening'
    requested_by = fields.Many2one('res.users', required=True, index=True, ondelete='restrict')
    request_key = fields.Char(required=True)
    input_digest = fields.Char(required=True)
    criteria = ExactJson(required=True)
    digest = fields.Char()
    state = fields.Char(default='preview', required=True, index=True)
    confirmed_at = fields.Datetime()
    cancel_requested_at = fields.Datetime()
    line_ids = fields.One2many(LINE, 'run_id')
    _request = models.Constraint('UNIQUE(company_id, requested_by, request_key)', '重复的筛选请求')

    def _summarize(self):
        self._set({'state': summary(self.line_ids.mapped('state'), self.cancel_requested_at)})


class ScreeningRunLine(models.Model):
    _name = LINE
    _inherit = PREFIX + 'protected'
    _internal_only = True
    _description = 'Store screening execution'
    run_id = fields.Many2one(RUN, required=True, ondelete='restrict', index=True)
    shop_id = fields.Many2one('meli.independent.store', required=True, ondelete='restrict')
    screening_id = fields.Many2one(PREFIX + 'screening', required=True, ondelete='restrict')
    seller_id = fields.Char(required=True)
    marketplace_seller_id = fields.Char()
    site = fields.Char(required=True)
    logistic_type = fields.Char()
    semantics = fields.Text(required=True)
    state = fields.Char(required=True, default='preview', index=True)
    attempts = fields.Integer()
    next_retry_at = fields.Datetime()
    lease_id = fields.Char()
    lease_until = fields.Datetime()
    started_at = fields.Datetime()
    last_progress_at = fields.Datetime()
    completed_reads = fields.Integer()
    error_code = fields.Char()
    stage = fields.Char()
    _one_shop = models.Constraint('UNIQUE(run_id,shop_id)', '每店只允许一个任务')
    _preview = models.Constraint('UNIQUE(screening_id)', '预览已绑定')


class ScreeningRunWorkbench(models.Model):
    _inherit = PREFIX + 'case'

    def _bulk_enabled(self):
        self._authorize()
        if not self._store_feature('store_scope_v2') or not self._store_feature('bulk_screening'):
            raise AccessError('批量筛选已暂停，历史任务仍可查询')

    def _my_run(self, run_id, lock=False):
        self._authorize()
        if type(run_id) is not int:
            raise AccessError('筛选任务不可用')
        run = self.env[RUN].search([('id', '=', run_id), ('company_id', '=', self.env.company.id),
                                    ('requested_by', '=', self.env.uid)])
        if not run:
            raise AccessError('筛选任务不可用')
        if lock:
            run._lock()
        return run

    def _check_screen_line(self, line):
        shop = self._wb_store(line.shop_id.id, screening=True)
        row = line.screening_id
        if (line.run_id.requested_by.id != self.env.uid or line.company_id != self.env.company
                or row.shop_id != shop or row.company_id != self.env.company or row.criteria != line.run_id.criteria
                or row.seller_id != shop._effective_seller_id()
                or ('orders_max' in row.criteria) != (shop.account_type == 'local') or any(line[k] != shop[k] for k in
                    ('seller_id', 'marketplace_seller_id', 'site', 'logistic_type'))):
            raise AccessError('店铺身份已变化，请重新预览')
        return shop

    @api.model
    def workbench_screen_run_preview(self, shop_ids, request_key, filters):
        self._bulk_enabled()
        if (not isinstance(shop_ids, list) or not shop_ids or any(type(i) is not int or i <= 0 for i in shop_ids)
                or not isinstance(request_key, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', request_key)):
            raise ValidationError('店铺编号或请求标识不正确')
        ids = sorted(set(shop_ids))
        company = self.env.company.id
        fingerprint = bounded([company, self.env.uid, ids, filters])
        self.env.cr.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                            [f'bulk:{company}:{self.env.uid}:{request_key}'])
        # Do not let caller-provided default_* fields pre-fill execution state.
        ui = self.with_context({}, allowed_company_ids=[company])
        runs = ui.env[RUN]
        old = runs.search([('company_id', '=', company), ('requested_by', '=', self.env.uid),
                           ('request_key', '=', request_key)], limit=1)
        if old:
            if old.input_digest != fingerprint:
                raise ValidationError('条件已变化，请使用新请求重新预览')
            return ui.workbench_screen_run_status(old.id)
        shops, errors = [], []
        for sid in ids:
            try:
                shops.append(ui._wb_store(sid, screening=True))
            except (AccessError, BffError, ValidationError) as exc:
                reason = str(exc) if isinstance(exc, ValidationError) else '店铺不可用或缺少权限'
                errors.append(f'#{sid} {reason}')
        if errors:
            raise ValidationError('请先处理或移除不可用店铺\n' + '\n'.join(errors))
        local = shops[0].account_type == 'local'
        if any(shop.account_type != shops[0].account_type for shop in shops):
            raise ValidationError('本土店按订单数筛选，跨境店按件数筛选，请分开提交')
        try:
            criteria = (freeze_mx if local else freeze)(filters, datetime.now(timezone.utc))
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        run = runs._append(dict(company_id=company, requested_by=self.env.uid, request_key=request_key,
                                input_digest=fingerprint, criteria=criteria))
        identities = []
        for shop in shops:
            preview = ui._screening_preview(shop.id, f'multi.{run.id}.{shop.id}', criteria)
            identity = dict(shop_id=shop.id, seller_id=shop.seller_id, marketplace_seller_id=shop.marketplace_seller_id,
                            site=shop.site, logistic_type=shop.logistic_type)
            identities.append([identity, preview['id'], preview['digest']])
            ui.env[LINE]._append(dict(identity, company_id=company, run_id=run.id,
                                      screening_id=preview['id'], semantics=preview['semantics']))
        run._set({'digest': bounded([fingerprint, criteria, identities])})
        return ui.workbench_screen_run_status(run.id)

    @api.model
    def workbench_screen_run_confirm(self, run_id, digest):
        run = self._my_run(run_id, lock=True)
        if not digest or digest != run.digest:
            raise ValidationError('筛选摘要不匹配，请重新预览')
        if run.state == 'preview':
            self._bulk_enabled()
            for line in run.line_ids:
                self._check_screen_line(line)
            run.line_ids._set({'state': 'queued'})
            run._set(dict(state='queued', confirmed_at=fields.Datetime.now()))
        return self.workbench_screen_run_status(run.id)

    @api.model
    def workbench_screen_runs(self, page=0):
        self._authorize()
        if type(page) is not int or page < 0:
            raise ValidationError('无效页码')
        runs = self.env[RUN].search([('company_id', '=', self.env.company.id), ('requested_by', '=', self.env.uid),
                                     ('confirmed_at', '!=', False)], order='confirmed_at desc,id desc',
                                    limit=21, offset=page*20)
        return dict(rows=[self.workbench_screen_run_status(r.id) for r in runs[:20]], more=len(runs)>20)

    @api.model
    def workbench_screen_run_status(self, run_id):
        run = self._my_run(run_id)
        rows, totals = [], {}
        for line in run.line_ids:
            try:
                shop = self._wb_store(line.shop_id.id)
                self._read_screen_shop(shop.id)
                if any(shop[k] != line[k] for k in ('seller_id','marketplace_seller_id','site','logistic_type')):
                    raise AccessError('店铺已改绑')
            except (AccessError, ValidationError, BffError):
                continue
            screen = line.screening_id
            counts = None
            if line.state == 'succeeded' and screen.batch_id:
                outcome = screen.outcome
                counts = dict(outcome['result_list_counts'], evaluated=outcome['evaluated'])
                counts['existing'] -= counts['unresolved']
                for key in TOTALS:
                    totals[key] = totals.get(key, 0) + counts[key]
            rows.append(dict(id=line.id, shop_id=shop.id, name=shop.name, site=line.site, seller_id=line.seller_id,
                marketplace_seller_id=line.marketplace_seller_id, state=line.state, stage=line.stage,
                attempts=line.attempts, completed_reads=line.completed_reads, error_code=line.error_code,
                last_progress_at=line.last_progress_at, next_retry_at=line.next_retry_at,
                stale=line.state == 'running' and bool(run.confirmed_at) and
                    (line.last_progress_at or run.confirmed_at) < fields.Datetime.now() - timedelta(minutes=3),
                preview_id=screen.id, semantics=line.semantics, batch_id=screen.batch_id.id, counts=counts))
        return dict(run_id=run.id, digest=run.digest, criteria=run.criteria, confirmed_at=run.confirmed_at,
                    state=run.state, lines=rows, restricted=len(rows) != len(run.line_ids), totals=totals or None)

    @api.model
    def workbench_screen_run_retry(self, run_id, line_id):
        self._bulk_enabled()
        run = self._my_run(run_id, lock=True)
        line = run.line_ids.filtered(lambda l: type(line_id) is int and l.id == line_id)
        if not line:
            raise AccessError('子任务不可用')
        line._lock()
        if run.cancel_requested_at or line.state != 'failed' or line.screening_id.batch_id:
            raise ValidationError('只能重试失败且未落库的店铺')
        self._check_screen_line(line)
        line._set(dict(state='queued', error_code=False, attempts=0, next_retry_at=False, stage=False))
        run._summarize()
        return self.workbench_screen_run_status(run.id)

    @api.model
    def workbench_screen_run_cancel(self, run_id):
        run = self._my_run(run_id, lock=True)
        pending = run.line_ids.filtered(lambda l: l.state in ('queued','running','retry'))
        if pending:
            run._set({'cancel_requested_at': fields.Datetime.now()})
            pending.filtered(lambda l: not l.lease_id)._set({'state': 'cancelled'})
            run._summarize()
        return self.workbench_screen_run_status(run.id)
