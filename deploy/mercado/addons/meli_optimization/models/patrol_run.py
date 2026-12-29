"""A scan has one fixed read window. Its downstream lines can outlive it."""
from odoo import fields, models

from .optimization import ExactJson, PREFIX


POLICY = PREFIX + 'patrol.policy'
RUN = PREFIX + 'patrol.run'
LINE = PREFIX + 'patrol.line'
ACTIVE_LINES = ('preparing', 'ready', 'reserved', 'generating', 'review', 'approved', 'publishing', 'unknown')
IDENTITY = ('site', 'seller_id', 'marketplace_seller_id', 'logistic_type')


class PatrolRun(models.Model):
    _name = RUN
    _inherit = PREFIX + 'protected'
    _description = 'Shop image patrol scan'
    _internal_only = True
    _order = 'id desc'

    policy_id = fields.Many2one(POLICY, ondelete='restrict', index=True)
    policy_revision = fields.Integer()
    criteria = ExactJson(required=True)
    actor_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    requested_by = fields.Many2one('res.users', required=True, ondelete='restrict')
    shop_id = fields.Many2one('meli.independent.store', required=True, ondelete='restrict', index=True)
    site = fields.Char(required=True)
    seller_id = fields.Char(required=True)
    marketplace_seller_id = fields.Char(required=True)
    logistic_type = fields.Char(required=True)
    mode = fields.Selection([(s, s) for s in ('scheduled', 'manual', 'preview')], required=True)
    business_date = fields.Date(required=True)
    request_key = fields.Char()
    request_hash = fields.Char()
    state = fields.Selection([(s, s) for s in ('queued', 'scanning', 'complete', 'incomplete')],
                             required=True, default='queued', index=True)
    revision = fields.Integer(default=1, required=True)
    # The scan worker sets T at first read, never at queue time.
    started_at = fields.Datetime()
    finished_at = fields.Datetime()
    checkpoint = ExactJson()
    counts = ExactJson()
    diagnostics = ExactJson()
    lease_id = fields.Char()
    lease_until = fields.Datetime()
    retry_count = fields.Integer()
    next_retry_at = fields.Datetime()
    line_ids = fields.One2many(LINE, 'run_id')

    _daily = models.UniqueIndex("(policy_id, business_date) WHERE mode = 'scheduled'", '当天已调度巡检')
    _one_request = models.Constraint('UNIQUE(company_id, request_key)', '重复的巡检请求')
    _one_scan = models.UniqueIndex("(policy_id) WHERE state IN ('queued', 'scanning') AND mode != 'preview'",
                                   '巡检仍在采集')

    def init(self):
        # A heartbeat must not update the business row under the advancing
        # transaction's REPEATABLE READ snapshot. Reuse one slot per record.
        self.env.cr.execute("""
            CREATE TABLE IF NOT EXISTS meli_optimization_patrol_lease (
                kind text NOT NULL, record_id integer NOT NULL,
                shop_id integer NOT NULL, role text NOT NULL,
                turn bigserial NOT NULL, token text NOT NULL,
                stage text NOT NULL, revision integer NOT NULL,
                renewed_until timestamp,
                PRIMARY KEY (kind, record_id)
            );
            CREATE INDEX IF NOT EXISTS meli_optimization_patrol_lease_turn
                ON meli_optimization_patrol_lease (turn DESC)
        """)


class PatrolLine(models.Model):
    _name = LINE
    _inherit = PREFIX + 'protected'
    _description = 'Shop image patrol variant'
    _internal_only = True

    run_id = fields.Many2one(RUN, required=True, ondelete='restrict', index=True)
    shop_id = fields.Many2one(related='run_id.shop_id', store=True, index=True)
    item_id = fields.Char(required=True)
    parent_id = fields.Char()
    # Use a reserved key for a listing-level diagnostic with no verified group.
    variant_key = fields.Char(required=True)
    variant_identity = fields.Char()
    signature = fields.Char()
    members = ExactJson()
    site_members = ExactJson()
    sku_qty = ExactJson()
    orders = fields.Integer()
    last_verified_at = fields.Datetime()
    decision = ExactJson()
    reasons = ExactJson()
    case_id = fields.Many2one(PREFIX + 'case', ondelete='restrict')
    snapshot_id = fields.Many2one(PREFIX + 'snapshot', ondelete='restrict')
    revision = fields.Integer(required=True, default=1)
    attempt = fields.Integer()
    state = fields.Char(required=True, default='pending', index=True)
    retry_count = fields.Integer()
    next_retry_at = fields.Datetime()
    lease_id = fields.Char()
    lease_until = fields.Datetime()
    # Keep order page evidence private, outside the operator-visible decision.
    redo_checkpoint = ExactJson()
    manifest_revision = fields.Integer()
    manifest = ExactJson()
    approved_at = fields.Datetime()
    approved_by = fields.Many2one('res.users', ondelete='restrict')
    proposal_id = fields.Many2one(PREFIX + 'proposal', ondelete='restrict', index=True)
    confirmation_id = fields.Many2one(PREFIX + 'confirmation', ondelete='restrict')
    publication_id = fields.Many2one(PREFIX + 'image.publication', ondelete='restrict')

    _one_variant = models.Constraint('UNIQUE(run_id, item_id, variant_key)', '本轮已记录该图片变体')
    _one_active = models.UniqueIndex(
        f"(company_id, shop_id, item_id, variant_key) WHERE state IN {ACTIVE_LINES}",
        '该图片变体已有巡检任务')
