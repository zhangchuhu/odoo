"""Claim one checkpoint. Hooks persist their own business changes, never commit."""
from datetime import datetime, timedelta
from uuid import uuid4

from odoo import fields, models, SUPERUSER_ID
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import SQL

from .optimization import PREFIX
from .patrol_policy import _identity, _utc
from .patrol_run import LINE, RUN


LEASE = timedelta(seconds=300)
MODELS = {'run': RUN, 'line': LINE}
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
