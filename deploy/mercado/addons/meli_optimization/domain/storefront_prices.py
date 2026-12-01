"""Read-only, item-scoped Mercado Libre México price observations."""
import http.client
import re
from urllib.parse import urlsplit
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def _number(value):
    result = Decimal(str(value))
    if not result.is_finite() or result <= 0 or result.adjusted() > 15:
        raise ValueError()
    return result


def _money(value):
    return float(value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


def _rate(get, cache):
    key = 'USD/MXN'
    if key not in cache:
        try:
            data = get('/currency_conversions/search', {'from': 'USD', 'to': 'MXN'})
            if data.get('currency_base') != 'USD' or data.get('currency_quote') != 'MXN':
                raise ValueError()
            cache[key] = (_number(data['ratio']), datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S'))
        except Exception:
            cache[key] = (None, None)
    return cache[key]


def _listing(data, get, cache):
    field = 'original_price' if data.get('original_price') is not None else 'price'
    currency = data.get('currency_id')
    if currency not in ('USD', 'MXN'):
        return {'reason': '刊登币种不受支持'}
    try:
        amount = _number(data.get(field))
        result = dict(amount=float(amount), currency=currency, mxn=None,
                      source='跨境刊登接口 · ' + field, fx_rate=None, fx_at=None, reason=None)
        if currency == 'MXN':
            result['mxn'] = _money(amount)
        else:
            rate, timestamp = _rate(get, cache)
            if rate is None:
                result['reason'] = 'USD→MXN 汇率暂未取得'
            else:
                result.update(mxn=_money(amount * rate), fx_rate=float(rate), fx_at=timestamp)
        return result
    except (InvalidOperation, ValueError, OverflowError):
        return {'reason': '刊登金额无效'}


def _request_reason(exc):
    return {401: '店铺授权失效', 403: '平台拒绝访问', 404: '平台商品不存在',
            429: '平台限流，请稍后同步'}.get(getattr(exc, 'status', None), '平台查询暂时失败')


def _buyer(data, item_id):
    if data.get('status') != 'active':
        return {'reason': '商品当前未在售'}
    # Use a fixed HTTPS origin, with no cookies, token, ambient proxy or redirect following.
    host = 'articulo.mercadolibre.com.mx'
    try:
        url = urlsplit(data.get('permalink') or '')
        if (url.scheme != 'https' or url.netloc != host or url.query or url.fragment
                or not re.fullmatch(r'/MLM-' + item_id[3:] + r'-[A-Za-z0-9_%.-]+', url.path)):
            return {'reason': '缺少可核实的墨西哥站商品链接'}
        connection = http.client.HTTPSConnection(host, timeout=3)
        try:
            connection.request('GET', url.path, headers={'Accept-Language': 'es-MX', 'Accept': 'text/html'})
            response = connection.getresponse()
            if response.status in (401, 403):
                reason = '墨西哥商品页拒绝匿名访问'
            elif 300 <= response.status < 400:
                reason = '墨西哥商品页发生跳转，主报价未核实'
            elif response.status == 429:
                reason = '墨西哥商品页暂时限流'
            elif response.status != 200:
                reason = '墨西哥商品页暂时不可用'
            else:
                # A verified mapping of main offer, seller and variant is required
                # before this source can produce a successful buyer observation.
                reason = '商品页主报价、卖家与变体尚未核实'
        finally:
            connection.close()
    except (OSError, ValueError, http.client.HTTPException):
        reason = '暂时无法读取墨西哥商品页'
    return {'reason': reason}


def read_prices(get, item_id, seller_id, fx_cache):
    """get uses the authorized fixed API origin. Both observations cover the listing."""
    reason = '商品、站点或卖家身份不匹配'
    if re.fullmatch(r'MLM[0-9]+', str(item_id)) and seller_id:
        try:
            data = get('/marketplace/items/' + item_id)
        except Exception as exc:
            reason = _request_reason(exc)
        else:
            if (isinstance(data, dict) and data.get('id') == item_id and data.get('site_id') == 'MLM'
                    and str(data.get('seller_id')) == str(seller_id)):
                return {'listing': _listing(data, get, fx_cache),
                        'buyer': _buyer(data, item_id)}
    return {'listing': {'reason': reason}, 'buyer': {'reason': reason}}
