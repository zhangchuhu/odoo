"""Versioned, company-local observations. Image reads run outside the transaction."""
from datetime import datetime

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import SQL

from ..domain import replica_styling as rules
from ..domain.visual_ranking import metric_bounds
from .optimization import ExactJson, PREFIX
from .garment_generation import _targets


EVIDENCE = PREFIX + 'styling.evidence'


def enabled(env, key):
    return env['ir.config_parameter'].sudo().get_param('meli_optimization.styling_' + key, '0') == '1'


def analysis_companies(env):
    if not enabled(env, 'analysis_enabled'):
        return []
    value = env['ir.config_parameter'].sudo().get_param('meli_optimization.styling_analysis_company_ids', '')
    ids = [v.strip() for v in value.split(',')]
    return sorted({int(v) for v in ids}) if all(v.isdecimal() and len(v) <= 9 for v in ids) else []


def daily_limit(env):
    value = env['ir.config_parameter'].sudo().get_param('meli_optimization.styling_daily_limit', '50')
    return int(value) if value.isdecimal() and len(value) <= 9 else 0


class StylingBudget(models.Model):
    _name = PREFIX + 'styling.budget'
    _inherit = PREFIX + 'protected'
    _description = 'Daily gallery observation budget by company'
    _internal_only = True

    day = fields.Date(required=True)
    consumed = fields.Integer(required=True)
    _daily = models.Constraint('UNIQUE(company_id, day)', '相同公司每天只有一份图库预算')

    def _reserve(self, day):
        cap = daily_limit(self.env)
        if not cap:
            return False
        # Serialize the cap check and debit in the same transaction as the lease.
        self.env.cr.execute("""
            INSERT INTO meli_optimization_styling_budget (company_id, day, consumed)
            VALUES (%s, %s, 1)
            ON CONFLICT (company_id, day) DO UPDATE
               SET consumed=meli_optimization_styling_budget.consumed+1
             WHERE meli_optimization_styling_budget.consumed < %s
            RETURNING consumed
        """, [self.env.company.id, day, cap])
        reserved = bool(self.env.cr.fetchone())
        self.invalidate_model(['consumed'])
        return reserved


class StylingLease(models.AbstractModel):
    _name = PREFIX + 'styling.lease'
    _inherit = PREFIX + 'protected'
    _description = 'Internal styling work lease'
    _internal_only = True

    lease_epoch = fields.Integer(default=0)
    worker_id = fields.Many2one('res.users', ondelete='restrict')
    lease_token = fields.Char()
    lease_until = fields.Datetime()
    next_at = fields.Datetime(index=True)
    failures = fields.Integer(default=0)
    diagnostic = fields.Char()

    def _try_lock(self):
        self.ensure_one()
        self.env.cr.execute(SQL('SELECT id FROM %s WHERE id=%s FOR UPDATE SKIP LOCKED',
                                SQL.identifier(self._table), self.id))
        locked = bool(self.env.cr.fetchone())
        if locked:
            self.invalidate_recordset()
        return locked


