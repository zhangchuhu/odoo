"""Read-only, item-scoped Mercado Libre México price observations."""
import http.client
import json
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


def _item_url(value, item_id):
    url = urlsplit(value if isinstance(value, str) else '')
    return (url.scheme == 'https' and url.netloc == 'articulo.mercadolibre.com.mx'
            and not url.query and not url.fragment
            and bool(re.fullmatch(r'/MLM-' + item_id[3:] + r'-[A-Za-z0-9_%.-]+', url.path)))


def _class(name):
    return "contains(concat(' ', normalize-space(@class), ' '), ' " + name + " ')"


def _page_amount(body, item_id, seller_id):
    from lxml import etree, html

    if not body or len(body) > 3_000_000:
        return None
    try:
        tree = html.fromstring(body, parser=html.HTMLParser(encoding='utf-8', no_network=True))
        canonical = tree.xpath('//link[@rel="canonical"]/@href')
        if len(canonical) != 1 or not _item_url(canonical[0], item_id):
            return None
        products = []
        for script in tree.xpath('//script[@type="application/ld+json"]/text()'):
            payload = json.loads(script)
            nodes = payload if isinstance(payload, list) else [payload]
            for node in nodes:
                if not isinstance(node, dict):
                    return None
                for row in [node, *node.get('@graph', [])]:
                    if row.get('@type') == 'Product':
                        products.append(row)
        if len(products) != 1:
            return None
        product = products[0]
        if product.get('productID') != item_id or not _item_url(product.get('url'), item_id):
            return None
        offer = product.get('offers')
        if isinstance(offer, list) and len(offer) == 1:
            offer = offer[0]
        if (not isinstance(offer, dict) or offer.get('@type') != 'Offer'
                or offer.get('availability') != 'https://schema.org/InStock'
                or offer.get('priceCurrency') != 'MXN'
                or not _item_url(offer.get('url'), item_id)
                or any(k in offer for k in ('priceSpecification', 'eligibleQuantity', 'eligibleCustomerType',
                                            'validForMemberTier', 'lowPrice', 'highPrice'))):
            return None
        seller = offer.get('seller')
        if not isinstance(seller, dict) or str(seller.get('identifier')) != str(seller_id):
            return None
        # Only the current amount in the main product price component. Installment
        # amounts, crossed-out prices and related products have different containers.
        boxes = tree.xpath('//main//*[' + _class('ui-pdp-price') + ']')
        if len(boxes) != 1:
            return None
        lines = boxes[0].xpath('.//*[' + _class('ui-pdp-price__second-line') + ']')
        if len(lines) != 1:
            return None
        line = lines[0]
        if any(term in boxes[0].text_content().casefold() for term in
               ('cupón', 'cupon', 'meli+', 'suscrip', 'membres', 'desde')):
            return None
        if any(term in line.text_content().casefold() for term in ('cuotas', 'meses')):
            return None
        amounts = line.xpath('.//*[' + _class('andes-money-amount') + ']')
        if len(amounts) != 1 or amounts[0].xpath('ancestor-or-self::del | ancestor-or-self::s | '
                                                  'ancestor-or-self::*[@hidden or @aria-hidden="true"]'):
            return None
        amount = amounts[0]
        fraction = amount.xpath('.//*[' + _class('andes-money-amount__fraction') + ']/text()')
        cents = amount.xpath('.//*[' + _class('andes-money-amount__cents') + ']/text()')
        if (len(fraction) != 1 or not re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)', fraction[0])
                or len(cents) > 1 or cents and not re.fullmatch(r'[0-9]{2}', cents[0])):
            return None
        visible = _number(fraction[0].replace(',', '') + ('.' + cents[0] if cents else ''))
        if visible == _number(offer.get('price')):
            return _money(visible)
    except (AttributeError, TypeError, ValueError, InvalidOperation, etree.Error):
        pass
    return None


def _whole_listing(data, amount):
    variations = data.get('variations', [])
    if not isinstance(variations, list):
        return False
    seen = set()
    for variation in variations:
        if not isinstance(variation, dict):
            return False
        key = variation.get('id')
        if not str(key).isdigit() or key in seen:
            return False
        seen.add(key)
        if variation.get('currency_id', data.get('currency_id')) != 'MXN':
            return False
        try:
            if _number(variation.get('price')) != Decimal(str(amount)):
                return False
        except (ValueError, InvalidOperation):
            return False
    return True


