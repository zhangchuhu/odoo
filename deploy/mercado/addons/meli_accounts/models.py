import os

from odoo import api, fields, models
from odoo.addons.meli_platform_adapter import routing
from odoo.addons.meli_platform_adapter.errors import PlatformError
from odoo.exceptions import ValidationError

MANAGER = 'meli_oerp.group_mercadolibre_manager'

class MeliStore(models.Model):
    _name = 'meli.independent.store'
    _description = 'Independent Mercado Libre Store'

    name = fields.Char(required=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)
    site = fields.Selection([('MLM', 'Mexico (MLM)')], default='MLM', required=True)
    account_type = fields.Selection([('global', 'Global Selling'), ('local', '墨西哥本土店')], default='global', required=True)
    logistic_type = fields.Selection([('remote', '跨境直发'), ('fulfillment', 'Full 仓')], string='物流方式')
    marketplace_seller_id = fields.Char(string='站点 Seller ID', readonly=True, copy=False)
    business_model = fields.Char(string='业务模式', readonly=True)
    pricing_model = fields.Char(string='定价模式', readonly=True)
    marketplace_user_product = fields.Boolean(string='站点 User Products', readonly=True)
    seller_id = fields.Char(readonly=True, copy=False)
    nickname = fields.Char(readonly=True, copy=False)
    authorized_at = fields.Datetime(readonly=True, copy=False)
    expires_at = fields.Datetime(readonly=True, copy=False)
    access_token = fields.Char(groups='base.group_system', copy=False)
    refresh_token = fields.Char(groups='base.group_system', copy=False)
    state = fields.Selection([('pending', 'Awaiting authorization'), ('connected', 'Connected')], default='pending', readonly=True, copy=False)

    mx_source_node = fields.Boolean(compute='_compute_mx_source_node')

    def _compute_mx_source_node(self):
        for shop in self:
            shop.mx_source_node = os.getenv('MELI_NODE_ROLE') == 'source'

    oauth_app_id = fields.Char(readonly=True, copy=False)
    egress_code = fields.Char(readonly=True, copy=False)

    _local_seller_unique = models.UniqueIndex(
        "(seller_id) WHERE account_type = 'local' AND seller_id IS NOT NULL")

    @api.model_create_multi
    def create(self, vals_list):
        defaults = self.default_get(['account_type'])
        for vals in vals_list:
            if vals.get('account_type', defaults.get('account_type')) != 'local':
                continue
            if not self.env.su and any(k in vals or 'default_' + k in self.env.context for k in
                    ('seller_id', 'marketplace_seller_id', 'state', 'access_token', 'refresh_token')):
                raise ValidationError('请通过授权流程绑定本土账号')
            try:
                vals.update(egress_code='mx_01', oauth_app_id=routing.local_app_id())
            except PlatformError as exc:
                raise ValidationError(str(exc)) from exc
        return super().create(vals_list)

    @api.constrains('account_type', 'company_id', 'site', 'marketplace_seller_id', 'egress_code', 'oauth_app_id')
    def _check_local_scope(self):
        for shop in self:
            if shop.account_type == 'local' and (shop.company_id.id != 1 or shop.site != 'MLM'
                    or shop.marketplace_seller_id or shop.egress_code != 'mx_01' or not shop.oauth_app_id):
                raise ValidationError('本土店仅支持公司 1 的 MLM 独立卖家')

    def write(self, vals):
        if 'account_type' in vals and any(s.account_type != vals['account_type'] for s in self):
            raise ValidationError('店铺类型不可变更，请新建店铺')
        protected = {'company_id', 'seller_id', 'site', 'oauth_app_id', 'egress_code',
                     'marketplace_seller_id', 'state', 'authorized_at', 'expires_at',
                     'access_token', 'refresh_token', 'logistic_type'}
        if not self.env.su and protected.intersection(vals) and any(
                s.account_type == 'local' or getattr(s.sudo(), 'token_role', False) for s in self):
            raise ValidationError('请通过授权流程更新已绑定店铺或本土店身份')
        return super().write(vals)

    def _effective_seller_id(self):
        self.ensure_one()
        return self.seller_id if self.account_type == 'local' else self.marketplace_seller_id

    def action_authorize(self):
        self.ensure_one()
        if self.account_type == 'local' and not self.mx_source_node:
            raise ValidationError('请在授权服务器发起本土店授权')
        return {'type': 'ir.actions.act_url', 'url': '/meli/stores/%s/authorize' % self.id, 'target': 'self'}

    def _check_seller(self, seller_id):
        self.ensure_one()
        if not seller_id or not str(seller_id).isdigit():
            raise ValidationError('Invalid seller identity.')
        if self.seller_id and self.seller_id != str(seller_id):
            raise ValidationError('This store is already linked to another seller.')
        if self.env['res.company'].sudo().search_count([('mercadolibre_seller_id', '=', str(seller_id))]):
            raise ValidationError('This is the original store. Sign in with the second store account.')
        if self.sudo().search_count([('seller_id', '=', str(seller_id)), ('id', '!=', self.id)]):
            raise ValidationError('This seller is already linked to another store.')