class StylingEvidence(models.Model):
    _name = EVIDENCE
    _inherit = PREFIX + 'styling.lease'
    _description = 'Outfit observations for complete product galleries'
    _internal_only = True

    library_id = fields.Many2one(PREFIX + 'library', required=True, ondelete='restrict', index=True)
    result_hash = fields.Char(required=True)
    version = fields.Integer(default=1, required=True)
    state = fields.Selection([(s, s) for s in ('queued', 'reading', 'ready', 'failed', 'stale')],
                             default='queued', required=True, index=True)
    category = fields.Char(index=True)
    observations = ExactJson()
    started_at = fields.Datetime(index=True)
    _unique = models.Constraint('UNIQUE(company_id,library_id,result_hash,version)', '图组观察已存在')
    _pool = models.Index('(company_id, category, state, version)')

    def _current(self):
        lib = self.library_id
        return (not lib.collection_archived and not lib.case_id.collection_archived
                and lib.gallery_state == 'complete' and lib.company_id == self.company_id
                and lib.case_id.company_id == self.company_id and lib.result_hash == self.result_hash)

    def _images(self):
        lib = self.library_id
        images = lib.payload.get('images', [])
        if not self._current() or not 1 <= len(images) <= 100:
            raise ValidationError('图组不完整或已变更')
        return [dict(id=str(t['artifact_id']), digest=t['digest']) for t in _targets(lib, list(range(len(images))))]

    @api.model
    def _cron_styling_backfill(self, limit=25):
        if not enabled(self.env, 'analysis_enabled') or enabled(self.env, 'paused'):
            return 0
        # The anti-join is also a durable cursor. Interrupted batches discover the same missing rows.
        self.env[PREFIX + 'library'].flush_model(['gallery_state', 'collection_archived', 'result_hash'])
        self.env[PREFIX + 'case'].flush_model(['collection_archived'])
        self.flush_model()
        total = 0
        for company in self.env['res.company'].browse(analysis_companies(self.env)).exists():
            self.env.cr.execute("""
                SELECT l.id,l.result_hash FROM meli_optimization_library l
                JOIN meli_optimization_case c ON c.id=l.case_id AND c.company_id=l.company_id
                WHERE l.company_id=%s AND l.gallery_state='complete'
                  AND l.collection_archived IS NOT TRUE AND c.collection_archived IS NOT TRUE
                  AND NOT EXISTS (SELECT 1 FROM meli_optimization_styling_evidence e
                    WHERE e.library_id=l.id AND e.result_hash=l.result_hash AND e.version=1)
                ORDER BY l.id LIMIT %s
            """, [company.id, limit])
            for lid, digest in self.env.cr.fetchall():
                self._append(dict(company_id=company.id, library_id=lid, result_hash=digest))
                total += 1
        return total

    def _coverage(self):
        company = self.env.company.id
        self.flush_model()
        self.env.cr.execute("""
            SELECT COALESCE(e.state, 'missing'), count(*) FROM meli_optimization_library l
            JOIN meli_optimization_case c ON c.id=l.case_id AND c.company_id=l.company_id
            LEFT JOIN meli_optimization_styling_evidence e ON e.library_id=l.id
              AND e.company_id=l.company_id AND e.result_hash=l.result_hash AND e.version=1
            WHERE l.company_id=%s AND l.gallery_state='complete'
              AND l.collection_archived IS NOT TRUE AND c.collection_archived IS NOT TRUE
            GROUP BY 1
        """, [company])
        counts = dict(self.env.cr.fetchall())
        used = self.env[PREFIX + 'styling.budget'].sudo().search([
            ('company_id', '=', company), ('day', '=', fields.Date.today())], limit=1)
        return dict(total=sum(counts.values()), ready=counts.get('ready', 0), failed=counts.get('failed', 0),
                    consumed=used.consumed or 0, limit=daily_limit(self.env), paused=enabled(self.env, 'paused'))

    def _examples(self, plan, product):
        if product.get('category') in (None, 'unknown') or plan.company_id.id not in analysis_companies(self.env):
            return []
        ui = self.env[PREFIX + 'case']
        library = self.env[PREFIX + 'library'].browse(plan.payload['library_id'])
        rows = self.sudo().search([('company_id', '=', plan.company_id.id), ('state', '=', 'ready'),
                                  ('version', '=', 1), ('category', '=', product['category'])])
        if not rows:
            return []
        visible = set(ui._visible_library_entries([('case_id', 'in', rows.library_id.case_id.ids),
                                                  ('company_id', '=', plan.company_id.id)]).ids)
        examples = []
        for record in rows:
            lib = record.library_id
            if (lib.id not in visible or lib.id == library.id or not record._current()
                    or lib.case_id.shop_id and lib.case_id.shop_id != plan.case_id.shop_id):
                continue
            group = ui._patrol_group(lib)
            if not group:
                continue
            candidate = lib.payload.get('research_candidate') or {}
            metrics = metric_bounds(candidate)
            try:
                age = (fields.Date.today() - datetime.fromisoformat(candidate.get('listed_at')).date()).days
            except (TypeError, ValueError):
                age = None
            examples.append(dict(id=lib.id, source=group['group_key'], platform=group['source_platform'],
                                 digests=[i['sha256'] for i in lib.payload['images']], observations=record.observations,
                                 sales=metrics.get('sold_lower_bound'), rating=metrics.get('rating'),
                                 reviews=metrics.get('review_lower_bound'), age_days=age))
        return rules.top_groups(dict(product, source=(ui._patrol_group(library) or {}).get('group_key'),
                                     digests=list(plan.payload['target_digests'].values())), examples)
