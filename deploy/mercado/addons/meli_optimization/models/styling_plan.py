"""One leased observation and one final comparison per frozen intelligent plan."""
import logging
from datetime import timedelta
from uuid import uuid4

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from ..domain import contracts, replica_styling as rules
from .optimization import ExactJson, PREFIX, bounded
from .styling_evidence import EVIDENCE, analysis_companies, enabled

_logger = logging.getLogger(__name__)
ISSUES = ('product_invalid', 'scene_invalid', 'observation_invalid', 'network', 'inputs',
          'source_unverified', 'checking_failed')
JOB = PREFIX + 'styling.plan'
TERMINAL = ('failed', 'succeeded', 'skipped', 'cancelled')
WAITING = {'analysis': 'pending', 'checking': 'checking', 'evidence': 'queued'}
BUSY = {'analysis': 'analyzing', 'checking': 'comparing', 'evidence': 'reading'}


def _soft(task):
    qc = (task.result or {}).get('visual_qc') or {}
    # The operator already reviewed these exact per-image findings. Group checks run separately.
    if qc.get('status') == 'manual_accepted':
        return []
    report = qc.get('report') or {}
    return sorted({v['name'] for v in report.get('styling_checks', []) if v['status'] in ('fail', 'unknown')})


class StylingPlan(models.Model):
    _name = JOB
    _inherit = PREFIX + 'styling.lease'
    _description = 'Shared look for one frozen garment plan'
    _internal_only = True

    plan_id = fields.Many2one(PREFIX + 'artifact', required=True, ondelete='restrict')
    state = fields.Selection([(s, s) for s in ('pending', 'analyzing', 'anchor_pending', 'ready', 'checking',
                                               'comparing', 'reviewed', 'needs_review', 'abandoned')], default='pending', index=True)
    manual_priority = fields.Boolean(default=False)
    issue = fields.Char()
    attempt = fields.Integer()
    batch_kind = fields.Char()
    mode_override = fields.Selection([('coordinate', '智能穿搭'), ('strict', '严格复刻')])
    switched_by = fields.Many2one('res.users', ondelete='restrict')
    switched_at = fields.Datetime()
    look = ExactJson()
    look_digest = fields.Char()
    anchor_id = fields.Many2one(PREFIX + 'artifact', ondelete='restrict')
    candidates = ExactJson()
    review_ids = ExactJson()
    group_report = ExactJson()
    blocked_ids = ExactJson()
    review_revision = fields.Integer(default=0)
    accepted = ExactJson()
    _plan_unique = models.Constraint('UNIQUE(plan_id)', '同一计划只能有一套搭配')

    def _untouched(self):
        plan = self.plan_id
        p = plan.payload
        case = plan.case_id
        tasks = case._patrol_plan_tasks(plan)
        return bool(plan.digest == bounded(p) and p.get('length_policy') == 'source-v1'
                and p['snapshot_id'] == case._wb_snapshot(case).id and p['case_id'] == case.id
                and p['source_manifest'] and contracts.valid_color_policy(p) and p['target_artifact_ids']
                and sorted(t.payload['target_artifact_id'] for t in tasks) == sorted(p['target_artifact_ids'])
                and all(t.snapshot_id.id == p['snapshot_id'] and t.state == 'queued' and not t.lease_epoch
                        and not t.request_ids and t.payload['source_artifact_ids'] == p['source_artifact_ids']
                        for t in tasks))

    def _strict_values(self, reason):
        # A failed scene read grants no edits. Keep the original immutable plan and QC gates.
        plan = self.plan_id
        scenes = [dict(target_id=i, panel=0, role=0, display='unknown', framing='unknown', focus='unknown', slots={})
                  for i in plan.payload['target_artifact_ids']]
        look = rules.make_look('strict', False, dict(product={}, scenes=scenes), [])
        look['switch_reason'] = reason
        return dict(state='ready', look=look, look_digest=bounded([plan.digest, look]),
                    next_at=False, diagnostic=False, issue=False, attempt=0, batch_kind=False)

    def _context_for_target(self, target):
        self.ensure_one()
        if not self.look or target not in self.look['by_target']:
            raise ValidationError('搭配尚未完成或构图已变化')
        panels = self.look['by_target'][target]
        allowed = sorted({slot for panel in panels for slot in panel['allowed']})
        anchor = self.look['anchor_target_id']
        needs = 'model' in allowed and target != anchor
        if needs and not self.anchor_id:
            raise ValidationError('等待首张造型通过质检')
        return dict(switch_reason=self.look.get('switch_reason', ''), mode=self.look['effective_mode'], version=1, look_digest=self.look_digest,
                    plan_digest=self.plan_id.digest, target_artifact_id=target, panels=panels, allowed=allowed,
                    look=self.look['look'], model_policy=self.look['model_policy'], anchor_target_id=anchor,
                    anchor_artifact_id=str(self.anchor_id.id) if needs else None,
                    anchor_digest=self.anchor_id.digest if needs else None)

    def _advance(self, ui):
        plan = self.plan_id
        tasks = ui._patrol_plan_tasks(plan)
        # Use the same sole-attempt exclusion as patrol collection. Neither a
        # late result nor an unresolved request may bring a dropped slot back.
        usage = self.env[PREFIX + 'patrol.usage'].sudo().search([
            ('company_id', '=', plan.company_id.id), ('case_id', '=', plan.case_id.id),
            ('origin', '=', 'patrol'), ('plan_id', '=', plan.id), ('state', '=', 'used')], limit=1)
        line = usage.line_id
        omitted = set()
        if (line and line.state == 'review' and line.company_id == plan.company_id
                and line.case_id == plan.case_id and line.attempt == usage.attempt
                and line.snapshot_id.id == plan.payload['snapshot_id']):
            handoff = (line.decision or {}).get('partial_review') or {}
            if handoff.get('plan_id') == plan.id:
                omitted = set(handoff.get('task_ids') or [])
        latest, repeated = {}, set()
        for task in tasks:
            target = task.payload['target_artifact_id']
            if target in latest:
                repeated.add(target)
            latest[target] = task
        dropped = {target for target, task in latest.items() if task.id in omitted and target not in repeated}
        for target in dropped:
            latest.pop(target)
        anchor = self.look['anchor_target_id']
        if self.state == 'anchor_pending' and anchor not in dropped:
            first = latest.get(anchor)
            if not first or first.state not in TERMINAL:
                return
            image = (first.result or {}).get('image') or {}
            if (first.state != 'succeeded' or not image or (_soft(first) and not self.accepted)
                    or (first.result['visual_qc']['status'] not in ('passed', 'manual_accepted'))):
                self._set(dict(state='needs_review', diagnostic='anchor_failed', next_at=False))
                return
            ref = ui.env[PREFIX + 'artifact'].browse(int(image['artifact_id']))
            if ref.case_id != plan.case_id or ref.company_id != plan.company_id or ref.digest != image['sha256']:
                raise ValidationError('首张造型依据不符')
            self._set(dict(state='ready', anchor_id=ref.id, diagnostic=False))
        if not latest or any(t.state not in TERMINAL and t.payload['target_artifact_id'] not in dropped
                             for t in tasks):
            return
        rows = []
        for target, task in latest.items():
            result = task.result or {}
            if task.state != 'succeeded' or not result.get('image'):
                continue
            image = result['image']
            rows.append(dict(id=str(image['artifact_id']), digest=image['sha256'], target=target,
                             task_id=task.id, chart=image.get('role') == 'size_chart', warnings=_soft(task)))
        rows.sort(key=lambda r: r['target'] != anchor)
        self._set(dict(candidates=rows))
        self._schedule_check([r['id'] for r in rows])

    def _schedule_check(self, ids):
        comparable = [r['id'] for r in self.candidates if r['id'] in ids and not r.get('chart')]
        blocked = set(self.blocked_ids or [])
        self._set(dict(state='checking' if len(comparable) > 1 else 'reviewed',
                       review_ids=comparable, next_at=False, failures=0, diagnostic=False,
                       group_report={'items': {i: 'identity_changed' if i in blocked else 'pass' for i in comparable}},
                       review_revision=self.review_revision + 1, accepted=None))

    def _inputs(self, kind):
        p = self.plan_id.payload
        targets = [dict(id=i, digest=p['target_digests'][i]) for i in p['target_artifact_ids']]
        sources = [dict(id=r['artifact_id'], digest=r['digest']) for r in p['source_manifest']]
        color_sources = set(contracts.garment_color_sources(p))
        sources.sort(key=lambda r: r['id'] not in color_sources)
        if kind == 'checking':
            targets = [dict(id=r['id'], digest=r['digest']) for r in self.candidates if r['id'] in self.review_ids]
            sources = []
        return dict(targets=targets, sources=sources, mode=self.mode_override or p['styling_mode'],
                    allow_restyle=not self.mode_override and p['allow_restyle'],
                    target_color=None, look=dict(look=(self.look or {}).get('look', {}),
                            model_policy=(self.look or {}).get('model_policy', 'keep')))


