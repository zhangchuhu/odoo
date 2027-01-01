"""Publication-bound, single-listing observation and read-only scheduled ingestion."""
from datetime import datetime, timedelta, timezone
import logging
import re
import uuid
from zoneinfo import ZoneInfo

from odoo import SUPERUSER_ID, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.meli_bff.service import BffError

from ..domain import canonical_hash
from ..domain.effects import DAY, WEEK, effect_windows, summarize_effect_window
from ..domain.screening import SITE_ZONES
from .effect_sources import SourceIssue, fetch_day
from .optimization import PREFIX

_logger = logging.getLogger(__name__)
EFFECT = PREFIX + 'effect.'
PARAM = 'meli_optimization.effects.'
SOURCES = ('orders', 'visits', 'stock', 'ads')
EVENTS = ('price', 'promotion', 'stock', 'ads_enabled', 'budget', 'target_roas')


def observation_case_ids(env, include_disabled=False):
    params = env['ir.config_parameter'].sudo()
    configured = [params.get_param(PARAM + 'case_id') or '',
                  *(params.get_param(PARAM + 'additional_case_ids') or '').split(',')]
    owners = dict.fromkeys((int(value.strip()) for value in configured if value.strip().isdecimal()), True)
    prefix = PARAM + 'sync_link.'
    for row in params.search([('key', '=like', prefix + '%')]):
        owner = row.value.lstrip('-')
        if row.key.startswith(prefix) and owner.isdecimal():
            owners[int(owner)] = not row.value.startswith('-')
    return [owner for owner, enabled in owners.items() if enabled or include_disabled]


class EffectScoped(models.AbstractModel):
    _name = EFFECT + 'scope'
    _description = 'Effect data scope'

    company_id = fields.Many2one('res.company', required=True, index=True)
    shop_id = fields.Many2one('meli.independent.store', required=True, index=True)
    item_id = fields.Char(required=True, index=True)


class EffectObservation(models.Model):
    _name = EFFECT + 'observation'
    _inherit = EFFECT + 'scope'
    _description = 'Verified product-image observation'
    _order = 'verified_at desc, id desc'

    publication_id = fields.Many2one(PREFIX + 'image.publication', required=True, ondelete='restrict')
    snapshot_id = fields.Many2one(PREFIX + 'snapshot', required=True, ondelete='restrict')
    variant_key = fields.Char(required=True)
    verified_at = fields.Datetime(required=True)
    platform_effective_at = fields.Datetime()
    time_source = fields.Char(required=True, default='verified_at')
    effective_on = fields.Date(required=True)
    uncertain_from = fields.Date()
    timezone_name = fields.Char(required=True)
    evidence = fields.Json(required=True)
    change_kind = fields.Selection([('main_image', 'Main image'), ('detail_images', 'Detail images'),
                                   ('mixed', 'Mixed')], required=True)
    _unique_publication = models.Constraint('UNIQUE(publication_id)', 'Publication already observed')


class EffectDaily(models.Model):
    _name = EFFECT + 'daily'
    _inherit = EFFECT + 'scope'
    _description = 'Daily product data from a verified source'

    day = fields.Date(required=True, index=True)
    scope = fields.Char(required=True)
    source = fields.Selection([(s, s) for s in SOURCES], required=True)
    policy_version = fields.Integer(required=True, default=1)
    state = fields.Selection([('ok', 'Complete'), ('partial', 'Partial')], required=True)
    values = fields.Json(required=True)
    pulled_at = fields.Datetime(required=True)
    _unique_day = models.Constraint('UNIQUE(company_id,shop_id,item_id,day,scope,source,policy_version)',
                                    'Duplicate daily publication metric')


class EffectEvent(models.Model):
    _name = EFFECT + 'event'
    _inherit = EFFECT + 'scope'
    _description = 'Product observation event'

    observed_on = fields.Date(required=True)
    event_type = fields.Selection([(kind, kind) for kind in EVENTS], required=True)
    note = fields.Char(required=True)
    actor_id = fields.Many2one('res.users', required=True)


