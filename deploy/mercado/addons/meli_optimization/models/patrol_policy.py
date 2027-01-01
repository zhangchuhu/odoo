"""Shop-local daily scheduling. No marketplace requests run inside the scheduler."""
import re
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from psycopg2.errors import UniqueViolation

from odoo import api, fields, models
from odoo.exceptions import AccessError, ConcurrencyError, ValidationError
from odoo.addons.meli_platform_adapter.transport import BffError

from .garment_binding import _uuid
from .garment_generation import _id, _styling_options, STYLING_MODES
from .optimization import ExactJson, PREFIX, bounded
from .patrol_run import IDENTITY, LINE, POLICY, RUN


_DEFAULTS = dict(timezone='Asia/Shanghai', local_time='02:00', stock_gt=15, orders_lt=3, days_gt=14, size_mode='any',
                 styling_mode='strict', allow_restyle=False, allow_fallback=False)
_MODES = ('any', 'broken', 'intact')
_PAGE = 20


def _utc(now):
    return now.astimezone(timezone.utc) if now.tzinfo else now.replace(tzinfo=timezone.utc)


def _schedule(now, zone, local_time):
    """Return latest local due date and the next UTC trigger. Use the first fold on DST rollback."""
    now = _utc(now)
    tz = ZoneInfo(zone)
    today = now.astimezone(tz).date()
    clock = time.fromisoformat(local_time)

    def due(day):
        return datetime.combine(day, clock, tz).astimezone(timezone.utc)

    latest = today if due(today) <= now else today - timedelta(days=1)
    return latest, due(latest + timedelta(days=1)).replace(tzinfo=None)


