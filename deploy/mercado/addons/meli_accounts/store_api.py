from odoo.addons.meli_platform_adapter import api as platform_api, oauth
import os
import requests
from odoo.addons.meli_platform_adapter import routing
from odoo.addons.meli_platform_adapter.errors import PlatformError
from odoo import models
from odoo.exceptions import UserError
from .credentials import credential_token


class StoreAPI(models.Model):
    _inherit = 'meli.independent.store'

    def _mx_read_guard(self, operation):
        self.ensure_one()
        self.check_access('read')
        if (operation not in ('screening', 'list_items', 'get_item', 'paid_orders')
                or self.account_type != 'local' or self.company_id != self.env.company
                or self.state != 'connected' or os.getenv('MELI_MX_READ_ENABLED') != '1'
                or getattr(self.sudo(), 'token_role', None) != 'replica'
                or not self.sudo().token_enabled):
            raise UserError('本土店读取未启用或店铺未完成绑定')
        try:
            routing.require_node('replica')
            return routing.route_for(self)
        except PlatformError as exc:
            raise UserError(str(exc)) from exc

    def _mx_client(self, operation):
        from odoo.addons.meli_platform_adapter.local_mx import LocalMXClient
        route = self._mx_read_guard(operation)
        return LocalMXClient(self, self._mx_access_token(), route)

    def _token(self):
        if self.account_type == 'local':
            raise UserError('本土店不支持旧版接口')
        return credential_token(self)

    def _get(self, path, params=None):
        try:
            r = platform_api.request('GET', path, token=self._token(), params=params, timeout=30)
            if not r.ok:
                raise UserError('美客多读取失败（HTTP %s），请稍后重试。' % r.status_code)
            return r.json()
        except (requests.RequestException, ValueError):
            raise UserError('美客多连接失败，请稍后重试。')

    def _publishing_target(self):
        self.ensure_one()
        if self.account_type != 'global':
            raise UserError('本土店未开放发布。')
        if self.site != 'MLM' or self.logistic_type != 'fulfillment':
            raise UserError('当前发布流程支持墨西哥 Full 仓，请检查目标店铺。')
        d = self._get('/marketplace/users/'+self.seller_id)
        matches = [x for x in d.get('marketplaces',[]) if x.get('site_id')==self.site and x.get('logistic_type')=='fulfillment']
        if len(matches)!=1 or str(matches[0]['user_id']) != self.marketplace_seller_id:
            raise UserError('目标 Full 仓账号发生变化，请核对店铺配置。')
        market = matches[0]
        if market.get('pricing_model') != 'listing_price' or market.get('business_model') != 'CBT Local Fulfillment':
            raise UserError('目标店铺定价或业务模式不匹配，暂不能发布。')
        me = self._get('/users/me')
        if str(me.get('id')) != self.seller_id or me.get('site_id') != 'CBT':
            raise UserError('授权账号与目标店铺不匹配。')
        return {'seller':self.seller_id, 'site_seller':self.marketplace_seller_id,
                'site':self.site, 'logistics':self.logistic_type,
                'user_products':'user_product_seller' in me.get('tags',[])}
