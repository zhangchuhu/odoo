"""Frozen screening results and a historical backfill based on saved evidence."""

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from ..domain.storefront_links import screening_storefront_url
from .optimization import ExactJson, PREFIX
from .screening import result_counts, result_line


class ScreeningLine(models.Model):
    _name = PREFIX + 'screening.line'
    _inherit = PREFIX + 'protected'
    _description = 'Immutable screening result line'
    _internal_only = True

    screening_id = fields.Many2one(PREFIX + 'screening', required=True, ondelete='restrict', index=True)
    line_key = fields.Char(required=True)
    item_id = fields.Char(required=True)
    variant_label = fields.Char()
    variant_ids = ExactJson(required=True)
    stock = fields.Integer()
    stock_known = fields.Boolean()
    disposition = fields.Selection([
        ('created', 'Created'), ('existing', 'Existing'), ('unresolved', 'Unresolved'),
    ], required=True)
    case_id = fields.Many2one(PREFIX + 'case', ondelete='restrict')

    _identity = models.Constraint('UNIQUE(screening_id, line_key)', 'Screening result line already exists')


class ScreeningResults(models.Model):
    _inherit = PREFIX + 'screening'

    result_list_state = fields.Selection([('saved', 'Saved'), ('backfilled', 'Backfilled')])

    def _save_result_list(self, lines, state):
        self.ensure_one()
        if lines:
            self.env[PREFIX + 'screening.line'].sudo()._append([
                dict(line, screening_id=self.id, company_id=self.company_id.id) for line in lines
            ])
        self._set({'result_list_state': state})

    def _result_diagnostics(self):
        self.ensure_one()
        return [entry for entry in (self.outcome or {}).get('unknown', [])
                if entry.get('reason') != 'variant_already_exists']