class EffectSync(models.Model):
    _name = EFFECT + 'sync'
    _inherit = EFFECT + 'scope'
    _description = 'Recoverable source/day synchronization'

    case_id = fields.Many2one(PREFIX + 'case', required=True, ondelete='restrict')
    source = fields.Selection([(s, s) for s in SOURCES], required=True)
    day = fields.Date(required=True)
    state = fields.Selection([(s, s) for s in ('queued', 'running', 'done', 'waiting')], required=True, default='queued')
    due_at = fields.Datetime(required=True, default=fields.Datetime.now)
    last_error = fields.Char()
    finished_at = fields.Datetime()
    attempts = fields.Integer(default=0)
    lease = fields.Char()
    lease_until = fields.Datetime()
    _unique_source = models.Constraint('UNIQUE(company_id,shop_id,item_id,source,day)',
                                       'Duplicate effect synchronization')

    @api.model
    def _cron_effect_sync(self):
        """Commit claims before platform calls; fence results by exact lease."""
        config = self.env['ir.config_parameter'].sudo()
        reader_id = config.get_param(PARAM + 'reader_id', '')
        if not reader_id.isdecimal():
            return
        for case in self.env[PREFIX + 'case'].browse(observation_case_ids(self.env)).exists():
            if case.shop_id:
                self._sync_observation_case(case, int(reader_id), config)

    def _sync_observation_case(self, case, reader_id, config):
        company = case.company_id
        scoped = case.with_user(int(reader_id)).with_context(allowed_company_ids=[company.id])
        try:
            identity = scoped._effect_identity(scoped)
        except (AccessError, ValidationError, BffError):
            return
        variants = {}
        for peer in scoped.search([('company_id','=',company.id), ('shop_id','=',case.shop_id.id),
                                   ('variant_item_id','=',identity['item_id']), ('variant_identity','!=',False)]):
            other = scoped._effect_identity(peer)
            if other['item_id'] == identity['item_id'] and other['shop'] == identity['shop']:
                variants[other['variant_key']] = other['variant']
        now = fields.Datetime.now()
        local = now.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(identity['timezone']))
        if local.hour >= 6:
            scoped._effect_enqueue(scoped, identity, recent_only=True)
        self.env['ir.cron']._commit_progress(remaining=1)
        for _ in range(5):
            job = self._effect_claim(case.id)
            if not job:
                self.env['ir.cron']._commit_progress(remaining=0)
                break
            try:
                if job['source'] == 'stock' and job['day'] != scoped._effect_today(identity):
                    raise SourceIssue('stock_snapshot_missed')
                config_currency = config.get_param(PARAM + 'ads_currency') or None
                values = fetch_day(identity['shop'], identity['item_id'], identity['variant'], job['source'],
                                   job['day'], config_currency if re.fullmatch(r'[A-Z]{3}', config_currency or '') else None,
                                   variants=variants)
                error, retry = None, False
            except SourceIssue as exc:
                values, error, retry = {}, exc.code, exc.retry
            except (AccessError, ValidationError, BffError) as exc:
                status = getattr(exc, 'status', None)
                values, error, retry = {}, 'authorization_required' if not status or status in (401, 403) else f'http_{status}', status in (429, 500, 502, 503, 504)
            except (KeyError, TypeError, ValueError):
                values, error, retry = {}, 'invalid_source_schema', False
            except Exception as exc:
                _logger.warning('Effect read failed for %s %s (%s)', job['source'], job['day'], type(exc).__name__)
                values, error, retry = {}, 'source_unavailable', True
            self._effect_finish(job, identity, values, error, retry)
            if not self.env['ir.cron']._commit_progress(1, remaining=1):
                break

    def _effect_claim(self, case_id):
        with self.env.registry.cursor() as cr:
            cr.execute("""
                SELECT id FROM meli_optimization_effect_sync
                WHERE case_id=%s AND due_at <= (now() AT TIME ZONE 'UTC')
                  AND (state='queued' OR (state='running' AND lease_until <= (now() AT TIME ZONE 'UTC')))
                ORDER BY CASE WHEN source='stock' THEN 0 ELSE 1 END, day DESC, id
                LIMIT 1 FOR UPDATE SKIP LOCKED
            """, [case_id])
            hit = cr.fetchone()
            if not hit:
                return None
            row = api.Environment(cr, SUPERUSER_ID, {})[EFFECT + 'sync'].browse(hit[0])
            lease = uuid.uuid4().hex
            row.write({'state': 'running', 'lease': lease, 'lease_until': fields.Datetime.now() + timedelta(minutes=5),
                       'attempts': row.attempts + 1})
            job = {'id': row.id, 'lease': lease, 'source': row.source, 'day': row.day}
            cr.commit()
            return job

    def _effect_finish(self, job, identity, results, error, retry):
        with self.env.registry.cursor() as cr:
            cr.execute('SELECT id FROM meli_optimization_effect_sync WHERE id=%s AND lease=%s AND state=%s '
                       "AND lease_until > (now() AT TIME ZONE 'UTC') FOR UPDATE",
                       [job['id'], job['lease'], 'running'])
            if not cr.fetchone():
                return False
            env = api.Environment(cr, SUPERUSER_ID, {})
            row = env[EFFECT + 'sync'].browse(job['id'])
            now = fields.Datetime.now()
            daily = env[EFFECT + 'daily']
            base = dict(company_id=row.company_id.id, shop_id=row.shop_id.id, item_id=row.item_id,
                        day=row.day, source=row.source, policy_version=1)
            for scope, (status, values) in results.items():
                key = identity['variant_key'] if scope == 'variant' else scope
                fields_key = dict(base, scope=key)
                old = daily.search([(name, '=', value) for name, value in fields_key.items()], limit=1)
                data = dict(state=status, values=values, pulled_at=now)
                if old:
                    old.write(data)
                else:
                    daily.create(dict(fields_key, **data))
            if retry and row.attempts < 5:
                state = 'queued'
            else:
                state = 'waiting' if error else 'done'
            row.write(dict(state=state, last_error=error, finished_at=now, lease=False, lease_until=False,
                           due_at=now + timedelta(minutes=min(2 ** row.attempts, 60))))
            cr.commit()
            return True


