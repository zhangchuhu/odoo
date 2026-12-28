"""Interactive store selection never grants permission or determines a publish target."""
from odoo import api, models
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.meli_platform_adapter.transport import BffError
from .optimization import PREFIX


class StoreScope(models.Model):
    _inherit = PREFIX + 'case'

    def _store_feature(self, key):
        return self.env['ir.config_parameter'].sudo().get_param('meli_optimization.' + key, '0') == '1'

    def _wb_store(self, shop_id, *, screening=False):
        if type(shop_id) is not int or shop_id <= 0:
            raise AccessError('请选择有效店铺')
        shop = self.env['meli.independent.store'].browse(shop_id).exists()
        if not shop or shop.company_id != self.env.company or shop.state != 'connected':
            raise AccessError('店铺已失效或不属于当前公司')
        shop.check_access('read')
        if screening:
            self._read_screen_shop(shop.id)
            if shop.account_type == 'local':
                return shop
            if shop.site != 'MLM' or shop.logistic_type != 'fulfillment':
                raise ValidationError('仅支持墨西哥 Full 仓')
            auth = shop.sudo()
            if hasattr(auth, 'token_role') and auth.token_role:
                if not auth._bound():
                    raise ValidationError('授权身份不一致')
                if not auth._usable():
                    raise ValidationError('当前没有可用令牌，请检查店铺授权与同步状态')
            elif not auth.access_token:
                raise ValidationError('尚未取得访问令牌')
        return shop

    def _wb_selection(self):
        if not self.env.context.get('optimization_scope_v2'):
            return None
        key = self.env.context.get('meli_store_selection')
        if key == 'unassigned':
            return False
        if key == 'choose':
            return -1  # no implicit cross-store listing before a selection
        return self._wb_store(key).id

    def _check_wb_owner(self, shop_id):
        selected = self._wb_selection()
        if selected is not None and (not selected or selected != shop_id):
            raise AccessError('目标与当前店铺不一致，请重新选择')

    @api.model
    def workbench_store_scope(self):
        self._authorize('worker')
        enabled = self._store_feature('store_scope_v2')
        editor = self.env.su or self.env.user.has_group('meli_optimization.group_editor')
        stores = self.env['meli.independent.store']
        rows = []
        if enabled and stores.has_access('read'):
            for shop in stores.search([('company_id', '=', self.env.company.id), ('state', '=', 'connected')], order='id'):
                reason = warning = ''
                try:
                    self._wb_store(shop.id, screening=True)
                    auth = shop.sudo()
                    if getattr(auth, 'token_role', False) and not auth.token_enabled:
                        warning = '本机同步暂停，有效期至 %s UTC' % auth.expires_at
                except (AccessError, BffError):
                    reason = '缺少店铺筛选权限'
                except ValidationError as exc:
                    reason = str(exc)
                rows.append(dict(id=shop.id, name=shop.name, site=shop.site, account_type=shop.account_type, available=not reason,
                                 reason=reason, warning=warning))
        return dict(company_id=self.env.company.id, enabled=enabled, stores=rows,
                    can_screen=enabled and editor and self._store_feature('bulk_screening'))

    def _audit_unassigned_cases(self):
        self._authorize()
        result = []
        for case in self.search([('company_id', '=', self.env.company.id), ('shop_id', '=', False),
                                 ('collection', '=', False)]):
            snaps = self.env[PREFIX + 'snapshot'].search([('case_id', '=', case.id)])
            candidate = None
            for snap in snaps:
                p = snap.payload if isinstance(snap.payload, dict) else {}
                raw = str(p.get('shop_id', ''))
                shop = self.env['meli.independent.store'].search([
                    ('company_id', '=', self.env.company.id), ('id', '=', int(raw))], limit=1) if raw.isdecimal() else None
                if (not shop or candidate not in (None, shop.id) or snap.company_id != case.company_id
                        or p.get('company_id', case.company_id.id) != case.company_id.id
                        or shop.site != p.get('site_id') or str(p.get('seller_id')) != shop.marketplace_seller_id):
                    candidate = None
                    break
                candidate = shop.id
            result.append(dict(id=case.id, suggested_shop_id=candidate, needs_review=True))
        return result