def _sale_price(get, item_id, seller_id):
    # The platform's winning single-unit price is contextual. Match its price_id
    # against the same item's price conditions before treating it as a public offer.
    base = '/items/' + item_id
    try:
        winner = get(base + '/sale_price', {'context': 'channel_marketplace', 'quantity': '1'})
        if (winner.get('currency_id') != 'MXN' or not winner.get('price_id')
                or winner.get('item_id', item_id) != item_id
                or str(winner.get('seller_id', seller_id)) != str(seller_id)):
            return None
        meta = winner.get('metadata')
        if not isinstance(meta, dict) or set(meta) - {'promotion_type', 'promotion_id', 'campaign_id'}:
            return None
        table = get(base + '/prices')
        if table.get('id') != item_id or str(table.get('seller_id', seller_id)) != str(seller_id):
            return None
        matches = [r for r in table['prices'] if r.get('id') == winner['price_id']]
        if len(matches) != 1:
            return None
        row = matches[0]
        if row.get('type') == 'promotion':
            if str(meta.get('promotion_type')).upper() not in {'DEAL', 'PRICE_DISCOUNT', 'SELLER_CAMPAIGN'}:
                return None
        elif row.get('type') != 'standard' or meta:
            return None
        conditions = row['conditions']
        if (conditions.get('context_restrictions') != ['channel_marketplace']
                or set(conditions) - {'context_restrictions', 'start_time', 'end_time', 'eligible', 'min_purchase_unit'}
                or conditions.get('eligible', True) is not True or conditions.get('min_purchase_unit') not in (None, 1)
                or row.get('currency_id') != 'MXN' or row.get('variation_id') or winner.get('variation_id')):
            return None
        now = datetime.now(timezone.utc)
        for key in ('start_time', 'end_time'):
            if conditions.get(key):
                bound = datetime.fromisoformat(conditions[key].replace('Z', '+00:00'))
                if (key == 'start_time' and now < bound) or (key == 'end_time' and now >= bound):
                    return None
        amount = _number(winner['amount'])
        if amount == _number(row['amount']) and amount == amount.quantize(Decimal('0.01')):
            return float(amount)
    except Exception:
        return None
    return None


def _buyer(data, item_id, seller_id, get):
    if data.get('status') != 'active':
        return {'reason': '商品当前未在售'}
    amount = _sale_price(get, item_id, seller_id)
    if amount is not None and _whole_listing(data, amount):
        return dict(amount=amount, currency='MXN', mxn=amount, source='墨西哥站单件商品售价接口',
                    fx_rate=None, fx_at=None, reason=None)
    # Use a fixed HTTPS origin, with no cookies, token, ambient proxy or redirect following.
    host = 'articulo.mercadolibre.com.mx'
    try:
        url = urlsplit(data.get('permalink') or '')
        if not _item_url(data.get('permalink'), item_id):
            return {'reason': '缺少可核实的墨西哥站商品链接'}
        connection = http.client.HTTPSConnection(host, timeout=3)
        try:
            connection.request('GET', url.path, headers={'Accept-Language': 'es-MX', 'Accept': 'text/html'})
            response = connection.getresponse()
            if response.status in (401, 403):
                reason = '墨西哥商品页拒绝匿名访问'
            elif 300 <= response.status < 400:
                location = response.getheader('Location')
                target = urlsplit(location) if isinstance(location, str) else None
                if target and target.hostname == 'www.mercadolibre.com.mx' and target.path == '/gz/account-verification':
                    reason = '墨西哥商品页要求账号验证'
                else:
                    reason = '墨西哥商品页发生跳转，主报价未核实'
            elif response.status == 429:
                reason = '墨西哥商品页暂时限流'
            elif response.status != 200:
                reason = '墨西哥商品页暂时不可用'
            else:
                if (response.getheader('Content-Type', '').lower().split(';')[0] == 'text/html'
                        and response.getheader('Content-Encoding', 'identity') == 'identity'):
                    amount = _page_amount(response.read(3_000_001), item_id, seller_id)
                    if amount is not None and _whole_listing(data, amount):
                        return dict(amount=amount, currency='MXN', mxn=amount, source='墨西哥商品页主报价',
                                    fx_rate=None, fx_at=None, reason=None)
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
                        'buyer': _buyer(data, item_id, seller_id, get)}
    return {'listing': {'reason': reason}, 'buyer': {'reason': reason}}
