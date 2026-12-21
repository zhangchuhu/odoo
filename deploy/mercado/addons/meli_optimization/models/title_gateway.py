"""Authenticated site-item reads and a single title-only Global Selling write."""
import json
import re
import unicodedata

from odoo import models
from odoo.exceptions import UserError, ValidationError
from odoo.addons.meli_bff.protocol import Operation
from odoo.addons.meli_bff.service import authorize
from odoo.addons.meli_platform_adapter import transport
from odoo.addons.meli_platform_adapter.errors import PlatformError


def _words(text):
    folded = unicodedata.normalize('NFKD', text.casefold())
    return set(re.findall(r'[a-z]+', ''.join(c for c in folded if not unicodedata.combining(c))))


# Include common Mexican Spanish colour names even for listings whose values are in English.
_COLOUR = re.compile(r'(?:negr[oa]|blanc[oa]|roj[oa]|amarill[oa]|morad[oa]|rosad[oa]|'
                     r'dorad[oa]|platead[oa]|azul(?:es)?|gris(?:es)?|verde|rosa|naranja|'
                     r'cafe|marron(?:es)?|beige|crema|vino|lila|violeta|turquesa|coral|'
                     r'celeste|fucsia|guinda|caqui|kaki|oliva|magenta|borgona|marfil|'
                     r'marin[oa]|purpura|salmon|lavanda|esmeralda|menta|arena)s?')


def _variation_scope(rows):
    if not isinstance(rows, list):
        raise ValueError('缺少完整的站点规格列表')
    scope = {}
    for row in rows:
        if not isinstance(row, dict) or not re.fullmatch(r'[0-9]+', str(row.get('id'))):
            raise ValueError('站点规格标识无效')
        key = str(row['id'])
        attrs = row.get('attribute_combinations')
        if key in scope or not isinstance(attrs, list) or not attrs or any(
                not isinstance(a, dict) or not a.get('id') or not isinstance(a.get('value_name'), str)
                or not a['value_name'].strip() for a in attrs):
            raise ValueError('站点规格属性不完整')
        colors = [a['value_name'].strip() for a in attrs if a['id'] == 'COLOR']
        if len(colors) > 1:
            raise ValueError('规格颜色无法确认')
        scope[key] = colors[0] if colors else None
    if any(scope.values()) and not all(scope.values()):
        raise ValueError('部分站点规格缺少颜色')
    return scope


def _verified_item(get, shop, item_id):
    if not isinstance(item_id, str) or not re.fullmatch(r'MLM[0-9]+', item_id) or shop.site != 'MLM':
        raise ValueError('无法确认墨西哥站点商品')
    identity = get('/users/me')
    mapping = get('/marketplace/users/' + shop.seller_id)
    markets = mapping.get('marketplaces')
    if (str(identity.get('id')) != shop.seller_id or str(mapping.get('user_id')) != shop.seller_id
            or not isinstance(markets, list) or len([m for m in markets if isinstance(m, dict)
            and str(m.get('user_id')) == shop.marketplace_seller_id and m.get('site_id') == shop.site
            and (not shop.logistic_type or m.get('logistic_type') == shop.logistic_type)]) != 1):
        raise ValueError('店铺授权账号与站点卖家不匹配')
    item = get('/marketplace/items/' + item_id)
    if (item.get('id') != item_id or item.get('site_id') != shop.site
            or str(item.get('seller_id')) != shop.marketplace_seller_id
            or not re.fullmatch(r'CBT[0-9]+', str(item.get('cbt_item_id')))
            or not isinstance(item.get('title'), str) or not item['title'].strip()):
        raise ValueError('无法确认站点商品归属或当前标题')
    return item


