"""Shipping plan (Full inbound) persistence models and the workbench facade.

These are editable business records (unlike the immutable ``meli.optimization.*``
audit chain), so they live under a separate ``meli.shipping.`` prefix and use
plain ``models.Model``. The SPA-facing operations hang on ``meli.optimization.case``
for the same ``_authorize``/store-ownership contract as the rest of the workbench.
"""
import base64
import json
import os

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from odoo.addons.meli_bff import service as bff_service
from odoo.addons.meli_optimization.domain import label_pdf
from odoo.addons.meli_optimization.domain import shipment_plan_push


class ShippingPlan(models.Model):
    _name = 'meli.shipping.plan'
    _description = 'Mercado Libre shipping plan (inbound)'
    _order = 'id desc'

    name = fields.Char(required=True, index=True)
    plan_name = fields.Char(required=True)
    shipping_date = fields.Date(required=True, default=fields.Date.context_today)
    note = fields.Text()
    store_id = fields.Many2one('meli.independent.store', required=True, ondelete='restrict', index=True)
    state = fields.Selection([('draft', '草稿'), ('pushed', '已推送')], required=True, default='draft')
    process_id = fields.Char()
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company, index=True)

    @api.model_create_multi
    def create(self, vals_list):
        now = fields.Datetime.now().strftime('%Y%m%d%H%M%S')
        for vals in vals_list:
            vals['name'] = now
        return super().create(vals_list)


class ShippingPlanLine(models.Model):
    _name = 'meli.shipping.plan.line'
    _description = 'Mercado Libre shipping plan line'
    _order = 'write_date desc, id desc'

    plan_id = fields.Many2one('meli.shipping.plan', required=True, ondelete='cascade', index=True)
    user_product_id = fields.Char()
    inventory_id = fields.Char()
    seller_sku = fields.Char(required=True, index=True)
    spec = fields.Char()
    item_id = fields.Char()
    title = fields.Char()
    image_url = fields.Char()
    price = fields.Float()
    quantity = fields.Integer(required=True, default=1)
    site_id = fields.Char()

    @api.constrains('quantity')
    def _check_quantity(self):
        for line in self:
            if line.quantity < 1:
                raise ValidationError('数量必须大于等于 1')


