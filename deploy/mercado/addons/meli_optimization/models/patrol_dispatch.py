"""Claim one checkpoint. Hooks persist their own business changes, never commit."""
from contextlib import nullcontext
from datetime import datetime, timedelta
from uuid import uuid4

from odoo import fields, models, SUPERUSER_ID
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import SQL

from ..domain.screening import ScreeningCheckError
from .optimization import PREFIX
from .patrol_policy import _identity, _utc
from .patrol_run import LINE, RUN


LEASE = timedelta(seconds=300)
MODELS = {'run': RUN, 'line': LINE}
READ_STAGES = ('catalog', 'observe', 'orders', 'verify_catalog', 'verify')
# A stage becomes runnable only when its single-record hook is installed.
# The generation adapter resolves the frozen usage before calling _patrol_generate.
STAGES = {
    'run': {
        'queued': ('scan', '_patrol_scan_step'),
        'scanning': ('scan', '_patrol_scan_step'),
    },
    'line': {
        'eligible': ('scan', '_patrol_prepare'),
        'preparing': ('scan', '_patrol_reference_step'),
        'ready': ('scan', '_patrol_reserve'),
        'reserved': ('scan', '_patrol_generate_step'),
        'generating': ('scan', '_patrol_collect'),
        'approved': ('publish', '_patrol_publish_step'),
        'publishing': ('publish', '_patrol_publish_step'),
        'unknown': ('publish', '_patrol_reconcile'),
    },
}


class LeaseLost(Exception):
    pass


def _scan_scope(run):
    return dict(_identity(run), run_id=run.id, actor_id=run.actor_id.id, shop_id=run.shop_id.id,
                company_id=run.company_id.id, started_at=run.started_at, mode=run.mode)


def _scan_failed(run, diagnostics):
    from .patrol_scan import scan_progress
    return dict(state='incomplete', finished_at=fields.Datetime.now(), checkpoint=None, next_retry_at=False,
                diagnostics=diagnostics, counts=dict(progress=scan_progress(run.checkpoint or {}, diagnostics)))


def _save_scan(run, deadline, values):
    if deadline <= fields.Datetime.now():
        raise LeaseLost
    run._set(dict(values, revision=run.revision + 1, lease_id=False, lease_until=False))
    return dict(state=run.state, code=(values.get('diagnostics') or {}).get('code'))