def collect_title_preview(get, shop, result, before):
    item = _verified_item(get, shop, result['item_id'])
    result.update(current_title=item['title'], parent_id=item['cbt_item_id'], sold_quantity=item.get('sold_quantity'))
    scope = _variation_scope(item.get('variations'))
    colors = sorted(set(filter(None, scope.values())))
    result.update(variation_scope=scope, variation_count=len(scope), colors=colors)
    desired = result['desired_title']
    if item['title'] == desired:
        result.update(status='already_current', reason='平台已是所选标题')
        return
    if item['title'] != before:
        result.update(status='conflict', reason='平台标题已变化，请刷新商品快照')
        return
    sold = item.get('sold_quantity')
    if type(sold) is not int or sold < 0:
        raise ValueError('平台销量无法确认，需核对后再发布')
    if sold:
        raise ValueError('平台销量为 %d，只有零销量刊登可修改标题' % sold)
    if item.get('status') != 'active':
        raise ValueError('刊登未处于 active 状态，无法更新标题')
    tags = item.get('tags')
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        raise ValueError('无法确认刊登模型')
    classic_variations = ('catalog_listing' not in item and 'cbt_item' in tags and bool(scope)
                          and 'catalog_product_id' in item and item['catalog_product_id'] is None)
    if (set(tags).intersection({'user_product_listing', 'catalog_listing'}) or item.get('family_name')
            or item.get('user_product_id') or item.get('catalog_product_id')
            or (item.get('catalog_listing') is not False and not classic_variations)):
        raise ValueError('仅支持已确认的传统非目录刊登')
    result['model'] = 'traditional'
    category = item.get('category_id')
    if not isinstance(category, str) or not re.fullmatch(r'MLM[0-9]+', category):
        raise ValueError('无法确认站点类目')
    data = get('/categories/' + category)
    settings = data.get('settings')
    limit = settings.get('max_title_length') if isinstance(settings, dict) else None
    if data.get('id') != category or type(limit) is not int or limit <= 0:
        raise ValueError('无法确认类目标题长度上限')
    result.update(category_id=category, max_title_length=limit)
    if (not isinstance(desired, str) or not desired.strip() or len(desired) > limit
            or desired.strip() != desired or not desired.isprintable()):
        raise ValueError('候选标题为空、包含无效字符或超过类目长度上限')
    if any('sold_quantity' in row and (type(row['sold_quantity']) is not int or row['sold_quantity'] != 0)
           for row in item['variations']):
        raise ValueError('规格销量与商品零销量不一致')
    words = _words(desired)
    if len(colors) > 1 and (any(_COLOUR.fullmatch(w) for w in words)
                            or any(_words(color) and _words(color) <= words for color in colors)):
        raise ValueError('标题将作用于所有颜色，请选择不含具体颜色的候选')
    result.update(status='ready', reason='已核对站点商品、销量和标题范围')


# Platform error bodies may contain arbitrary user data. Persist only recognized identifiers.
_ERROR_CODES = frozenset({'forbidden', 'unauthorized', 'not_authorized', 'access_denied', 'access_forbidden',
                          'forbidden_error', 'policy_exception', 'invalid_token', 'invalid_grant', 'invalid_scope',
                          'insufficient_scope', 'validation_error', 'bad_request', 'not_found', 'too_many_requests'})


class TitlePlatformResponseError(ValueError):
    def __init__(self, response, operation):
        self.http_status = response.status
        self.platform_error_code = None
        try:
            body = response.peek_json()
            code = body.get('error') if isinstance(body, dict) else None
            if isinstance(code, str) and code.lower() in _ERROR_CODES:
                self.platform_error_code = code.lower()
        except (PlatformError, ValueError, OSError):
            pass
        if response.status == 401:
            action = '请重新连接该店铺的 OAuth 授权后再核验'
        elif response.status == 403:
            action = '请核对店铺 OAuth 授权账号和应用的商品%s权限' % operation
        else:
            action = '平台%s请求未成功' % operation
        details = 'HTTP %d' % response.status
        if self.platform_error_code:
            details += ', ' + self.platform_error_code
        super().__init__('%s (%s)' % (action, details))


_WRITE_AUTH_REASON = '请核对当前用户的店铺访问范围和平台商品写入权限'
_TOKEN_REASON = '无法获取店铺令牌，请核对 OAuth 授权并重新连接店铺'


def send_title(shop, item_id, desired):
    try:
        token = shop._token()
    except (PlatformError, UserError, OSError):
        return dict(status='rejected', http_status=None, reason=_TOKEN_REASON)
    try:
        response = transport.send('PUT', '/global/items/' + item_id, token=token, timeout=30,
                                  content_type='application/json', body=json.dumps({'title': desired}).encode())
    except (PlatformError, OSError):
        return dict(status='ambiguous', http_status=None, reason='平台连接中断，需回读核验')
    try:
        status = response.status
        if 200 <= status < 300:
            return dict(status='accepted', http_status=status, reason='平台已接收，需回读核验')
        if 400 <= status < 500 and status != 408:
            error = TitlePlatformResponseError(response, '写入')
            return dict(status='rejected', http_status=status, reason=str(error),
                        platform_error_code=error.platform_error_code)
        return dict(status='ambiguous', http_status=status, reason='平台结果未确认 (HTTP %d)' % status)
    finally:
        response.close()


