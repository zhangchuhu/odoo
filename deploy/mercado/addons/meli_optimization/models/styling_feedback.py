"""Read-only evaluation of replica modes. Never adjusts selection or schedules a sync."""
from collections import Counter
from datetime import datetime, time

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from ..domain import canonical_hash, replica_styling
from ..domain.effects import DAY, WEEK, summarize_effect_window
from .effects import EFFECT
from .optimization import ExactJson, PREFIX
from .patrol_usage import USAGE


FEEDBACK = PREFIX + 'styling.feedback'
ACTIONS = ('approve', 'restyle', 'select_version', 'publish', 'redo', 'skip', 'review')
REASONS = ('shoes', 'accessories', 'hair_makeup', 'garment_distortion', 'other')
MODES = ('strict', 'coordinate', 'restyle')


class StylingFeedback(models.Model):
    _name = FEEDBACK
    _inherit = PREFIX + 'protected'
    _description = 'Replica decision or verified publication'
    _internal_only = True

    shop_id = fields.Many2one('meli.independent.store', ondelete='restrict', index=True)
    plan_id = fields.Many2one(PREFIX + 'artifact', required=True, ondelete='restrict', index=True)
    publication_id = fields.Many2one(PREFIX + 'image.publication', ondelete='restrict')
    event_key = fields.Char(required=True)
    action = fields.Selection([(v, v) for v in ACTIONS], required=True)
    version = fields.Integer(required=True)
    rules_version = fields.Integer(required=True)
    category = fields.Char(required=True)
    requested_mode = fields.Selection([(v, v) for v in MODES], required=True)
    effective_mode = fields.Selection([(v, v) for v in MODES], required=True)
    reason = fields.Selection([(v, v) for v in REASONS])
    look = ExactJson(required=True)

    _once = models.Constraint('UNIQUE(company_id,event_key)', '该搭配事件已记录')
    _pool = models.Index('(company_id,shop_id,category,effective_mode,action)')


def _ratio(a, b):
    return a / b if b else None


def _candidate_calls(tasks):
    """One request can yield several candidates and many visual rereads."""
    attempts = {(r.task_id.id, r.request_id): 1 for r in tasks.request_ids}
    for task in tasks:
        result = task.result or {}
        report = (result.get('visual_qc') or {}).get('report') or {}
        label = (report.get('skill_report') or {}).get('candidate')
        if label in ('candidate_1', 'candidate_2', 'candidate_3'):
            key = task.id, result.get('request_id')
            attempts[key] = int(label[-1])
    events = tasks.env[PREFIX + 'event'].sudo().search([
        ('task_id', 'in', tasks.ids), ('kind', '=', 'image_review_evidence')])
    for event in events:
        key = event.task_id.id, event.payload['request_id']
        attempts[key] = max(attempts.get(key, 0), event.payload['candidate_attempt_number'])
    return sum(attempts.values())


def _aggregate(windows):
    def total(name):
        values = [row.get(name) for row in windows]
        return sum(values) if values and None not in values else None

    result = {name: total(name) for name in ('visits', 'orders', 'conversion_orders')}
    # Weight each conversion rate by the exact visits it was matched to.
    visits = result['visits']
    result['conversion'] = (sum(row['conversion'] * row['visits'] for row in windows if row['visits']) / visits
                            if visits and all(not r['visits'] or r['conversion'] is not None for r in windows)
                            else None)
    clicks, impressions = total('clicks'), total('impressions')
    result['ads'] = dict(clicks=clicks, impressions=impressions,
                         ctr=_ratio(clicks, impressions) if clicks is not None else None)
    return result


def _confounds(rows):
    flags = set()
    for source, key, code in [('stock', 'price', 'price'), ('ads', 'observed_budget', 'budget'),
                              ('ads', 'observed_target_roas', 'target_roas'),
                              ('ads', 'observed_ad_status', 'ads_enabled')]:
        if len({r.values[key] for r in rows if r.source == source and r.values.get(key) is not None}) > 1:
            flags.add(code)
    if any(r.source == 'stock' and (r.values.get('out_of_size') or r.values.get('stock') == 0) for r in rows):
        flags.add('stock')
    return flags