class PatrolDispatch(models.Model):
    _inherit = PREFIX + 'case'

    def _patrol_claim(self, role: str, now: datetime) -> tuple[str, int, str] | None:
        if not self.env.su or role not in ('scan', 'publish', 'all'):
            raise AccessError('后台调度专用')
        now = _utc(now).replace(tzinfo=None)
        self.env[RUN].flush_model()
        self.env[LINE].flush_model()
        candidates = []
        for kind, stages in STAGES.items():
            states = tuple(state for state, (required, method) in stages.items()
                           if role in ('all', required) and callable(getattr(self, method, None)))
            if not states:
                continue
            # Lock at most one candidate from each queue. Rotate past the last
            # shop even when its oldest scan still has thousands of pages.
            model = self.env[MODELS[kind]]
            scope = SQL("") if kind == 'run' else SQL("""
                JOIN meli_optimization_patrol_run r ON r.id = job.run_id
                  AND r.state = 'complete' AND r.mode != 'preview' AND r.company_id = job.company_id
            """)
            # Finish measuring each available line before selecting the most
            # constrained variant. Preserve normal rotation outside allocation.
            priority = SQL("") if kind == 'run' else SQL("""
                CASE WHEN job.state='ready' THEN (job.decision->>'candidate_count')::integer END NULLS FIRST,
                CASE WHEN job.state='ready' AND job.decision ? 'candidate_count' THEN job.id END,
            """)
            candidates.append(SQL("""SELECT * FROM (
                SELECT %s AS kind, job.id, job.shop_id, job.shop_id <= last.shop AS wrap,
                       COALESCE(l.turn, 0) AS turn
                FROM %s job %s
                LEFT JOIN meli_optimization_patrol_lease l ON l.kind = %s AND l.record_id = job.id
                CROSS JOIN last
                WHERE job.state IN %s AND (job.next_retry_at IS NULL OR job.next_retry_at <= %s)
                  AND (job.lease_id IS NULL OR COALESCE(l.renewed_until, job.lease_until) <= %s)
                ORDER BY wrap, job.shop_id, %s turn, job.id LIMIT 1 FOR UPDATE OF job SKIP LOCKED
            ) candidate""", kind, SQL.identifier(model._table), scope, kind, states, now, now, priority))
        if not candidates:
            return None
        self.env.cr.execute(SQL("""
            WITH last AS (SELECT COALESCE((
                SELECT shop_id FROM meli_optimization_patrol_lease
                WHERE %s = 'all' OR role = %s ORDER BY turn DESC LIMIT 1
            ), 0) AS shop)
            SELECT kind, id FROM (%s) choices ORDER BY wrap, shop_id, turn, id LIMIT 1
        """, role, role, SQL(" UNION ALL ").join(candidates)))
        selected = self.env.cr.fetchone()
        if not selected:
            return None
        kind, record_id = selected
        row = self.env[MODELS[kind]].browse(record_id)
        token = uuid4().hex
        self.env.cr.execute("""
            INSERT INTO meli_optimization_patrol_lease (kind, record_id, shop_id, role, token, stage, revision)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (kind, record_id) DO UPDATE SET
                turn = EXCLUDED.turn, role = EXCLUDED.role, token = EXCLUDED.token,
                stage = EXCLUDED.stage, revision = EXCLUDED.revision, renewed_until = NULL
        """, [kind, record_id, row.shop_id.id, STAGES[kind][row.state][0], token, row.state, row.revision])
        row._set(dict(lease_id=token, lease_until=now + LEASE))
        return kind, record_id, token

    def _patrol_lease(self, kind, record_id, token):
        if not self.env.su or kind not in MODELS or not token:
            raise AccessError('后台调度专用')
        row = self.env[MODELS[kind]].browse(record_id).exists()
        if not row or row.lease_id != token:
            raise LeaseLost
        self.env.cr.execute("""
            SELECT COALESCE(renewed_until, %s) FROM meli_optimization_patrol_lease
            WHERE kind = %s AND record_id = %s AND token = %s AND stage = %s AND revision = %s
        """, [row.lease_until, kind, record_id, token, row.state, row.revision])
        slot = self.env.cr.fetchone()
        if not slot or slot[0] <= fields.Datetime.now():
            raise LeaseLost
        return row, slot[0]

    def _patrol_renew(self, kind, record_id, token):
        try:
            row, deadline = self._patrol_lease(kind, record_id, token)
        except LeaseLost:
            return False
        now = fields.Datetime.now()
        if now >= deadline:
            return False
        until = now + LEASE
        self.env.cr.execute("""
            UPDATE meli_optimization_patrol_lease SET renewed_until = %s
            WHERE kind = %s AND record_id = %s AND token = %s
        """, [until, kind, row.id, token])
        return until

    def _patrol_actor(self, run, actor):
        if not actor or actor.id == SUPERUSER_ID or not actor.active or run.company_id not in actor.company_ids:
            raise AccessError('巡检操作者权限已撤回')
        ui = self.with_context({}, allowed_company_ids=[run.company_id.id], optimization_scope_v2=True,
                               meli_store_selection=run.shop_id.id).with_user(actor)
        ui._patrol_shop(run.shop_id.id, _identity(run))
        return ui

    def _patrol_scan_prepare(self, claim):
        if claim[0] != 'run':
            raise AccessError('仅限巡检扫描')
        try:
            run, deadline = self._patrol_lease(*claim)
        except LeaseLost:
            return None
        stage = (run.checkpoint or {}).get('stage')
        snapshot, get = {}, None
        try:
            ui = self._patrol_actor(run, run.actor_id)
            if run.state == 'scanning':
                if stage in READ_STAGES:
                    snapshot, get = ui._patrol_scan_snapshot(run.with_env(ui.env).sudo())
                elif stage != 'evaluate':
                    snapshot = dict(prepare_error='invalid_evidence')
        except (UserError, ScreeningCheckError):
            snapshot = dict(prepare_error='authorization_or_identity')
        snapshot.update(state=run.state, stage=stage, revision=run.revision, lease_until=deadline,
                        _dispatch_scope=_scan_scope(run))
        return snapshot, get

    def _patrol_lock_scan(self, claim):
        if not self.env.su or claim[0] != 'run':
            raise AccessError('仅限巡检扫描')
        self.env[RUN].browse(claim[1])._lock()
        run, deadline = self._patrol_lease(*claim)
        if run.state not in STAGES['run']:
            raise LeaseLost
        return run, deadline

    def _patrol_scan_apply(self, claim, snapshot, result, *, heartbeat=None):
        """The only write fence for a detached platform read, including retries."""
        try:
            with self.env.cr.savepoint():
                run, deadline = self._patrol_lock_scan(claim)
                stage = (run.checkpoint or {}).get('stage')
                if (run.revision != snapshot['revision'] or run.state != snapshot['state']
                        or stage != snapshot['stage']):
                    raise LeaseLost
                try:
                    if snapshot['_dispatch_scope'] != _scan_scope(run):
                        raise AccessError('巡检身份已变化')
                    ui = self._patrol_actor(run, run.actor_id)
                    error = snapshot.get('prepare_error')
                except (AccessError, ValidationError):
                    error = 'authorization_or_identity'
                if error:
                    values = _scan_failed(run, dict(run.diagnostics or {}, stage=stage, code=error))
                else:
                    row = run.with_env(ui.env).sudo()
                    if run.state == 'queued' or stage == 'evaluate':
                        # The locked run fences takeovers. REPEATABLE READ cannot
                        # see later lease commits, so join before checking the pulse.
                        with heartbeat or nullcontext() as pulse:
                            values = ui._patrol_scan_local(row)
                        renewed = pulse() if pulse else None
                        if renewed is False:
                            raise LeaseLost
                        deadline = renewed or deadline
                    else:
                        values = ui._patrol_scan_values(row, result)
                    # A successful local step may not otherwise touch diagnostics.
                    if 'diagnostics' not in values and (run.diagnostics or {}).get('db_deferrals'):
                        values['diagnostics'] = None
                return _save_scan(run, deadline, values)
        except LeaseLost:
            return dict(code='lease_lost')

    def _patrol_defer_scan(self, claim, revision):
        """Recover in a fresh transaction. A committed result or takeover wins."""
        try:
            # Preparation can fail before it returns a snapshot. In that
            # case _patrol_lease still matches the slot revision and token.
            run, deadline = self._patrol_lock_scan(claim)
            if revision is not None and run.revision != revision:
                raise LeaseLost
            diagnostics = dict(run.diagnostics or {})
            count = diagnostics.get('db_deferrals', 0) + 1
            diagnostics.update(db_deferrals=count, stage=(run.checkpoint or {}).get('stage'))
            if count >= 3:
                diagnostics.update(code='db_conflict_exhausted')
                values = _scan_failed(run, diagnostics)
            else:
                values = dict(diagnostics=diagnostics, next_retry_at=fields.Datetime.now() + timedelta(seconds=30))
            return _save_scan(run, deadline, values)
        except LeaseLost:
            return dict(code='lease_lost')

    def _patrol_advance(self, kind: str, record_id: int, token: str) -> dict:
        try:
            row, deadline = self._patrol_lease(kind, record_id, token)
            run = row if kind == 'run' else row.run_id
            if kind == 'line' and (run.state != 'complete' or run.mode == 'preview' or run.company_id != row.company_id):
                raise LeaseLost
            role, method = STAGES[kind][row.state]
            revision = row.revision
            with self.env.cr.savepoint():
                try:
                    ui = self._patrol_actor(run, row.approved_by if role == 'publish' else run.actor_id)
                except (AccessError, ValidationError):
                    result = dict(code='authorization_or_identity')
                    if kind == 'run':
                        row._set(dict(state='incomplete', finished_at=fields.Datetime.now(), diagnostics=result,
                                      checkpoint=None, next_retry_at=False))
                    elif row.state in ('preparing', 'ready', 'reserved'):
                        result = self._patrol_retry_before_generation(row, result['code'])
                    else:
                        if role == 'publish':
                            row._set(dict(state='unknown', recovery_hold=True))
                            result.update(state=row.state, publication_id=row.publication_id.id)
                        # Never discard an in-flight publication or release its exclusion.
                        row._set(dict(reasons=[result['code']], next_retry_at=fields.Datetime.now() + LEASE))
                else:
                    # Only the protected record is elevated. The hook runs as
                    # the actual operator, with an isolated company/shop context.
                    # Persist each history page before the first allocation.
                    result = ui._patrol_backfill_step() if method == '_patrol_reserve' else None
                    if result is None:
                        result = getattr(ui, method)(row.with_env(ui.env).sudo())
                # No dispatch lock across a platform call. A concurrent
                # replacement causes a serialization failure at this fence.
                row._lock()
                pulse = self.env.context.get('_patrol_deadline')
                if pulse:
                    deadline = pulse() or deadline
                if row.lease_id != token or deadline <= fields.Datetime.now():
                    raise LeaseLost
                row._set(dict(lease_id=False, lease_until=False, revision=max(revision + 1, row.revision)))
                return result if isinstance(result, dict) else dict(state=row.state, result=result)
        except LeaseLost:
            return dict(code='lease_lost')