class EffectWorkbench(models.Model):
    _inherit = PREFIX + 'case'

    def _effect_identity(self, case):
        snapshot = self._wb_snapshot(case)
        payload = snapshot.payload or {}
        shop = self._gallery_shop(case, payload)
        item_id = payload.get('item_id') or payload.get('id')
        if shop.company_id != case.company_id or not isinstance(item_id, str) or not item_id.startswith(shop.site):
            raise ValidationError('无法确认商品的授权店铺')
        if shop.site not in SITE_ZONES:
            raise ValidationError('站点统计时区未配置')
        variant = payload.get('variant_scope') or {}
        return dict(shop=shop, item_id=item_id, timezone=SITE_ZONES[shop.site], variant=variant,
                    variant_key='variant:' + (case.variant_identity or str(case.id)))

    def _effect_base(self, case, identity):
        return [('company_id', '=', case.company_id.id), ('shop_id', '=', identity['shop'].id),
                ('item_id', '=', identity['item_id'])]

    def _effect_today(self, identity):
        return datetime.now(timezone.utc).astimezone(ZoneInfo(identity['timezone'])).date()

    def _effect_observations(self, case, identity):
        return self.env[EFFECT + 'observation'].sudo().search(self._effect_base(case, identity))

    def _effect_enqueue(self, case, identity, recent_only=False, observation=None, owner=None):
        today = self._effect_today(identity)
        start = min(today - 14 * DAY, observation.effective_on - 28 * DAY) if observation and not recent_only else today - 14 * DAY
        start = max(start, today - 90 * DAY)
        model = self.env[EFFECT + 'sync'].sudo()
        lock = f'effects:{case.company_id.id}:{identity["shop"].id}:{identity["item_id"]}'
        self.env.cr.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', [lock])
        domain = self._effect_base(case, identity)
        existing = {(r.source, r.day): r for r in model.search(domain + [('day', '>=', start)])}
        now = fields.Datetime.now()
        covered = set()
        if not recent_only and identity['variant'].get('site_variant_ids'):
            covered = {(d.source,d.day) for d in self.env[EFFECT + 'daily'].sudo().search(
                domain + [('scope','=',identity['variant_key']), ('day','>=',start), ('policy_version','=',1),
                          ('source','in',('orders','stock'))])}
        payload = []
        relevant = []
        for source in SOURCES:
            days = [today] if source == 'stock' else [start + n * DAY for n in range((today - start).days)]
            for day in days:
                row = existing.get((source, day))
                if not row:
                    payload.append(dict(company_id=case.company_id.id, shop_id=identity['shop'].id,
                                        item_id=identity['item_id'], case_id=(owner or case).id, source=source, day=day))
                    continue
                if row.state not in ('queued', 'running') and (source != 'stock' or not recent_only):
                    due = not row.finished_at or now - row.finished_at >= timedelta(hours=20)
                    missing_variant = (not recent_only and identity['variant'].get('site_variant_ids')
                                       and source in ('orders','stock') and (source,day) not in covered)
                    reauthorized = (row.last_error in ('authorization_required','source_unavailable')
                                    and row.finished_at and identity['shop'].authorized_at
                                    and identity['shop'].authorized_at > row.finished_at)
                    if (row.state == 'done' and (due or missing_variant)) or (
                            row.state == 'waiting' and (not recent_only or reauthorized)):
                        row.write(dict(state='queued', due_at=now, attempts=0))
                relevant.append(row.id)
        return relevant + model.create(payload).ids

    def _effect_record_publication(self, publication, verified_at):
        p = publication.preview or {}
        target = p.get('target') or {}
        case = publication.case_id
        shop = self.env['meli.independent.store'].sudo().browse(p.get('shop_id')).exists()
        item_id = target.get('item_id')
        if not shop or shop.company_id != case.company_id or not item_id or not verified_at or shop.site not in SITE_ZONES:
            return
        plan_id = (publication.proposal_id.payload or {}).get('generation_plan_id')
        if publication.state == 'published' and type(plan_id) is int and shop == case.shop_id:
            plan = self.env[PREFIX + 'artifact'].sudo().browse(plan_id).exists()
            if plan and plan.case_id == case:
                case._styling_feedback(plan, 'publish', publication.id, publication=publication)
        if not self._effect_sync_owner(case, {'shop': shop, 'item_id': item_id}):
            return
        obs = self.env[EFFECT + 'observation'].sudo()
        if obs.search_count([('publication_id', '=', publication.id)], limit=1):
            return
        v = fields.Datetime.to_datetime(verified_at)
        zone = ZoneInfo(SITE_ZONES[shop.site])
        local_date = v.replace(tzinfo=timezone.utc).astimezone(zone).date()
        progress = publication.progress or {}
        mutation_times = [
            fields.Datetime.to_datetime(step['started_at']) for step in progress.get('diagnostics', [])
            if step.get('operation') in ('link', 'update') and step.get('started_at')
        ]
        if progress.get('dispatched_at') and progress.get('operation') in ('link', 'update'):
            mutation_times.append(fields.Datetime.to_datetime(progress['dispatched_at']))
        uncertain = (min(mutation_times).replace(tzinfo=timezone.utc).astimezone(zone).date()
                     if mutation_times else None)
        batch = progress.get('batch') or {}
        plan = batch.get('plan') or []
        final = plan[-1] if plan else {}
        changed = target.get('selected_variant_id')
        old = next((entry.get('picture_ids') for entry in target.get('variants', []) if entry.get('id') == changed),
                   target.get('picture_ids')) or []
        new = (final.get('variants') or {}).get(changed) or final.get('root') or progress.get('uploaded') or []
        actual = list(new)
        if old and actual and old[0] == actual[0]:
            kind = 'detail_images'
        elif old and actual and old[1:] == actual[1:]:
            kind = 'main_image'
        else:
            kind = 'mixed'
        obs.create(dict(company_id=case.company_id.id, shop_id=shop.id, item_id=item_id,
                        publication_id=publication.id, snapshot_id=p['snapshot_id'], verified_at=v,
                        variant_key=('variant:' + case.variant_identity) if case.variant_identity else 'listing',
                        effective_on=local_date, uncertain_from=uncertain if uncertain and uncertain < local_date else False,
                        timezone_name=SITE_ZONES[shop.site], change_kind=kind,
                        evidence={'before': old, 'after': actual, 'digest': canonical_hash({'before': old, 'after': actual})}))

    def _effect_pilot(self, case, identity):
        return case.id in observation_case_ids(self.env)

    def _effect_sync_owner(self, case, identity, include_disabled=False):
        owners = self.search([('id', 'in', observation_case_ids(self.env, include_disabled)),
                              ('company_id', '=', case.company_id.id), ('shop_id', '=', identity['shop'].id)])
        for owner in owners:
            item_id = owner.variant_item_id or self._wb_snapshot(owner).payload.get('item_id')
            if item_id == identity['item_id']:
                return owner
        return None

    @api.model
    def workbench_effect_sync_toggle(self, case_id, enabled):
        case = self._wb_case(case_id, True)
        identity = self._effect_identity(case)
        if type(enabled) is not bool:
            raise ValidationError('请选择开启或关闭')
        # Serialize sibling variants on the same listing, including the first enable.
        lock = f'effects:{case.company_id.id}:{identity["shop"].id}:{identity["item_id"]}'
        self.env.cr.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', [lock])
        owner = self._effect_sync_owner(case, identity, include_disabled=True) or case
        # Concurrent first enables from different variants must target the same parameter.
        key = PARAM + 'sync_link.%s.%s.%s' % (case.company_id.id, identity['shop'].id, identity['item_id'])
        params = self.env['ir.config_parameter'].sudo()
        params.set_param(key, str(owner.id if enabled else -owner.id))
        if enabled:
            self._effect_enqueue(case, identity, owner=owner)
        return enabled

    @api.model
    def workbench_effect_sync(self, case_id, publication_id=None):
        case = self._wb_case(case_id, True)
        identity = self._effect_identity(case)
        owner = self._effect_sync_owner(case, identity)
        if not owner:
            raise ValidationError('该商品尚未启用效果观察同步')
        obs = self._effect_select(case, identity, publication_id)
        return {'sync_ids': self._effect_enqueue(case, identity, observation=obs, owner=owner)}

    def _effect_select(self, case, identity, publication_id):
        rows = self._effect_observations(case, identity).filtered(lambda row: row.variant_key in (identity['variant_key'], 'listing'))
        if publication_id is not None and publication_id is not False:
            if type(publication_id) is not int:
                raise ValidationError('无效发布记录')
            selected = rows.filtered(lambda row: row.publication_id.id == publication_id)
            if not selected:
                raise AccessError('发布记录不属于当前商品')
            return selected
        return rows[:1]

    @api.model
    def workbench_effect_event_add(self, case_id, observed_on, event_type, note):
        case = self._wb_case(case_id, True)
        identity = self._effect_identity(case)
        try:
            day = fields.Date.to_date(observed_on)
        except (TypeError, ValueError) as exc:
            raise ValidationError('日期无效') from exc
        if (not day or day > self._effect_today(identity) or event_type not in EVENTS
                or not isinstance(note, str) or not 0 < len(note.strip()) <= 500):
            raise ValidationError('同期事件内容无效')
        event = self.env[EFFECT + 'event'].sudo().create(dict(company_id=case.company_id.id, shop_id=identity['shop'].id,
            item_id=identity['item_id'], actor_id=self.env.uid, observed_on=day, event_type=event_type, note=note.strip()))
        return {'id': event.id}

    @api.model
    def workbench_effects(self, case_id, publication_id=None):
        case = self._wb_case(case_id)
        identity = self._effect_identity(case)
        today = self._effect_today(identity)
        versions = self._effect_observations(case, identity)
        obs = self._effect_select(case, identity, publication_id)
        first = min(today - 14 * DAY, obs.effective_on - 28 * DAY) if obs else today - 14 * DAY
        domain = self._effect_base(case, identity)
        records = self.env[EFFECT + 'daily'].sudo().search(domain + [('day', '>=', first), ('day', '<=', today),
            ('scope', 'in', ['listing', 'ads', identity['variant_key']]), ('policy_version', '=', 1)], order='day,source')
        day_rows = [dict(day=r.day.isoformat(), source=r.source,
                         scope='variant' if r.scope == identity['variant_key'] else r.scope,
                         state=r.state, values=r.values, pulled_at=fields.Datetime.to_string(r.pulled_at)) for r in records]
        def version_key(row):
            return row.verified_at, row.id

        published_days = {v.effective_on for v in versions}
        unknown_intervals = [(v.uncertain_from, v.effective_on) for v in versions if v.uncertain_from]
        windows = {}
        for scope in ('listing', 'variant', 'ads'):
            rows = [r for r in day_rows if r['scope'] == scope]
            peers = versions if scope != 'variant' else versions.filtered(lambda v: v.variant_key in ('listing', identity['variant_key']))
            prior = max((v.effective_on for v in peers if obs and version_key(v) < version_key(obs)), default=None)
            following = min((v.uncertain_from or v.effective_on for v in peers
                             if obs and version_key(v) > version_key(obs)), default=None)
            base = obs.effective_on - 28 * DAY if obs else None
            if prior:
                base = max(base, prior + DAY)
            definitions = effect_windows(obs.effective_on if obs else None, today, base, following)
            if obs and obs.uncertain_from:
                safe = (obs.uncertain_from - base).days // 7
                definitions['baseline'] = ((obs.uncertain_from - min(4, safe) * WEEK).isoformat(),
                                           obs.uncertain_from.isoformat()) if safe > 0 else None
            def summarize(interval):
                return summarize_effect_window(rows, *interval, scope)
            baseline = summarize(definitions['baseline']) if definitions['baseline'] else None
            if baseline:
                week_count = (fields.Date.to_date(baseline['range'][1]) - fields.Date.to_date(baseline['range'][0])).days / 7
                for key in ('visits', 'orders', 'conversion_orders', 'units', 'impressions', 'clicks', 'direct_units', 'cost', 'direct_sales', 'ad_sales', 'out_of_size'):
                    if baseline['metrics'].get(key) is not None:
                        baseline['metrics'][key] /= week_count
            recent = []
            for interval in definitions['recent']:
                record = summarize(interval)
                record['mixed'] = any(interval[0] <= d.isoformat() < interval[1] for d in published_days) or any(
                    start.isoformat() < interval[1] and interval[0] <= end.isoformat() for start, end in unknown_intervals)
                recent.append(record)
            windows[scope] = dict(recent=recent, baseline=baseline,
                                  weeks=[dict(week, **summarize(week['range'])) for week in definitions['weeks']])
        latest_stock = next((r['values'] for r in reversed(day_rows) if r['source'] == 'stock' and r['state'] == 'ok'), None)
        sources = {}
        jobs = self.env[EFFECT + 'sync'].sudo().search(domain + [('day', '>=', today - 14 * DAY)], order='day desc, id desc')
        for source in SOURCES:
            subset = jobs.filtered(lambda j: j.source == source)
            last = subset[:1]
            sources[source] = dict(state=last.state or 'missing', code=last.last_error or None,
                                   pending=len(subset.filtered(lambda j: j.state in ('queued', 'running'))),
                                   updated_at=fields.Datetime.to_string(last.finished_at) if last.finished_at else None)
        events = [{'date': e.observed_on.isoformat(), 'type': e.event_type, 'note': e.note}
                  for e in self.env[EFFECT + 'event'].sudo().search(domain + [('observed_on', '>=', first)], order='observed_on desc')]
        events += [{'date': v.effective_on.isoformat(), 'type': 'publication', 'note': f'发布 #{v.publication_id.id}'}
                   for v in versions if v.effective_on >= first]
        stock = [r for r in day_rows if r['source'] == 'stock']
        for previous, current in zip(stock, stock[1:]):
            before, after = previous['values'], current['values']
            if before.get('currency') == after.get('currency') and before.get('price') != after.get('price'):
                events.append({'date': current['day'], 'type': 'price', 'note': '平台采样价格发生变化'})
            if after.get('out_of_size') and not before.get('out_of_size'):
                events.append({'date': current['day'], 'type': 'stock', 'note': '检测到断码'})
        settings = [r['values'] for r in day_rows if r['source'] == 'ads' and r['values'].get('observed_settings_on')]
        for before, after in zip(settings, settings[1:]):
            for key, kind, label in (('observed_budget', 'budget', '广告预算'),
                                     ('observed_target_roas', 'target_roas', '目标 ROAS'),
                                     ('observed_ad_status', 'ads_enabled', '广告状态')):
                if before.get(key) is not None and after.get(key) is not None and before[key] != after[key]:
                    events.append({'date': after['observed_settings_on'], 'type': kind, 'note': label + '发生变化'})
        hint = self._effect_hint(windows, events)
        return dict(identity={'item_id': identity['item_id'], 'timezone': identity['timezone'],
                              'variant': identity['variant'].get('label'), 'pilot': self._effect_pilot(case, identity),
                              'can_sync': bool(self._effect_sync_owner(case, identity))},
                    observation=({'id': obs.publication_id.id, 'date': obs.effective_on.isoformat(), 'kind': obs.change_kind,
                                  'verified_at': fields.Datetime.to_string(obs.verified_at)} if obs else None),
                    versions=[{'id': v.publication_id.id, 'date': v.effective_on.isoformat()} for v in versions if v.variant_key in (identity['variant_key'], 'listing')],
                    windows=windows, daily=day_rows, events=sorted(events, key=lambda e: e['date'], reverse=True),
                    source_status=sources, latest_stock=latest_stock, hint=hint)

    def _effect_hint(self, windows, events):
        listing, variant = windows['listing'], windows['variant']
        recent, earlier = (row['metrics'] for row in variant['recent'])
        if (recent.get('out_of_size') and recent.get('units') is not None and earlier.get('units') is not None
                and recent['units'] < earlier['units']):
            return '近期 Brown 销量回落并出现断码，优先核查库存。'
        settings = self.env['ir.config_parameter'].sudo()
        minimum_visits = settings.get_param(PARAM + 'minimum_visits', '')
        minimum_orders = settings.get_param(PARAM + 'minimum_orders', '')
        if not minimum_visits.isdecimal() or not minimum_orders.isdecimal():
            return None
        base, vbase = listing['baseline'], variant['baseline']
        complete = [(l, v) for l, v in zip(listing['weeks'], variant['weeks']) if l['days'] == v['days'] == 7]
        if not base or not vbase or len(complete) < 2:
            return '完整周或基线尚未齐备，继续观察。'
        start, end = complete[-2][0]['range'][0], complete[-1][0]['range'][1]
        if any(start <= event['date'] < end and event['type'] in EVENTS for event in events):
            return '观察期间有同期变动，继续观察。'
        for link, brown in complete[-2:]:
            metrics, units = link['metrics'], brown['metrics'].get('units')
            if ((metrics.get('visits') or 0) < int(minimum_visits)
                    or (metrics.get('conversion_orders') or metrics.get('orders') or 0) < int(minimum_orders)
                    or metrics.get('conversion') is None or base['metrics'].get('conversion') is None
                    or units is None or vbase['metrics'].get('units') is None):
                return '访问、成交或变体数据不足，继续观察。'
            if metrics['conversion'] <= base['metrics']['conversion'] or units <= vbase['metrics']['units']:
                return None
        return '连续两周链接转化率及 Brown 销量高于基线，可继续观察。'