class ShippingPlanWorkbench(models.Model):
    _inherit = 'meli.optimization.case'

    @api.model
    def workbench_shipping_plan_list(self, shop_id, offset=0, limit=50, query='', status='', shipping_date=''):
        self._authorize('worker')
        store = self._shipping_store(shop_id)
        limit = max(1, min(50, int(limit)))
        offset = max(0, int(offset))
        domain = [('store_id', '=', store.id)]
        query = str(query or '').strip()
        if query:
            domain.append(('plan_name', 'ilike', query))
        status = str(status or '').strip()
        if status in ('draft', 'pushed'):
            domain.append(('state', '=', status))
        shipping_date = str(shipping_date or '').strip()
        if shipping_date:
            try:
                domain.append(('shipping_date', '=', fields.Date.to_date(shipping_date)))
            except (TypeError, ValueError):
                pass
        plans = self.env['meli.shipping.plan'].search(domain, order='id desc')
        total = len(plans)
        rows = []
        for plan in plans[offset:offset + limit]:
            lines = self.env['meli.shipping.plan.line'].search([('plan_id', '=', plan.id)])
            rows.append({
                'id': plan.id, 'name': plan.name, 'plan_name': plan.plan_name,
                'state': plan.state,
                'process_id': plan.process_id or '',
                'shipping_date': fields.Date.to_string(plan.shipping_date) if plan.shipping_date else '',
                'note': plan.note or '',
                'line_count': len(lines),
                'total_quantity': sum(l.quantity for l in lines),
                'created_at': fields.Datetime.to_string(plan.create_date),
            })
        return {'success': True, 'rows': rows, 'total': total, 'offset': offset, 'limit': limit}

    @api.model
    def workbench_shipping_plan_create(self, shop_id, plan_name, shipping_date, note='', name=''):
        self._authorize('worker')
        store = self._shipping_store(shop_id)
        plan_name = str(plan_name or '').strip()
        if not plan_name:
            raise ValidationError('请填写计划名称')
        try:
            shipping_date = fields.Date.to_date(shipping_date)
        except (TypeError, ValueError):
            raise ValidationError('发货时间格式不正确') from None
        if not shipping_date:
            raise ValidationError('请选择发货时间')
        code = str(name or '').strip()
        if not (code.isdigit() and len(code) == 14):
            code = fields.Datetime.now().strftime('%Y%m%d%H%M%S')
        plan = self.env['meli.shipping.plan'].create({
            'store_id': store.id, 'company_id': store.company_id.id,
            'name': code,
            'plan_name': plan_name, 'shipping_date': shipping_date,
            'note': str(note or ''),
        })
        return self.workbench_shipping_plan_detail(plan.id)

    @api.model
    def workbench_shipping_plan_detail(self, plan_id):
        plan = self._shipping_plan(plan_id)
        lines = self.env['meli.shipping.plan.line'].search(
            [('plan_id', '=', plan.id)], order='id asc')
        return {'id': plan.id, 'name': plan.name, 'plan_name': plan.plan_name,
                'shipping_date': fields.Date.to_string(plan.shipping_date) if plan.shipping_date else '',
                'note': plan.note or '', 'state': plan.state,
                'process_id': plan.process_id or '', 'store_id': plan.store_id.id,
                'store_name': plan.store_id.name,
                'rows': [self._shipping_line_row(l) for l in lines]}

    @api.model
    def workbench_shipping_plan_delete(self, plan_id):
        plan = self._shipping_plan(plan_id, edit=True)
        if plan.state == 'pushed':
            raise ValidationError('已推送的发货计划不能删除')
        plan.unlink()
        return {'success': True}

    @api.model
    def workbench_shipping_plan_scan(self, plan_id, inventory_code):
        plan = self._shipping_plan(plan_id)
        inventory_code = str(inventory_code or '').strip()
        if not inventory_code:
            raise ValidationError('请先输入/扫描 ML代码')
        info = self._shipping_resolve_inventory(plan.store_id, inventory_code)
        return {'success': True, 'line': {
            'inventory_id': inventory_code,
            'seller_sku': info.get('seller_sku') or inventory_code,
            'user_product_id': info.get('user_product_id') or '',
            'item_id': info.get('item_id') or '',
            'title': info.get('title') or '',
            'image_url': info.get('image_url') or '',
            'price': info.get('price'),
            'site_id': info.get('site_id') or '',
            'spec': info.get('spec') or '',
            'quantity': 1,
        }}

    @api.model
    def workbench_shipping_plan_save(self, plan_id, items):
        plan = self._shipping_plan(plan_id, edit=True)
        if plan.state == 'pushed':
            raise ValidationError('已推送的发货计划不能修改明细')
        line_model = self.env['meli.shipping.plan.line']
        line_model.search([('plan_id', '=', plan.id)]).unlink()
        for item in (items if isinstance(items, list) else []):
            if not isinstance(item, dict):
                continue
            inventory_id = str(item.get('inventory_id') or '').strip()
            seller_sku = str(item.get('seller_sku') or '').strip() or inventory_id
            if not inventory_id and not seller_sku:
                continue
            try:
                quantity = int(item.get('quantity') or 0)
                if quantity < 1:
                    raise ValueError()
            except (TypeError, ValueError):
                continue
            line_model.create({
                'plan_id': plan.id,
                'inventory_id': inventory_id,
                'seller_sku': seller_sku,
                'user_product_id': str(item.get('user_product_id') or ''),
                'item_id': str(item.get('item_id') or ''),
                'title': str(item.get('title') or ''),
                'image_url': str(item.get('image_url') or ''),
                'price': item.get('price'),
                'site_id': str(item.get('site_id') or ''),
                'spec': str(item.get('spec') or ''),
                'quantity': quantity,
            })
        return {'success': True, 'detail': self.workbench_shipping_plan_detail(plan.id)}

    @api.model
    def workbench_shipping_plan_push(self, plan_id):
        plan = self._shipping_plan(plan_id, edit=True)
        if plan.state == 'pushed':
            raise ValidationError('该发货计划已推送，不能重复推送')
        lines = self.env['meli.shipping.plan.line'].search([('plan_id', '=', plan.id)])
        if not lines:
            raise ValidationError('发货计划没有商品明细，无法推送')
        units = []
        for line in lines:
            inventory_id = str(line.inventory_id or '').strip()
            if not inventory_id:
                raise ValidationError('存在缺少 ML代码 的商品明细，无法推送')
            units.append({'id': inventory_id, 'shipmentUnits': line.quantity})
        supabase_url, service_role_key = self._shipping_frontend_config()
        seller_id = str(plan.store_id.seller_id or '')
        try:
            result = shipment_plan_push.push_shipment_plan(
                supabase_url, service_role_key, seller_id, units)
        except shipment_plan_push.ShipmentPushError as exc:
            raise UserError(str(exc)) from None
        process_id = str(result.get('inbound_id') or result.get('plan_id') or '')
        plan.write({'state': 'pushed', 'process_id': process_id})
        return {'success': True, 'process_id': process_id,
                'detail': self.workbench_shipping_plan_detail(plan.id)}

    def _shipping_parse_label_items(self, items):
        """Parse ``[{inventory_id, quantity}, ...]`` into (inventory_ids, quantities).

        Duplicate inventories are collapsed to a single entry; quantities below
        1 are clamped to 1.
        """
        quantities = {}
        inventory_ids = []
        for item in (items if isinstance(items, list) else []):
            if not isinstance(item, dict):
                continue
            inventory_id = str(item.get('inventory_id') or '').strip()
            if not inventory_id or inventory_id in quantities:
                continue
            try:
                quantity = int(item.get('quantity') or 0)
            except (TypeError, ValueError):
                quantity = 0
            quantities[inventory_id] = quantity if quantity > 0 else 1
            inventory_ids.append(inventory_id)
        if not inventory_ids:
            raise ValidationError('请选择要打印标签的商品')
        return inventory_ids, quantities

    def _shipping_download_labels_pdf(self, plan, inbound_id, inventory_ids):
        """Download the inbound label PDF for ``inventory_ids`` (raw bytes)."""
        inbound_id = str(inbound_id or '').strip()
        if not inbound_id:
            raise ValidationError('请填写物流ID')
        supabase_url, service_role_key = self._shipping_frontend_config()
        seller_id = str(plan.store_id.seller_id or '')
        try:
            cookie = shipment_plan_push.get_cookie_from_supabase(
                supabase_url, service_role_key, seller_id)
            csrf_token = shipment_plan_push.get_csrf_token_from_cookie(cookie)
            return shipment_plan_push.download_inbound_labels(
                cookie, csrf_token, inbound_id, inventory_ids)
        except shipment_plan_push.ShipmentPushError as exc:
            raise UserError(str(exc)) from None

    @api.model
    def workbench_shipping_plan_labels(self, plan_id, items, inbound_id):
        """Download and crop the inbound product labels for the selected items.

        ``items`` is ``[{inventory_id, quantity}, ...]`` and ``inbound_id`` is
        the (possibly manually entered) logistics/inbound id from the dialog.
        Returns one cropped PNG per inventory plus its print quantity.
        """
        plan = self._shipping_plan(plan_id)
        inventory_ids, quantities = self._shipping_parse_label_items(items)
        pdf_bytes = self._shipping_download_labels_pdf(plan, inbound_id, inventory_ids)
        try:
            cropped = label_pdf.crop_labels_from_pdf(pdf_bytes)
        except ImportError as exc:
            raise UserError('打印商品标签需要安装 PyMuPDF，请联系管理员。') from exc

        labels = []
        for index, inventory_id in enumerate(inventory_ids):
            data = cropped[index] if index < len(cropped) else {}
            # The PDF label order may differ from the request order, so trust
            # the ML code printed inside each cropped label when mapping the
            # print quantity instead of relying on positional alignment.
            code = data.get('inventory_id') or inventory_id
            labels.append({
                'inventory_id': code,
                'quantity': quantities.get(code, 1),
                'png_b64': data.get('png_b64') or '',
                'width_mm': data.get('width_mm') or 0,
                'height_mm': data.get('height_mm') or 0,
            })
        return {'success': True, 'labels': labels}

    @api.model
    def workbench_shipping_plan_labels_word(self, plan_id, items, inbound_id):
        """Download the labels and export them as an A4 Word document.

        Mirrors the standalone ``pdf_labels_to_word.py`` tooling: labels are
        cropped along their black border and laid out 3-per-row at their real
        physical size, repeated by each item's quantity.
        """
        plan = self._shipping_plan(plan_id)
        inventory_ids, quantities = self._shipping_parse_label_items(items)
        pdf_bytes = self._shipping_download_labels_pdf(plan, inbound_id, inventory_ids)
        try:
            docx_bytes = label_pdf.build_labels_docx(pdf_bytes, quantities)
        except ImportError as exc:
            raise UserError('导出商品标签需要安装 PyMuPDF 和 python-docx，请联系管理员。') from exc
        filename = 'Etiquetas_%s.docx' % inbound_id
        return {
            'success': True,
            'filename': filename,
            'docx_b64': base64.b64encode(docx_bytes).decode('ascii'),
        }

    def _shipping_frontend_config(self):
        """Supabase cookie store credentials, overridable via system parameters."""
        params = self.env['ir.config_parameter'].sudo()
        supabase_url = (params.get_param('meli_frontend.supabase_url')
                        or os.environ.get('SUPABASE_URL', '')).strip()
        service_role_key = (params.get_param('meli_frontend.supabase_service_role_key')
                            or os.environ.get('SUPABASE_SERVICE_ROLE_KEY', '')).strip()
        return supabase_url, service_role_key

    def _shipping_store(self, shop_id):
        store = self.env['meli.independent.store'].browse(int(shop_id)).exists()
        if not store:
            raise AccessError('店铺不存在或无权访问')
        store.ensure_one()
        store.check_access('read')
        if store.company_id not in self.env.companies:
            raise AccessError('店铺不存在或无权访问')
        return store

    def _shipping_plan(self, plan_id, edit=False):
        self._authorize('editor' if edit else 'worker')
        plan = self.env['meli.shipping.plan'].browse(int(plan_id)).exists()
        if not plan:
            raise AccessError('发货计划不存在或无权访问')
        plan.ensure_one()
        plan.store_id.check_access('read')
        if plan.company_id not in self.env.companies:
            raise AccessError('发货计划不存在或无权访问')
        return plan

    def _shipping_line_row(self, line):
        return {'id': line.id, 'user_product_id': line.user_product_id,
                'inventory_id': line.inventory_id or '', 'seller_sku': line.seller_sku,
                'item_id': line.item_id or '', 'title': line.title or '',
                'image_url': line.image_url or '', 'price': line.price,
                'quantity': line.quantity, 'site_id': line.site_id or '',
                'spec': line.spec or ''}

    def _shipping_resolve_inventory(self, store, inventory_code):
        """Resolve an ML code (inventory_id) to item details via the Full inventory and item APIs."""
        reference = bff_service.inventory_item_reference(self.env, store, inventory_code)
        try:
            if not 200 <= reference.status < 300:
                raise UserError(self._shipping_response_error(
                    reference, '美客多商品反查失败（HTTP %s）' % reference.status))
            data = reference.json()
        finally:
            reference.close()
        refs = data.get('external_references') if isinstance(data, dict) else []
        item_id = None
        for ref in refs:
            if isinstance(ref, dict) and ref.get('type') == 'item' and ref.get('id'):
                item_id = str(ref.get('id'))
                break
        if not item_id:
            raise UserError('未找到该 ML代码 对应的美客多商品')
        detail = bff_service.marketplace_item_read(self.env, store, item_id)
        try:
            if not 200 <= detail.status < 300:
                raise UserError(self._shipping_response_error(
                    detail, '美客多商品详情查询失败（HTTP %s）' % detail.status))
            item = detail.json()
        finally:
            detail.close()
        return {
            'item_id': item_id,
            'user_product_id': item_id,
            'title': str(item.get('title') or ''),
            'image_url': self._shipping_cover_url(item),
            'price': item.get('price'),
            'site_id': str(item.get('site_id') or ''),
            'seller_sku': self._shipping_extract_sku(item, inventory_code),
            'spec': self._shipping_extract_spec(item, inventory_code),
            'inventory_id': inventory_code,
        }

    def _shipping_cover_url(self, item):
        """Return the listing cover image matching the seller-center grid view.

        ``secure_thumbnail`` points at the first (historically uploaded)
        picture, while the seller center shows the last picture in ``pictures``
        as the current cover. Fall back to ``secure_thumbnail`` when no
        pictures are present.
        """
        pictures = item.get('pictures') if isinstance(item, dict) else None
        if isinstance(pictures, list) and pictures:
            last = pictures[-1]
            if isinstance(last, dict):
                cover = last.get('secure_url') or last.get('url')
                if cover:
                    return str(cover)
        return str(item.get('secure_thumbnail') or '')

    def _shipping_response_error(self, response, fallback):
        """Read a readable error message from a failed platform response.

        Mercado Libre error bodies are JSON like ``{"message": "...", "error": "..."}``.
        We surface that detail instead of swallowing it into a bare HTTP status.
        """
        try:
            response.stream.seek(0)
            raw = response.stream.read(64 * 1024)
        except Exception:
            return fallback
        if not raw:
            return fallback
        message = None
        try:
            payload = json.loads(raw)
        except (ValueError, UnicodeError):
            payload = None
        if isinstance(payload, dict):
            message = payload.get('message') or payload.get('error')
        elif isinstance(payload, list) and payload and isinstance(payload[0], dict):
            message = payload[0].get('message') or payload[0].get('error')
        if message:
            return '%s：%s' % (fallback, message)
        if isinstance(raw, bytes):
            try:
                raw = raw.decode('utf-8', 'ignore')
            except Exception:
                raw = str(raw)
        raw = str(raw).strip()
        return '%s：%s' % (fallback, raw[:200]) if raw else fallback

    def _shipping_extract_sku(self, item, inventory_code):
        variations = item.get('variations')
        if not isinstance(variations, list):
            return None
        for variation in variations:
            if not isinstance(variation, dict):
                continue
            if str(variation.get('inventory_id') or '') != inventory_code:
                continue
            attributes = variation.get('attributes')
            if not isinstance(attributes, list):
                continue
            for attribute in attributes:
                if isinstance(attribute, dict) and attribute.get('id') == 'SELLER_SKU':
                    value = str(attribute.get('value_name') or '').strip()
                    if value:
                        return value
            break
        return None

    def _shipping_extract_spec(self, item, inventory_code):
        variations = item.get('variations')
        if not isinstance(variations, list):
            return None
        for variation in variations:
            if not isinstance(variation, dict):
                continue
            if str(variation.get('inventory_id') or '') != inventory_code:
                continue
            combinations = variation.get('attribute_combinations')
            if not isinstance(combinations, list):
                continue
            values = []
            for combination in combinations:
                if not isinstance(combination, dict):
                    continue
                value = str(combination.get('value_name') or '').strip()
                if value:
                    values.append(value)
            return ' | '.join(values) if values else None
        return None