class StylingCase(models.Model):
    _inherit = PREFIX + 'case'

    def _create_styling_job(self, plan, manual=True):
        self.env[JOB].sudo()._append(dict(company_id=self.company_id.id, plan_id=plan.id, manual_priority=manual))

    def _styling_job(self, plan):
        return self.env[JOB].sudo().search([('company_id', '=', self.env.company.id), ('plan_id', '=', plan.id)], limit=1)

    def _styling_summary(self, plan):
        mode = plan.payload.get('styling_mode', 'strict')
        if mode == 'strict':
            return dict(mode=mode, state='strict', checks={}, look={})
        job = self._styling_job(plan)
        look = job.look or {}
        checks = (job.group_report or {}).get('items', {}).copy()
        for row in job.candidates or []:
            if row['warnings'] and checks.get(row['id']) == 'pass':
                checks[row['id']] = 'unknown'
        retry = job.state == 'needs_review' or (job.state in ('pending', 'checking') and job.failures > 0)
        switch = bool(retry and not look and job.issue == 'scene_invalid' and job._untouched())
        # Reviewed digests are persisted on approved proposals. Keep their original
        # inputs, while fencing recovery actions against stale worker leases.
        digest_values = [job.look_digest, job.candidates, job.group_report, job.state, job.review_revision, job.accepted]
        if job.state != 'reviewed':
            digest_values.extend([job.mode_override, job.lease_epoch, job.failures, job.issue])
        return dict(mode=look.get('effective_mode', job.mode_override or mode), requested=mode, requested_mode=mode,
                    state=job.state, can_retry=retry, can_switch=switch, failures=job.failures,
                    issue=job.issue, attempt=job.attempt, batch_kind=job.batch_kind,
                    next_at=fields.Datetime.to_string(job.next_at) if job.next_at and (
                        job.issue == 'retry_wait' or job.state in ('pending', 'checking')) else False,
                    input_count=len(plan.payload['source_manifest']), target_count=len(plan.payload['target_artifact_ids']),
                    target_color=None, allow_fallback=plan.payload.get('allow_fallback', False),
                    switch_reason=look.get('switch_reason'), look=look.get('look', {}),
                    votes=look.get('votes', {}), reasons=look.get('reasons', []), checks=checks,
                    anchor_id=job.anchor_id.id, diagnostic=job.diagnostic, accepted=list(job.accepted or {}),
                    review_ids=job.review_ids or [],
                    digest=bounded(digest_values))

    def _invalidate_styling_confirmation(self, plan):
        job = self._styling_job(plan)
        if job:
            job._set(dict(accepted=None, review_revision=job.review_revision + 1))

    def _editable_styling(self, case_id, plan_id, digest):
        if type(plan_id) is not int or plan_id <= 0:
            raise ValidationError('无效生成计划')
        case = self._wb_case(case_id, True)
        usage = self.env[PREFIX + 'patrol.usage'].sudo().search([
            ('company_id', '=', self.env.company.id), ('case_id', '=', case.id), ('plan_id', '=', plan_id)], limit=1)
        if usage.line_id:
            line = usage.line_id
            line._lock()
            if (line.state not in ('generating', 'review') or line.redo_checkpoint or line.attempt != usage.attempt
                    or not self.env.user.has_group('meli_bff.group_writer')):
                raise ValidationError('审批版本已变化或无权修改')
        case._lock()
        if not usage.line_id:
            case._manual_version_stamp(plan_id)
            if usage and case._manual_family_confirmed(case._styling_family(usage)):
                raise ValidationError('已审批方案不可修改')
        plan = self.env[PREFIX + 'artifact'].browse(plan_id).exists()
        if not plan or plan.case_id != case or plan.company_id != self.env.company:
            raise AccessError('生成计划不属于当前商品')
        job = case._styling_job(plan)
        if not job:
            raise ValidationError('该计划没有搭配记录')
        job._lock()
        summary = case._styling_summary(plan)
        if summary['digest'] != digest:
            raise ValidationError('搭配报告已更新，请刷新')
        return case, plan, job, summary

    @api.model
    def workbench_styling_abandon(self, case_id, plan_id, digest):
        case, plan, job, _summary = self._editable_styling(case_id, plan_id, digest)
        if job.state != 'needs_review' or job.diagnostic not in ('anchor_failed', 'analysis_failed'):
            raise ValidationError('当前计划不可放弃')
        for task in case._patrol_plan_tasks(plan):
            task._lock()
            if task._unresolved_requests() or task.state not in (*TERMINAL, 'queued'):
                raise ValidationError('尚有执行中或结果未知的任务，请先核对')
            if task.state == 'queued':
                task._transition('cancelled')
        job._set(dict(state='abandoned', diagnostic=False, accepted=None))
        return case._styling_summary(plan)

    @api.model
    def workbench_styling_recheck(self, case_id, plan_id, digest, image_ids):
        case, plan, job, _summary = self._editable_styling(case_id, plan_id, digest)
        if (job.state != 'reviewed' or not isinstance(image_ids, list) or not image_ids
                or any(not isinstance(i, str) for i in image_ids)
                or not set(image_ids) <= {r['id'] for r in job.candidates}
                or len(set(image_ids)) != len(image_ids)):
            raise ValidationError('请核对当前版本的图片')
        job._schedule_check(image_ids)
        return case._styling_summary(plan)

    @api.model
    def workbench_styling_switch(self, case_id, plan_id, digest, mode):
        case, plan, job, summary = self._editable_styling(case_id, plan_id, digest)
        if (not summary['can_switch'] or mode not in ('coordinate', 'strict')
                or mode == 'coordinate' and summary['mode'] != 'restyle'
                or mode not in case._styling_modes(case.shop_id.id)):
            raise ValidationError('仅可在构图分析失败且尚未生图时切换至更保守的模式')
        vals = dict(mode_override=mode, switched_by=self.env.uid, switched_at=fields.Datetime.now(),
                    review_revision=job.review_revision + 1, state='pending', next_at=False, failures=0,
                    diagnostic=False, issue=False, attempt=0, batch_kind=False)
        if mode == 'strict':
            vals.update(job._strict_values('manual_strict'))
        job._set(vals)
        return case._styling_summary(plan)

    @api.model
    def workbench_styling_review(self, case_id, plan_id, digest, image_id=None):
        case, plan, job, summary = self._editable_styling(case_id, plan_id, digest)
        if image_id is None and summary['can_retry']:
            if job.diagnostic == 'anchor_failed':
                first = case._patrol_plan_tasks(plan).filtered(
                    lambda t: t.payload['target_artifact_id'] == job.look['anchor_target_id'])[-1:]
                if not first or first.state != 'succeeded':
                    raise ValidationError('首张造型未通过，请先复核首张或放弃本组')
                case._require_passed_image_qc(first, [first.result['image']], snapshot=first.snapshot_id)
                job._set(dict(state='anchor_pending', next_at=False, diagnostic=False,
                              accepted={str(first.result['image']['artifact_id']): dict(actor=self.env.uid)}))
                return case._styling_summary(plan)
            if not job.look and not job._untouched():
                raise ValidationError('生成任务或商品快照已变化，请刷新')
            job._set(dict(state='checking' if job.look else 'pending', next_at=False, failures=0,
                          issue=False, diagnostic=False, attempt=0, batch_kind=False,
                          review_revision=job.review_revision + 1))
        elif (job.state == 'reviewed' and isinstance(image_id, str)
              and summary['checks'].get(image_id) not in (None, 'pass')):
            accepted = dict(job.accepted or {})
            accepted[image_id] = dict(actor=self.env.uid, at=fields.Datetime.to_string(fields.Datetime.now()))
            job._set(dict(accepted=accepted))
        else:
            raise ValidationError('无法确认该图片的搭配')
        return case._styling_summary(plan)

    def _check_styling_approval(self, plan, slots):
        if plan.payload.get('styling_mode', 'strict') == 'strict':
            return
        job = self._styling_job(plan)
        if not job or job.state != 'reviewed':
            raise ValidationError('请等待整组搭配核对完成')
        summary = self._styling_summary(plan)
        known = {r['id']: r for r in job.candidates}
        for slot in slots:
            if slot.get('kind') == 'source_chart':
                continue
            ref = str(slot['artifact_id'])
            if ref not in known or known[ref]['digest'] != slot['digest']:
                raise ValidationError('候选图变化，请重新核对搭配')
            if known[ref].get('chart'):
                continue
            check = summary['checks'].get(ref)
            if not check or (check != 'pass' and ref not in summary['accepted']):
                raise ValidationError('请确认搭配待复核图片，或排除不合格图片')
        selected = {str(s['artifact_id']) for s in slots if s.get('kind') != 'source_chart'
                    and not known[str(s['artifact_id'])].get('chart')}
        if job.review_ids and job.review_ids[0] not in selected:
            raise ValidationError('首张造型已移除，请先重新核对剩余图片')

    def _styling_claim(self):
        now = fields.Datetime.now()
        paused = enabled(self.env, 'paused')
        jobs = self.env[JOB].sudo()
        scope = [('company_id', '=', self.env.company.id), '|', ('next_at', '=', False), ('next_at', '<=', now)]
        for job in jobs.search(scope + [('state', 'in', ('anchor_pending', 'ready'))], order='next_at, id', limit=20):
            if job._try_lock():
                job._advance(self)
                if job.state in ('ready', 'anchor_pending'):
                    job._set(dict(next_at=now + timedelta(seconds=12)))
        for kind in ('checking', 'analysis', 'evidence'):
            if kind != 'checking' and paused:
                continue
            pool = jobs
            if kind == 'evidence':
                if self.env.company.id not in analysis_companies(self.env):
                    continue
                pool = self.env[EVIDENCE].sudo()
            domain = scope + ['|', ('state', '=', WAITING[kind]), '&', ('state', '=', BUSY[kind]), ('lease_until', '<=', now)]
            order = 'id' if kind == 'evidence' else 'manual_priority desc nulls last, id'
            for row in pool.search(domain, order=order, limit=10):
                if not row._try_lock():
                    continue
                if kind == 'evidence':
                    try:
                        inputs = dict(targets=row._images(), sources=[], mode='coordinate', allow_restyle=False,
                                      target_color='', look={})
                    except (AccessError, ValidationError, ValueError):
                        row._set(dict(state='stale'))
                        continue
                    # Retrying the same gallery today does not charge a second group.
                    if not row.started_at or row.started_at.date() != now.date():
                        if not self.env[PREFIX + 'styling.budget']._reserve(now.date()):
                            continue
                    row._set(dict(started_at=now))
                else:
                    inputs = row._inputs(kind)
                    row._set(dict(issue=False, attempt=row.failures + 1, batch_kind=False, diagnostic=False))
                row._set(dict(state=BUSY[kind], lease_token=str(uuid4()), lease_epoch=row.lease_epoch + 1,
                              worker_id=self.env.uid, lease_until=now + timedelta(seconds=180), next_at=False))
                return dict(inputs, kind=kind, id=row.id, lease_epoch=row.lease_epoch, lease_token=row.lease_token)
        return {}

    def _styling_rpc(self, action, data):
        self._authorize('worker')
        if not self.env.su and (self.env.user.has_group('meli_optimization.group_research_worker')
                                or not self.env.user.has_group('meli_optimization.group_styling_worker')):
            raise AccessError('非图片服务')
        if action == 'claim' and not data:
            return self._styling_claim()
        kind = data.get('kind')
        if (kind not in WAITING or type(data.get('id')) is not int or type(data.get('lease_epoch')) is not int
                or action not in ('heartbeat', 'complete', 'fail')):
            raise ValidationError('无效搭配请求')
        model = EVIDENCE if kind == 'evidence' else JOB
        row = self.env[model].sudo().browse(data['id']).exists()
        if not row or row.company_id != self.env.company:
            raise AccessError('任务不存在')
        row._lock()
        now = fields.Datetime.now()
        if (row.state != BUSY[kind] or row.worker_id.id != self.env.uid or row.lease_epoch != data['lease_epoch']
                or row.lease_token != data.get('lease_token') or not row.lease_until or row.lease_until <= now):
            raise AccessError('搭配任务租约已过期')
        clear = dict(lease_token=False, lease_until=False, worker_id=False)
        if action == 'heartbeat':
            updates = dict(lease_until=now + timedelta(seconds=180))
            if 'progress' in data:
                progress = data['progress']
                running = progress == 'running'
                if (progress not in ('correcting', 'retry_wait', 'running')
                        or (data.get('diagnostic') is not None if running else data.get('diagnostic') not in ISSUES)
                        or type(data.get('attempt')) is not int or data['attempt'] not in ((1, 2, 3) if running else (2, 3))
                        or data.get('batch_kind') not in ('product', 'scene', 'checking')):
                    raise ValidationError('无效的搭配进度')
                if kind != 'evidence':
                    updates.update(issue=False if running else progress, attempt=data['attempt'], batch_kind=data['batch_kind'],
                                   diagnostic=False if running else data['diagnostic'],
                                   next_at=now + timedelta(seconds=30) if progress == 'retry_wait' else False)
            row._set(updates)
        elif action == 'fail':
            exhausted = data.get('exhausted') is True
            issue = data.get('diagnostic')
            if issue not in ISSUES:
                issue = 'observation_invalid' if kind != 'checking' else 'checking_failed'
            count = 3 if exhausted else row.failures + 1
            # Bad inputs stop immediately, before any automatic correction.
            if exhausted and issue == 'inputs' and kind != 'evidence':
                count = max(1, row.attempt)
            retry = not exhausted and count < 3
            state = WAITING[kind] if retry else ('failed' if kind == 'evidence' else 'needs_review')
            values = dict(clear, failures=count, state=state, diagnostic=kind + '_failed',
                          next_at=now + timedelta(seconds=30) if retry and count == 2 else False)
            if kind != 'evidence':
                values.update(issue=issue, attempt=count)
                if (kind == 'analysis' and exhausted and issue == 'scene_invalid'
                        and row.plan_id.payload.get('allow_fallback') is True and not row.mode_override
                        and row._untouched()):
                    values.update(row._strict_values('fallback_strict'))
            row._set(values)
            _logger.warning('Styling %s row=%s issue=%s attempts=%s state=%s', kind, row.id, issue, count, row.state)
        else:
            result = data['result']
            bounded(result)
            values = dict(clear, diagnostic=False, failures=0, next_at=False)
            if kind != 'evidence':
                values.update(issue=False, attempt=0, batch_kind=False)
            if kind == 'checking':
                checked = rules.validate_review(result, row.review_ids)
                blocked = set(row.blocked_ids or [])
                blocked.update(i for i, status in checked['items'].items() if status == 'identity_changed')
                for i in blocked.intersection(checked['items']):
                    checked['items'][i] = 'identity_changed'
                values.update(state='reviewed', group_report=checked, accepted=None, blocked_ids=sorted(blocked))
            elif kind == 'analysis':
                p = row.plan_id.payload
                observations = rules.validate_observations(result, p['target_artifact_ids'])
                examples = self.env[EVIDENCE]._examples(row.plan_id, observations['product'])
                mode = row.mode_override or p['styling_mode']
                look = rules.make_look(mode, not row.mode_override and p['allow_restyle'], observations, examples)
                if row.mode_override:
                    look['switch_reason'] = 'manual_' + row.mode_override
                elif (mode == 'restyle' and not look['anchor_target_id'] and p.get('allow_fallback') is True
                      and row._untouched()):
                    look = rules.make_look('coordinate', False, observations, examples)
                    look['switch_reason'] = 'fallback_coordinate'
                values.update(look=look, look_digest=bounded([row.plan_id.digest, observations, look]),
                              state='anchor_pending' if look['anchor_target_id'] else 'ready')
            else:
                observation = rules.validate_observations(result, [r['id'] for r in row._images()])
                values.update(state='ready', observations=observation, category=observation['product'].get('category'))
            row._set(values)
        return dict(ok=True)

    @api.model
    def workbench_patrol_retry_styling_gallery(self):
        self._authorize()
        if not self.env.user.has_group('base.group_system') or self.env.company.id not in analysis_companies(self.env):
            raise AccessError('仅管理员可重试本公司已启用的图库分析')
        pool = self.env[EVIDENCE].sudo()
        rows = pool.search([('company_id', '=', self.env.company.id), ('state', '=', 'failed')], limit=25)
        for row in rows:
            if row._try_lock() and row.state == 'failed':
                row._set(dict(state='queued' if row._current() else 'stale', diagnostic=False,
                              failures=0, next_at=False))
        return pool._coverage()

    def _styling_summaries(self):
        self.ensure_one()
        rows = self.env[JOB].sudo().search([('company_id', '=', self.company_id.id), ('plan_id.case_id', '=', self.id)])
        return {str(j.plan_id.id): self._styling_summary(j.plan_id) for j in rows}