class TitleGateway(models.Model):
    _inherit = 'meli.optimization.case'

    def _title_publish_get(self, shop, path):
        response = transport.send('GET', path, token=shop._token(), timeout=15)
        try:
            if response.status != 200:
                raise TitlePlatformResponseError(response, '读取')
            return response.json()
        finally:
            response.close()

    def _title_publish_preview_data(self, proposal):
        self.ensure_one()
        data = proposal.payload
        snapshot = self._wb_snapshot(self)
        payload = snapshot.payload
        item_id = payload.get('item_id')
        result = dict(status='blocked', reason='', case_id=self.id, snapshot_id=snapshot.id,
                      proposal_id=proposal.id, proposal_digest=proposal.digest, shop_name=None, shop_id=None,
                      company_id=self.company_id.id, item_id=item_id, site_id=payload.get('site_id'),
                      current_title=None, desired_title=data.get('desired_value'), sold_quantity=None,
                      variation_count=None, colors=[], max_title_length=None)
        try:
            if (proposal.case_id != self or proposal.input_revision != self.revision or data.get('action') != 'title'
                    or data.get('snapshot_id') != snapshot.id or data.get('scope') != item_id
                    or data.get('before_value') != payload.get('title') or result['site_id'] != 'MLM'):
                raise ValueError('标题方案与当前商品快照不一致')
            shop = self._gallery_shop(self, payload)
            if shop.company_id != self.company_id:
                raise ValueError('商品与店铺公司不匹配')
            result.update(shop_id=shop.id, shop_name=shop.name, seller_id=shop.seller_id,
                          marketplace_seller_id=shop.marketplace_seller_id, logistic_type=shop.logistic_type)
            collect_title_preview(lambda path: self._title_publish_get(shop, path), shop, result, data['before_value'])
        except TitlePlatformResponseError as exc:
            result.update(status='blocked', reason=str(exc), http_status=exc.http_status,
                          platform_error_code=exc.platform_error_code)
        except (ValueError, ValidationError) as exc:
            result.update(status='blocked', reason=str(exc))
        except UserError:
            result.update(status='blocked', reason=_TOKEN_REASON)
        except PlatformError:
            result.update(status='blocked', reason='平台读取失败，请重新核验授权和商品状态')
        if result['status'] == 'ready':
            try:
                self._title_publish_shop(result, 'PUT')
            except (PlatformError, UserError, ValueError):
                result.update(status='blocked', reason=_WRITE_AUTH_REASON)
        return result

    def _title_publish_shop(self, preview, method):
        shop = authorize(self.env, Operation('item', method, preview['shop_id'], preview['item_id']))
        if (self.id != preview['case_id'] or shop.company_id != self.company_id
                or shop.company_id.id != preview['company_id'] or shop.site != preview['site_id']
                or shop.site != 'MLM' or not re.fullmatch(r'MLM[0-9]+', preview['item_id'])
                or shop.seller_id != preview['seller_id'] or shop.marketplace_seller_id != preview['marketplace_seller_id']
                or shop.logistic_type != preview['logistic_type']):
            raise ValueError('标题发布店铺归属已变化')
        return shop

    def _title_publish_write(self, preview):
        if preview['status'] != 'ready':
            raise ValueError('当前预检不允许发布')
        try:
            shop = self._title_publish_shop(preview, 'PUT')
        except (PlatformError, UserError, ValueError):
            return dict(status='rejected', http_status=None, reason=_WRITE_AUTH_REASON)
        return send_title(shop, preview['item_id'], preview['desired_title'])

    def _title_publish_readback(self, preview):
        shop = self._title_publish_shop(preview, 'GET')
        item = _verified_item(lambda path: self._title_publish_get(shop, path), shop, preview['item_id'])
        if item['cbt_item_id'] != preview['parent_id']:
            raise ValueError('站点商品关联的母商品已变化')
        return item['title']