class ScreeningResultWorkbench(models.Model):
    _inherit = PREFIX + 'case'

    def _screening_row_display(self, line, payload, display):
        info = dict(first_image=False, listing_price={}, weekly_sales={},
                    storefront_url=screening_storefront_url(line.item_id))
        if not display or (payload.get('item_id') or payload.get('id')) != line.item_id:
            return info
        info['listing_price'] = display['prices']['listing']
        variant = payload.get('variant_scope') or {}
        exact_variant = sorted(variant.get('variant_ids') or []) == line.variant_ids
        site_ids = variant.get('site_variant_ids') or [] if exact_variant else []
        info['storefront_url'] = screening_storefront_url(line.item_id, payload, site_ids)
        if not exact_variant:
            return info
        images = display['source_images']
        pictures = payload.get('pictures') or []
        first_picture = pictures[0] if pictures and isinstance(pictures[0], dict) else {}
        url = first_picture.get('secure_url') or payload.get('thumbnail') or payload.get('image_url')
        info['first_image'] = images[0] if images else {'url': url} if url else False
        metrics = display['metrics']
        info['weekly_sales'] = {key: metrics[key] for key in
                                ('units', 'days_read', 'unassigned', 'sales_scope', 'start', 'end') if key in metrics}
        return info

    @api.model
    def workbench_screening_results(self, batch_id, query='', disposition='', page=0):
        self._authorize('worker')
        if type(batch_id) is not int or batch_id < 1 or type(page) is not int or page < 0:
            raise ValidationError('Invalid screening list request')
        if not isinstance(query, str) or disposition not in ('', 'created', 'existing', 'exact', 'unresolved'):
            raise ValidationError('Invalid screening list filter')
        batch = self.env[PREFIX + 'batch'].browse(batch_id).exists()
        if not batch or batch.company_id != self.env.company:
            raise AccessError('批次不存在或无权访问')
        batch._authorize('worker')
        screen = self.env[PREFIX + 'screening'].search([
            ('batch_id', '=', batch.id), ('company_id', '=', batch.company_id.id),
        ], limit=2)
        if not screen:
            return False
        screen.ensure_one()
        shop = screen.shop_id
        self._check_wb_owner(shop.id)
        shop.check_access('read')
        if shop.company_id != batch.company_id:
            raise AccessError('筛选批次的店铺归属不一致')

        line_model = self.env[PREFIX + 'screening.line'].sudo()
        base = [('screening_id', '=', screen.id), ('company_id', '=', batch.company_id.id)]
        domain = list(base)
        if query.strip():
            domain.append(('item_id', 'ilike', query.strip()[:80]))
        if disposition:
            # Preserve the original combined 'existing' filter for older callers.
            choices = {'existing': ['existing', 'unresolved'], 'exact': ['existing']}
            domain.append(('disposition', 'in', choices.get(disposition, [disposition])))
        page_size = 20
        lines = line_model.search(domain, order='id', offset=page * page_size, limit=page_size)

        # Resolve links with the current user's record rules, never from the elevated list read.
        visible_cases = self.search([
            ('id', 'in', lines.mapped('case_id').ids), ('company_id', '=', batch.company_id.id),
            ('shop_id', '=', shop.id), ('collection', '=', False),
        ])
        visible_ids = set(visible_cases.ids)
        snapshots = self._latest_snapshots_by_case(visible_cases)
        requested = {(line.case_id.id, line.item_id) for line in lines}
        payloads = {}
        for cid, snapshot in snapshots.items():
            payload = snapshot.payload
            if not isinstance(payload, dict):
                continue
            item = payload.get('item_id') or payload.get('id')
            if isinstance(item, str) and (cid, item) in requested:
                payloads[cid] = payload
        display = self._page_display(visible_cases.browse(list(payloads)), payloads, include_stock=False)
        diagnostics = screen._result_diagnostics()
        return {
            'batch_id': batch.id, 'batch_name': batch.name, 'shop_id': shop.id,
            'criteria': screen.criteria, 'observed_at': (screen.outcome or {}).get('observed_at'),
            'available': bool(screen.result_list_state), 'historical': screen.result_list_state == 'backfilled',
            'evaluated': (screen.outcome or {}).get('evaluated'),
            'counts': result_counts(line_model.search(base).mapped('disposition'), len(diagnostics)),
            'rows': [{
                'id': line.id, 'item_id': line.item_id, 'variant': line.variant_label or '',
                'stock': line.stock if line.stock_known else None, 'disposition': line.disposition,
                'case_id': line.case_id.id if line.case_id.id in visible_ids else False,
                **self._screening_row_display(line, payloads.get(line.case_id.id), display.get(line.case_id.id)),
            } for line in lines],
            'diagnostics': [{key: entry.get(key) for key in ('item_id', 'reason', 'detail')} for entry in diagnostics],
            'total': line_model.search_count(domain), 'page': page, 'page_size': page_size,
        }

    @api.model
    def _backfill_screening_results(self, batch_id, *, apply=False):
        """Preview the backfill or persist it as a local administrator."""
        if not self.env.su:
            raise AccessError('Screening result backfill requires local administration')
        screen = self.env[PREFIX + 'screening'].search([('batch_id', '=', batch_id)], limit=2)
        screen.ensure_one()
        screen._lock()
        outcome = screen.outcome or {}
        if outcome.get('batch_id') != batch_id or not isinstance(outcome.get('case_ids'), list):
            raise ValidationError('Completed screening outcome required')
        diagnostics = screen._result_diagnostics()
        if screen.result_list_state:
            lines = self.env[PREFIX + 'screening.line'].search([('screening_id', '=', screen.id)])
            return result_counts(lines.mapped('disposition'), len(diagnostics))

        rows = []
        for case_id in outcome['case_ids']:
            case = self.browse(case_id).exists()
            if not case or case.batch_id != screen.batch_id or case.shop_id != screen.shop_id or case.company_id != screen.company_id:
                raise ValidationError('Historical case scope does not match screening')
            snapshots = self.env[PREFIX + 'snapshot'].search([('case_id', '=', case.id)], order='id')
            evidence = snapshots.filtered(lambda snapshot: snapshot.payload.get('screening_id') == screen.id
                                          and snapshot.payload.get('screening_digest') == screen.digest)
            if not evidence:
                raise ValidationError('Original screening snapshot is missing')
            payload = evidence[0].payload
            rows.append(result_line(payload['item_id'], payload.get('variant_scope'),
                                    payload.get('available_quantity'), 'created', case.id))

        for position, entry in enumerate(outcome.get('unknown', [])):
            if entry.get('reason') == 'variant_already_exists':
                # Older outcomes captured only a label. It cannot identify the historic SKU membership.
                variant = {'label': entry['detail'], 'variant_ids': []}
                rows.append(result_line(entry['item_id'], variant, None, 'unresolved',
                                        historical_position=position))
        if apply:
            screen._save_result_list(rows, 'backfilled')
        return result_counts([row['disposition'] for row in rows], len(diagnostics))