class StylingTask(models.Model):
    _inherit = PREFIX + 'task'

    def _control(self, operation):
        if operation == 'resume':
            self._authorize()
            if (self.task_type == 'image.generate' and self.state in ('failed', 'waiting')
                    and (job := self._styling_for_task())):
                self.case_id._lock()
                job._lock()
                if job.state not in ('ready', 'anchor_pending'):
                    raise ValidationError('该计划已停止单图生成，请先重新核对搭配或选择整组重做')
                if self.state == 'failed':
                    raise ValidationError('已失败的图片不能单独恢复，请选择整组重做')
        return super()._control(operation)

    def _styling_for_task(self):
        ref = self.payload.get('generation_plan_id')
        if not str(ref or '').isdigit():
            return self.env[JOB]
        return self.env[JOB].sudo().search([('company_id', '=', self.company_id.id),
                                            ('plan_id', '=', int(ref)), ('plan_id.case_id', '=', self.case_id.id)], limit=1)

    def _styling_ready(self, version):
        job = self._styling_for_task()
        if not job:
            return True
        if not self.env.su and not self.env.user.has_group('meli_optimization.group_styling_worker'):
            return False
        if type(version) is not int or version != 1 or not job.look:
            return False
        if self.task_type == 'image.qc':
            return True
        if enabled(self.env, 'paused') or job.state not in ('anchor_pending', 'ready'):
            return False
        target = self.payload['target_artifact_id']
        return (job.state == 'ready' or job.look['anchor_target_id'] == target
                or not any('model' in row['allowed'] for row in job.look['by_target'][target]))

    def _envelope(self):
        envelope = super()._envelope()
        if self.task_type in ('image.generate', 'image.qc'):
            job = self._styling_for_task()
            if job:
                target = self.payload.get('target_artifact_id') or envelope.get('generation_target_artifact_id')
                envelope['styling_context'] = job._context_for_target(target)
        return envelope