def _values(values):
    if (not isinstance(values, dict) or values.keys() - _DEFAULTS.keys() - {'id', 'name', 'shop_id'}
            or not _id(values.get('shop_id')) or ('id' in values and not _id(values['id']))):
        raise ValidationError('巡检配置无效')
    _styling_options(values)
    vals = dict(_DEFAULTS, **values)
    if (not isinstance(vals.get('name'), str) or not vals['name'].strip()
            or not _id(vals['stock_gt'], 0) or not _id(vals['orders_lt']) or not _id(vals['days_gt'], 0)
            or vals['size_mode'] not in _MODES or not isinstance(vals['local_time'], str)
            or not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', vals['local_time'])):
        raise ValidationError('请核对巡检名称、时间和筛选条件')
    try:
        ZoneInfo(vals['timezone'])
    except (TypeError, ValueError, OSError, ZoneInfoNotFoundError) as exc:
        raise ValidationError('请选择有效时区') from exc
    vals.pop('id', None)
    vals['name'] = vals['name'].strip()
    return vals


def _identity(shop):
    return {k: shop[k] for k in IDENTITY}


class PatrolPolicy(models.Model):
    _name = POLICY
    _inherit = PREFIX + 'protected'
    _description = 'Daily shop image patrol'
    _internal_only = True
    _order = 'id desc'

    name = fields.Char(required=True)
    shop_id = fields.Many2one('meli.independent.store', required=True, ondelete='restrict', index=True)
    identity = ExactJson(required=True)
    owner_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    state = fields.Selection([(s, s) for s in ('draft', 'active', 'paused')], required=True, default='draft')
    timezone = fields.Char(required=True)
    local_time = fields.Char(required=True)
    stock_gt = fields.Integer(required=True)
    orders_lt = fields.Integer(required=True)
    days_gt = fields.Integer(required=True)
    size_mode = fields.Selection([(s, s) for s in _MODES], required=True)
    styling_mode = fields.Selection([(s, s) for s in STYLING_MODES], required=True, default='strict')
    allow_restyle = fields.Boolean(default=False)
    allow_fallback = fields.Boolean(default=False)
    revision = fields.Integer(default=1, required=True)
    next_run_at = fields.Datetime()
    last_scheduled_date = fields.Date()
    last_merge = ExactJson()
    last_run_id = fields.Many2one(RUN, ondelete='restrict')
    diagnostic = fields.Char()
    request_key = fields.Char(required=True)
    receipts = ExactJson()

    _create_key = models.Constraint('UNIQUE(company_id, request_key)', '巡检策略已创建')
    _receipts = models.Index('USING gin (receipts)')
    _due = models.Index("(next_run_at, id) WHERE state = 'active'")

    def init(self):
        # Bounded synchronization slots only. Receipts stay on their business records.
        self.env.cr.execute('''
            CREATE TABLE IF NOT EXISTS meli_optimization_patrol_request_fence (
                bucket integer PRIMARY KEY,
                version bigint NOT NULL DEFAULT 1
            )
        ''')

    def _criteria(self):
        return dict({k: self[k] for k in _DEFAULTS}, shop_id=self.shop_id.id, name=self.name)

    def _operator(self):
        self.ensure_one()
        if not self.owner_id.active or self.company_id not in self.owner_id.company_ids:
            raise AccessError('巡检负责人权限已撤回')
        ui = self.env[PREFIX + 'case'].with_context({}, allowed_company_ids=[self.company_id.id]).with_user(self.owner_id)
        ui._patrol_shop(self.shop_id.id, self.identity)
        return ui

    def _enqueue(self, mode, now, requested_by, key=None, digest=None):
        """The caller holds the policy lock. Merging never changes a scan's frozen inputs."""
        self.ensure_one()
        runs = self.env[RUN]
        day, next_at = _schedule(now, self.timezone, self.local_time)
        domain = [('policy_id', '=', self.id)]
        if mode == 'scheduled':
            self._set(dict(next_run_at=next_at, diagnostic=False))
            # A merged trigger also consumes its local day, even if the
            # operator subsequently changes today's scheduled time.
            if self.last_scheduled_date and day <= self.last_scheduled_date:
                return False, False
            self._set(dict(last_scheduled_date=day))
        else:
            day = _utc(now).astimezone(ZoneInfo(self.timezone)).date()
        current = runs.search(domain + [('mode', '!=', 'preview'), ('state', 'in', ('queued', 'scanning'))], limit=1)
        if current:
            # The worker may hold the run during a read. Keep the trigger on
            # the policy so the dispatcher never waits on a worker lease.
            self._set(dict(diagnostic='scan_in_progress', last_merge=dict(
                run_id=current.id, mode=mode, business_date=day.isoformat(),
                at=fields.Datetime.to_string(now), requested_by=requested_by)))
            return current, False
        run = runs._append(dict(self.identity, company_id=self.company_id.id, policy_id=self.id,
                                policy_revision=self.revision, criteria=self._criteria(), actor_id=self.owner_id.id,
                                requested_by=requested_by, shop_id=self.shop_id.id, mode=mode, business_date=day,
                                request_key=key, request_hash=digest))
        self._set(dict(last_run_id=run.id, diagnostic=False))
        return run, True

    @api.model
    def _cron_patrol_due(self, now=None):
        if not self.env.su:
            raise AccessError('仅限后台调度')
        if not self.env[PREFIX + 'case']._store_feature('patrol_enabled'):
            return 0
        now = _utc(now or fields.Datetime.now()).replace(tzinfo=None)
        self.flush_model(['state', 'next_run_at'])
        self.env.cr.execute("""
            SELECT id FROM meli_optimization_patrol_policy
            WHERE state = 'active' AND next_run_at <= %s
            ORDER BY next_run_at, id FOR UPDATE SKIP LOCKED
        """, [now])
        count = 0
        for policy in self.browse([row[0] for row in self.env.cr.fetchall()]):
            try:
                policy._operator()
            except (AccessError, ValidationError):
                policy._set(dict(diagnostic='authorization_or_identity'))
                continue
            _, created = policy._enqueue('scheduled', now, policy.owner_id.id)
            count += int(created)
        return count


class PatrolWorkbench(models.Model):
    _inherit = PREFIX + 'case'

    def _patrol_shop(self, shop_id, identity=None):
        self._authorize()
        try:
            shop = self._wb_store(shop_id, screening=True)
        except BffError as exc:
            raise AccessError('缺少店铺读取权限') from exc
        if shop.account_type != 'global' or shop.site != 'MLM':
            raise AccessError('仅支持墨西哥跨境店铺')
        if identity is not None and identity != _identity(shop):
            raise AccessError('巡检店铺身份已变化')
        return shop

    def _patrol_visible_shops(self, selected):
        self._authorize()
        stores = self.env['meli.independent.store']
        visible = {}
        if stores.has_access('read'):
            domain = [('company_id', '=', self.env.company.id), ('state', '=', 'connected')]
            if selected is not None:
                if not selected or selected < 0:
                    return visible
                domain.append(('id', '=', selected))
            for shop in stores.search(domain):
                try:
                    visible[shop.id] = self._patrol_shop(shop.id)
                except (AccessError, ValidationError):
                    continue
        return visible

    @api.model
    def workbench_patrol_policies(self, page=0):
        return self._patrol_policy_page(page)

    def _patrol_policy_page(self, page, version=None):
        if not _id(page, 0):
            raise ValidationError('页码无效')
        self._authorize()
        selected = self._wb_selection()
        shops = self._patrol_visible_shops(selected)
        policies = self.env[POLICY].sudo().search_fetch([
            ('company_id', '=', self.env.company.id), ('shop_id', 'in', list(shops)),
        ], ['identity', 'shop_id', 'revision', 'state', 'write_date', 'last_run_id']).filtered(lambda p: p.identity == _identity(shops[p.shop_id.id]))
        page = min(page, max(0, (len(policies) - 1) // _PAGE))
        visible = policies[page * _PAGE:(page + 1) * _PAGE]
        enabled = self._store_feature('patrol_enabled')
        from .styling_evidence import EVIDENCE, analysis_companies
        modes = self._styling_modes(selected)
        coverage = None
        if self.env.user.has_group('base.group_system') and self.env.company.id in analysis_companies(self.env):
            coverage = self.env[EVIDENCE]._coverage()
        stamp = ['jobs', modes, coverage, page, len(policies), enabled, selected, [[shop.id, shop.name] for shop in shops.values()],
                 [[p.id, p.state, p.revision, str(p.write_date), p.last_run_id.id] for p in visible]]
        downstream, current = self._patrol_downstream(visible.last_run_id, stamp)
        if current == version:
            return {'unchanged': True}
        rows = [dict(p._criteria(), id=p.id, rev=p.revision, state=p.state, shop_name=shops[p.shop_id.id].name,
                     owner_id=p.owner_id.id, next_run_at=fields.Datetime.to_string(p.next_run_at),
                     last_run_id=p.last_run_id.id, last_run_at=fields.Datetime.to_string(p.last_run_id.create_date),
                     last_state=p.last_run_id.state, counts=p.last_run_id.counts or {},
                     downstream=downstream.get(p.last_run_id.id, {}), diagnostic=p.diagnostic) for p in visible]
        return dict(rows=rows, styling_modes=modes, styling_gallery=coverage, total=len(policies), page=page, limit=_PAGE, enabled=enabled, version=current,
                    shop=dict(id=selected, name=shops[selected].name) if selected in shops else None)

    def _patrol_request(self, action, key, *inputs):
        self._authorize()
        key = _uuid(key)
        company = self.env.company.id
        digest = bounded([company, self.env.uid, action, *inputs])
        ui = self.with_context({}, allowed_company_ids=[company])
        # A merged trigger stores its receipt on a policy, a new run on
        # another table. Write the same slot before checking either. A stale
        # REPEATABLE READ snapshot then fails with 40001 and Odoo retries.
        # Unrelated keys sharing a slot still have independent receipts.
        self.env.cr.execute('''
            INSERT INTO meli_optimization_patrol_request_fence AS fence (bucket)
            VALUES (hashtextextended(%s, 0) & 65535)
            ON CONFLICT (bucket) DO UPDATE SET version = fence.version + 1
        ''', [f'patrol:{company}:{key}'])
        ui.env[POLICY].flush_model(['receipts'])
        ui.env[LINE].flush_model(['receipts'])
        self.env.cr.execute("""SELECT receipts -> %s FROM meli_optimization_patrol_policy
                               WHERE company_id = %s AND receipts ? %s
                               UNION ALL
                               SELECT receipts -> %s FROM meli_optimization_patrol_line
                               WHERE company_id = %s AND receipts ? %s LIMIT 1""", [key, company, key] * 2)
        receipt = self.env.cr.fetchone()
        result = None
        if receipt:
            if receipt[0]['digest'] != digest:
                raise ValidationError('请求标识已用于其他操作')
            result = receipt[0]['response']
        else:
            run = ui.env[RUN].sudo().search([('company_id', '=', company), ('request_key', '=', key)], limit=1)
            if run:
                if run.request_hash != digest:
                    raise ValidationError('请求标识已用于其他操作')
                ui._patrol_shop(run.shop_id.id, _identity(run))
                result = dict(run_id=run.id, merged=False)
        return ui, key, digest, result

    def _patrol_policy(self, policy_id, rev, replay):
        if not _id(policy_id) or not _id(rev):
            raise ValidationError('策略编号或版本无效')
        policy = self.env[POLICY].sudo().search([('company_id', '=', self.env.company.id), ('id', '=', policy_id)])
        if not policy:
            raise AccessError('无权操作该巡检策略')
        policy._lock()
        self._patrol_shop(policy.shop_id.id, policy.identity)
        if not replay and policy.revision != rev:
            raise ValidationError('巡检策略已变化，请刷新')
        return policy

    @staticmethod
    def _patrol_receipt(policy, key, digest, response=None):
        result = response or dict(id=policy.id, rev=policy.revision, state=policy.state)
        receipts = dict(policy.receipts or {})
        receipts[key] = dict(digest=digest, response=result)
        policy._set(dict(receipts=receipts))
        return result

    @api.model
    def workbench_patrol_save(self, values, rev, key):
        vals = _values(values)
        ui, key, digest, prior = self._patrol_request('save', key, values, rev)
        shop = ui._patrol_shop(vals['shop_id'])
        if 'id' not in values:
            if not _id(rev, 0) or rev != 0:
                raise ValidationError('新建策略版本应为零')
            if prior:
                ui._patrol_policy(prior['id'], prior['rev'], prior)
                return prior
            ui._check_styling_options(shop.id, vals)
            vals.update(company_id=ui.env.company.id, identity=_identity(shop), owner_id=ui.env.uid, request_key=key)
            try:
                with self.env.cr.savepoint():
                    policy = ui.env[POLICY].sudo()._append(vals)
            except UniqueViolation as exc:
                raise ConcurrencyError('策略已提交，请重新读取') from exc
        else:
            policy = ui._patrol_policy(values['id'], rev, prior)
            if prior:
                return prior
            if 'styling_mode' not in values and policy.shop_id == shop:
                vals.update(styling_mode=policy.styling_mode, allow_restyle=policy.allow_restyle,
                            allow_fallback=values.get('allow_fallback', policy.allow_fallback))
            else:
                ui._check_styling_options(shop.id, vals)
            if policy.state != 'draft' and policy.shop_id.id != shop.id:
                raise ValidationError('已启用策略不可更换店铺')
            if policy.state == 'active' and (policy.timezone, policy.local_time) != (vals['timezone'], vals['local_time']):
                vals['next_run_at'] = _schedule(fields.Datetime.now(), vals['timezone'], vals['local_time'])[1]
            policy._set(dict(vals, revision=rev + 1, identity=_identity(shop)))
        return self._patrol_receipt(policy, key, digest)

    def _patrol_change(self, policy_id, rev, key, action):
        ui, key, digest, prior = self._patrol_request(action, key, policy_id, rev)
        policy = ui._patrol_policy(policy_id, rev, prior)
        if prior:
            return prior
        if action == 'pause':
            if policy.state != 'active':
                raise ValidationError('仅可暂停已启用的策略')
            policy._set(dict(state='paused', revision=rev + 1, next_run_at=False))
        else:
            if policy.state == 'active':
                raise ValidationError('该策略已启用')
            policy._operator()
            next_at = _schedule(fields.Datetime.now(), policy.timezone, policy.local_time)[1]
            policy._set(dict(state='active', revision=rev + 1, next_run_at=next_at, diagnostic=False))
        return self._patrol_receipt(policy, key, digest)

    @api.model
    def workbench_patrol_pause(self, policy_id, rev, key):
        return self._patrol_change(policy_id, rev, key, 'pause')

    @api.model
    def workbench_patrol_resume(self, policy_id, rev, key):
        return self._patrol_change(policy_id, rev, key, 'resume')

    @api.model
    def workbench_patrol_preview(self, values, key):
        vals = _values(values)
        ui, key, digest, prior = self._patrol_request('preview', key, values)
        shop = ui._patrol_shop(vals['shop_id'])
        if 'id' in values:
            policy = ui.env[POLICY].sudo().search([('id', '=', values['id']), ('company_id', '=', ui.env.company.id)])
            if not policy or policy.shop_id.id != shop.id or policy.identity != _identity(shop):
                raise AccessError('无权预览该策略')
            if 'styling_mode' not in values:
                vals.update(styling_mode=policy.styling_mode, allow_restyle=policy.allow_restyle,
                            allow_fallback=values.get('allow_fallback', policy.allow_fallback))
        ui._check_styling_options(shop.id, vals)
        if prior:
            return prior
        day = _utc(fields.Datetime.now()).astimezone(ZoneInfo(vals['timezone'])).date()
        try:
            with self.env.cr.savepoint():
                run = ui.env[RUN].sudo()._append(dict(_identity(shop), shop_id=shop.id, company_id=ui.env.company.id,
                                                      criteria=vals, mode='preview', business_date=day,
                                                      requested_by=ui.env.uid, actor_id=ui.env.uid,
                                                      request_key=key, request_hash=digest))
        except UniqueViolation as exc:
            raise ConcurrencyError('预览已提交，请重新读取') from exc
        return dict(run_id=run.id, merged=False)

    @api.model
    def workbench_patrol_run(self, policy_id, rev, key):
        ui, key, digest, prior = self._patrol_request('run', key, policy_id, rev)
        policy = ui._patrol_policy(policy_id, rev, prior)
        if prior:
            return prior
        if not ui._store_feature('patrol_enabled'):
            raise AccessError('自动巡检已关闭')
        if policy.state != 'active':
            raise ValidationError('请先启用策略')
        policy._operator()
        try:
            with self.env.cr.savepoint():
                run, created = policy._enqueue('manual', fields.Datetime.now(), ui.env.uid, key, digest)
        except UniqueViolation as exc:
            raise ConcurrencyError('巡检已提交，请重新读取') from exc
        result = dict(run_id=run.id, merged=not created)
        return result if created else self._patrol_receipt(policy, key, digest, result)