class FeedbackProposal(models.Model):
    _inherit = PREFIX + 'proposal'

    def confirm(self, digest):
        confirmation = super().confirm(digest)
        if self.payload.get('action') == 'images' and self.payload.get('task_ids'):
            plan = self.env[PREFIX + 'artifact'].browse(self.payload['generation_plan_id'])
            self.case_id._styling_feedback(plan, 'approve', self.id)
        return confirmation


class FeedbackCase(models.Model):
    _inherit = PREFIX + 'case'

    def _styling_feedback(self, plan, action, key, *, publication=None, reason=None):
        if not plan or plan.company_id != self.env.company or plan.case_id.company_id != plan.company_id:
            return
        company = plan.company_id.id
        log = self.env[FEEDBACK].sudo()
        event = canonical_hash([plan.id, action, key])
        if log.search_count([('company_id', '=', company), ('event_key', '=', event)], limit=1):
            return
        usage = self.env[USAGE].sudo().search([('company_id', '=', company), ('plan_id', '=', plan.id)], limit=1)
        if not usage:
            return
        family = self._styling_family(usage)
        job = self._styling_job(plan)
        choice = job.look or {}
        requested = plan.payload.get('styling_mode', 'strict')
        log._append(dict(company_id=company, plan_id=plan.id, shop_id=usage.shop_id.id, action=action,
                         event_key=event, publication_id=publication.id if publication else False,
                         version=family.ids.index(usage.id) + 1 if usage in family else 1,
                         rules_version=plan.payload.get('rules_version', 1), requested_mode=requested,
                         effective_mode=choice.get('effective_mode', requested),
                         category=choice.get('category', 'unknown'), look=choice.get('look', {}),
                         reason=reason or False))

    @api.model
    def workbench_restyle_plan(self, case_id, plan_id, expected_revision, styling_mode, key, allow_fallback=False):
        result = super().workbench_restyle_plan(case_id, plan_id, expected_revision, styling_mode, key, allow_fallback)
        self._styling_feedback(self.env[PREFIX + 'artifact'].browse(plan_id), 'restyle', key)
        return result

    @api.model
    def workbench_select_styling_version(self, root_plan_id, plan_id, revision, digest, key):
        result = super().workbench_select_styling_version(root_plan_id, plan_id, revision, digest, key)
        self._styling_feedback(self.env[PREFIX + 'artifact'].browse(plan_id), 'select_version', key)
        return result

    @api.model
    def workbench_styling_review(self, case_id, plan_id, digest, image_id=None, reason=None):
        if reason is not None and (reason not in REASONS or image_id is None):
            raise ValidationError('请选择有效的搭配复核原因')
        result = super().workbench_styling_review(case_id, plan_id, digest, image_id)
        if image_id is not None:
            self._styling_feedback(self.env[PREFIX + 'artifact'].browse(plan_id),
                                   'review', [digest, image_id], reason=reason)
        return result

    def _styling_windows(self, observation):
        """Exclude changes on the publication day as well as in both windows."""
        d = observation.effective_on
        first, last = d - WEEK, d + WEEK
        base = [('company_id', '=', observation.company_id.id), ('shop_id', '=', observation.shop_id.id),
                ('item_id', '=', observation.item_id)]
        changes = self.env[EFFECT + 'event'].sudo().search(base + [
            ('observed_on', '>=', first), ('observed_on', '<=', last)])
        flags = set(changes.mapped('event_type'))
        if observation.uncertain_from or self.env[EFFECT + 'observation'].sudo().search_count(base + [
            ('id', '!=', observation.id), ('effective_on', '>=', first),
            '|', ('effective_on', '<=', last), ('uncertain_from', '<=', last)], limit=1):
            flags.add('publication')
        rows = self.env[EFFECT + 'daily'].sudo().search(base + [
            ('day', '>=', first), ('day', '<=', last), ('policy_version', '=', 1),
            ('scope', 'in', ['listing', 'ads', observation.variant_key])])
        flags.update(_confounds(rows))

        def window(start):
            values = {}
            for scope in ('listing', 'ads'):
                daily = [dict(day=r.day.isoformat(), source=r.source, state=r.state, values=r.values)
                         for r in rows if r.scope == scope]
                values.update(summarize_effect_window(
                    daily, start.isoformat(), (start + WEEK).isoformat(), scope)['metrics'])
            return values

        before, after = window(first), window(d + DAY)
        if any(metrics[k] is None for metrics in (before, after) for k in ('visits', 'orders')):
            flags.add('incomplete')
        return before, after, flags

    def _styling_weekly_summary(self, shop_id, category, mode, end_date):
        """Seven publication dates whose seventh full follow-up day ends by end_date."""
        self._authorize()
        shop = self.env['meli.independent.store'].sudo().browse(shop_id).exists()
        if not shop or shop.company_id != self.env.company:
            raise AccessError('无法访问该店铺')
        if mode not in MODES or category not in (*replica_styling.PRODUCT['category'], 'unknown'):
            raise ValidationError('搭配报表范围无效')
        end = fields.Date.to_date(end_date)
        if not end or end > fields.Date.today():
            raise ValidationError('请选择已结束的统计日期')
        first, stop = end - 13 * DAY, end - 6 * DAY
        base = [('company_id', '=', self.env.company.id), ('shop_id', '=', shop.id)]
        log = self.env[FEEDBACK].sudo()
        scoped = base + [('effective_mode', '=', mode), ('category', '=', category)]
        observations = self.env[EFFECT + 'observation'].sudo().search(base + [
            ('effective_on', '>=', first), ('effective_on', '<', stop)])
        public = log.search(scoped + [('action', '=', 'publish'), ('publication_id', 'in', observations.publication_id.ids)])
        eligible = set(public.publication_id.ids)
        observations = observations.filtered(lambda row: row.publication_id.id in eligible
            and self._effect_sync_owner(row.publication_id.case_id, dict(shop=shop, item_id=row.item_id)))
        before, after, excluded = [], [], Counter()
        for obs in observations:
            left, right, reasons = self._styling_windows(obs)
            if reasons:
                excluded.update(reasons)
            else:
                before.append(left)
                after.append(right)
        usages = self.env[USAGE].sudo().search(base + [('state', '=', 'used'),
            ('used_at', '>=', datetime.combine(first, time.min)), ('used_at', '<', datetime.combine(stop, time.min))])
        plans = []
        for usage in usages:
            choice = self._styling_job(usage.plan_id).look or {}
            effective = choice.get('effective_mode', usage.plan_id.payload.get('styling_mode', 'strict'))
            if effective == mode and choice.get('category', 'unknown') == category:
                plans.append(usage.plan_id.id)
        decisions = log.search(scoped + [('plan_id', 'in', plans)])
        approved = decisions.filtered(lambda r: r.action == 'approve').plan_id
        redone = decisions.filtered(lambda r: r.action in ('redo', 'restyle')).plan_id
        tasks = self.env[PREFIX + 'task'].sudo().browse(
            [i for u in usages if u.plan_id.id in plans for i in (u.task_ids or [])]).exists()
        failed = tasks.filtered(lambda t: t.state == 'failed')
        passed = tasks.filtered(lambda t: ((t.result or {}).get('visual_qc') or {}).get('status') in
                                ('passed', 'manual_accepted'))
        calls = _candidate_calls(tasks)
        return dict(status='no_data' if not observations else 'insufficient' if len(before) < 30 else 'ready',
                    published=len(observations), comparable=len(before), excluded=dict(excluded),
                    before=_aggregate(before), after=_aggregate(after), plans=len(plans),
                    approval_rate=_ratio(len(approved), len(plans)), redo_rate=_ratio(len(redone), len(plans)),
                    failure_rate=_ratio(len(failed), len(tasks)), calls_per_pass=_ratio(calls, len(passed)),
                    reasons=dict(Counter(r.reason for r in decisions if r.reason)))
