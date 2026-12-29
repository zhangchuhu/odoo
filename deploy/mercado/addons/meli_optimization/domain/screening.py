"""Fail-closed screening. Counts paid gross units; refunds/returns are not deducted."""
from contextlib import contextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

SITE_ZONES = {'MLM': 'America/Mexico_City', 'MLB': 'America/Sao_Paulo', 'MLC': 'America/Santiago', 'MCO': 'America/Bogota', 'MPE': 'America/Lima'}


class ScreeningCheckError(ValueError):
    def __init__(self, stage, code, message, details=None):
        super().__init__(message)
        self.stage = stage
        self.code = code
        self.details = details or {}


@contextmanager
def screening_check(stage, code, message):
    try:
        yield
    except ScreeningCheckError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise ScreeningCheckError(stage, code, message, {'exception_type': type(exc).__name__}) from exc


def normalize_item_tags(item):
    tags = item.get('tags')
    if isinstance(tags, list) and all(isinstance(tag, str) for tag in tags):
        return dict(item, tags=sorted(tags))
    return item


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError('Order/window timestamp unavailable')
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('Timezone offset required')
    return parsed


def parse_criteria(data):
    required = {'site_id', 'timezone', 'stock_min'}
    sales_fields = {'start', 'end', 'sales_max', 'sales_policy'}
    if not isinstance(data, dict) or not required <= data.keys() or data.keys() - required - sales_fields - {'require_all_skus_in_stock'}:
        raise ValueError('Explicit site, timezone and stock_min required')
    sales = sales_fields & data.keys()
    if sales and sales != sales_fields:
        raise ValueError('Sales conditions require start, end, sales_max and sales_policy together')
    if 'require_all_skus_in_stock' in data and type(data['require_all_skus_in_stock']) is not bool:
        raise ValueError('require_all_skus_in_stock must be boolean')
    if data['site_id'] not in SITE_ZONES or data['timezone'] != SITE_ZONES[data['site_id']]:
        raise ValueError('Unsupported site timezone')
    thresholds = ('stock_min', 'sales_max') if sales else ('stock_min',)
    for key in thresholds:
        if type(data[key]) is not int or data[key] < 0:
            raise ValueError('Thresholds must be explicit nonnegative integers')
    if not sales:
        return dict(data)
    if data['sales_policy'] != 'paid_gross_units':
        raise ValueError('Unsupported sales policy')
    start, end = timestamp(data['start']), timestamp(data['end'])
    if start >= end or (end - start).days > 366:
        raise ValueError('Window must be positive and at most 366 days')
    for value in (start, end):
        if value.utcoffset() != value.astimezone(ZoneInfo(data['timezone'])).utcoffset():
            raise ValueError('Offset does not match site timezone')
    return dict(data)


def collect_pages(fetch):
    """Provider-normalized pages require total and a stable observation identity."""
    cursor, seen_cursors, records, ids, identity = None, set(), [], set(), None
    for _ in range(2000):
        page = fetch(cursor)
        if not isinstance(page, dict) or type(page.get('total')) is not int or page['total'] < 0 or not page.get('snapshot') or 'next' not in page or not isinstance(page.get('rows'), list):
            raise ValueError('Incomplete pagination evidence')
        signature = (page['total'], page['snapshot'])
        if identity is not None and signature != identity:
            raise ValueError('Pagination changed during collection')
        identity = signature
        for row in page['rows']:
            identifier = row.get('id') if isinstance(row, dict) else None
            if not identifier or identifier in ids:
                raise ValueError('Duplicate or missing row identity')
            ids.add(identifier); records.append(row)
        cursor = page['next']
        if len(records) > page['total']:
            raise ValueError('Pagination total exceeded')
        if cursor is None:
            if len(records) != page['total']:
                raise ValueError('Truncated pagination')
            return records
        if not page['rows'] or cursor in seen_cursors:
            raise ValueError('Pagination did not advance')
        seen_cursors.add(cursor)
    raise ValueError('Pagination budget exceeded; completeness unknown')


def sku_size(sku, one_size=False):
    """Return explicit platform SIZE evidence; never infer size from title/SKU text."""
    attributes = []
    for field in ('attribute_combinations', 'attributes'):
        values = sku.get(field, [])
        if not isinstance(values, list) or any(not isinstance(v, dict) for v in values):
            return None
        attributes.extend(values)
    sizes = []
    placeholders = {'unknown', 'desconocido', 'none', 'null', 'n/a', '-', 'no aplica', 'not applicable'}
    for value in attributes:
        if value.get('id') != 'SIZE':
            continue
        name = value.get('value_name')
        name = name.strip() if isinstance(name, str) else ''
        identifier = value.get('value_id')
        identifier = str(identifier) if type(identifier) in (str, int) and str(identifier).isdigit() and int(identifier) > 0 else ''
        if name.casefold() in placeholders or not (name or identifier):
            return None
        if one_size and name.casefold() not in {'one size', 'onesize', 'talla única', 'talla unica', 'unitalla', 'único', 'única', 'unica', 'tamanho único', '均码'}:
            return None
        evidence = {'attribute_id': 'SIZE', 'value_id': identifier or None, 'value_name': name or None}
        if evidence not in sizes:
            sizes.append(evidence)
    return sizes[0] if len(sizes) == 1 else None


def screen_products(products, orders, criteria, seller_id, orders_complete):
    criteria = parse_criteria(criteria)
    filter_sales = 'sales_max' in criteria
    if filter_sales and orders_complete is not True:
        raise ValueError('Complete sales window unavailable')
    sales, unknown_sales, product_ids, order_ids = {}, set(), set(), set()
    if filter_sales:
        start, end = timestamp(criteria['start']), timestamp(criteria['end'])
    for order in orders if filter_sales else ():
        if order.get('id') in order_ids or not order.get('id') or str(order.get('seller_id')) != str(seller_id) or order.get('site_id') != criteria['site_id']:
            raise ValueError('Order ownership or identity mismatch')
        order_ids.add(order['id'])
        if order.get('status') not in {'paid', 'cancelled', 'invalid', 'payment_required', 'payment_in_process', 'partially_paid'} or order.get('lines_complete') is not True or not isinstance(order.get('lines'), list) or not order['lines']:
            raise ValueError('Order status or line completeness unknown')
        created = timestamp(order['date_created'])
        if not start <= created < end or order['status'] != 'paid':
            continue
        for line in order['lines']:
            item = line.get('item_id')
            if not item:
                raise ValueError('Order item missing')
            quantity = line.get('quantity')
            if type(quantity) is not int or quantity <= 0:
                unknown_sales.add(item)
            else:
                sales[item] = sales.get(item, 0) + quantity
    matches, unknown = [], []
    for product in products:
        item = product.get('id')
        if not item or item in product_ids or str(product.get('seller_id')) != str(seller_id) or product.get('site_id') != criteria['site_id']:
            raise ValueError('Product ownership or identity mismatch')
        product_ids.add(item)
        variations = product.get('variations')
        if not isinstance(variations, list) or any(not isinstance(s, dict) for s in variations):
            unknown.append({'item_id': item, 'reason': 'sku_list_unknown'})
            continue
        skus = variations if isinstance(variations, list) and variations else [product]
        quantities = [s.get('available_quantity') for s in skus]
        sku_ids = [str(s.get('id')) for s in skus]
        if item in unknown_sales or any(type(q) is not int or q < 0 for q in quantities) or len(sku_ids) != len(set(sku_ids)) or (variations and any(s.get('id') is None for s in skus)):
            unknown.append({'item_id': item, 'reason': 'sales_or_sku_stock_unknown'})
            continue
        size_evidence = []
        if criteria.get('require_all_skus_in_stock'):
            for sku in skus:
                size = sku_size(sku, one_size=not variations)
                if size is None:
                    break
                size_evidence.append({'sku_id': str(sku['id']), 'size': size, 'available_quantity': sku['available_quantity']})
            if len(size_evidence) != len(skus):
                unknown.append({'item_id': item, 'reason': 'sku_size_unknown'})
                continue
            if any(q == 0 for q in quantities):
                continue
        units, stock = sales.get(item, 0), sum(quantities)
        if stock >= criteria['stock_min'] and (not filter_sales or units <= criteria['sales_max']):
            match = dict(product, available_quantity=stock)
            if filter_sales:
                match['sales_units'] = units
            if criteria.get('require_all_skus_in_stock'):
                match['sku_size_evidence'] = size_evidence
            matches.append(match)
    return {'matches': matches, 'unknown': unknown, 'evaluated': len(products)}


def listing_page(get, seller_id, offset, *, active=False):
    """One CBT page, shared by the historic two-pass reader and the patrol cursor."""
    query = [('status', 'active')] if active else []
    raw = get('/marketplace/users/' + str(seller_id) + '/items/search',
              query + [('limit', '50'), ('offset', str(offset))])
    paging, rows = raw.get('paging', {}), raw.get('results')
    total = paging.get('total')
    if (str(raw.get('seller_id')) != str(seller_id) or type(total) is not int or not 0 <= total <= 1000
            or paging.get('limit') != 50 or type(paging.get('offset', offset)) is not int
            or paging.get('offset', offset) != offset or not isinstance(rows, list) or len(rows) > 50
            or offset + len(rows) > total or (not rows and offset < total)):
        raise ValueError('Product search seller mismatch or unsupported pagination')
    return dict(rows=[{'id': item} for item in rows], total=total, snapshot=str(total),
                next=offset + len(rows) if offset + len(rows) < total else None)


def collect_shop(get, seller_id, criteria):
    """Official CBT endpoints; GET only. Two passes detect observable search drift.

    See manage-orders-cbt and items-and-searches-global-selling. We reject
    accounts/windows exceeding the verified offset envelope instead of truncating.
    """
    import re
    import hashlib
    import json
    criteria = parse_criteria(criteria)
    if not re.fullmatch(r'[1-9][0-9]{0,19}', str(seller_id)):
        raise ValueError('Marketplace seller not configured')
    def paged(path, query):
        def fetch(cursor):
            offset = 0 if cursor is None else cursor
            raw = get(path, list(query) + [('limit', '50'), ('offset', str(offset))])
            paging, rows = raw.get('paging', {}), raw.get('results')
            total = paging.get('total')
            if type(total) is not int or not 0 <= total <= 1000 or paging.get('limit') != 50 or paging.get('offset', offset) != offset or not isinstance(rows, list) or len(rows) > 50:
                raise ValueError('Search paging unavailable or exceeds supported 1000-result window; narrow window/shop scope')
            return dict(rows=rows, total=total, snapshot=str(total), next=offset + len(rows) if offset + len(rows) < total else None)
        return collect_pages(fetch)
    def read_listings():
        return collect_pages(lambda cursor: listing_page(get, seller_id, cursor or 0))

    def read_orders():
        order_query = [('seller.id', str(seller_id)), ('site', criteria['site_id']), ('sort', 'date_asc'), ('date_created.from', criteria['start']), ('date_created.to', criteria['end'])]
        groups = paged('/marketplace/orders/search', order_query)
        orders, ids = [], set()
        for group in groups:
            if not isinstance(group.get('orders'), list) or not group['orders']:
                raise ValueError('Order group incomplete')
            for ref in group['orders']:
                oid = str(ref.get('id'))
                if not re.fullmatch(r'[1-9][0-9]{0,19}', oid) or oid in ids:
                    raise ValueError('Order identities overlap or are missing')
                ids.add(oid)
                raw = get('/marketplace/orders/' + oid)
                context = raw.get('context') or {}
                if str(raw.get('id')) != oid or str((raw.get('seller') or {}).get('id')) != str(seller_id) or context.get('site') != criteria['site_id']:
                    raise ValueError('Order seller/site ownership unavailable')
                items = raw.get('order_items')
                if not isinstance(items, list) or not items:
                    raise ValueError('Complete order quantities unavailable for this account')
                lines = []
                for line in items:
                    item = line.get('item') or {}
                    if not isinstance(item.get('id'), str) or not item['id'].startswith(criteria['site_id']):
                        raise ValueError('Order item site unknown')
                    lines.append(dict(item_id=item['id'], variation_id=item.get('variation_id'), quantity=line.get('quantity')))
                orders.append(dict(id=oid, seller_id=str(seller_id), site_id=criteria['site_id'], date_created=raw.get('date_created'), status=raw.get('status'), lines_complete=True, lines=lines))
        return orders
    with screening_check('listing_search', 'invalid_listing_search', 'Listing search evidence is incomplete or invalid'):
        identities = read_listings()
    def read_products():
        products = []
        for ref in identities:
            item = ref['id']
            if not isinstance(item, str) or not re.fullmatch(criteria['site_id'] + r'[0-9]+', item):
                raise ValueError('Search returned non-site item; marketplace seller mapping unsupported')
            product = get('/marketplace/items/' + item)
            if product.get('id') != item or product.get('site_id') != criteria['site_id'] or str(product.get('seller_id')) != str(seller_id):
                raise ValueError('Product ownership mismatch')
            # Keep only fields needed by the immutable snapshot; never persist buyer data.
            products.append(normalize_item_tags({k: product.get(k) for k in ('id', 'seller_id', 'site_id', 'title', 'available_quantity', 'variations', 'attributes', 'thumbnail', 'pictures', 'seller_custom_field', 'cbt_item_id', 'tags', 'catalog_listing', 'user_product_id')}))
        return products
    with screening_check('product_details', 'invalid_product_details', 'Product detail or ownership evidence is invalid'):
        products = read_products()
    filter_sales = 'sales_max' in criteria
    orders = []
    if filter_sales:
        with screening_check('orders', 'invalid_orders', 'Order details or pagination evidence is incomplete or invalid'):
            orders = read_orders()
        with screening_check('verify_orders', 'invalid_order_verification', 'Order evidence could not be verified on the second pass'):
            confirmed_orders = read_orders()
            if orders != confirmed_orders:
                raise ScreeningCheckError('verify_orders', 'orders_changed', 'Order evidence changed between reads',
                                          {'first_count': len(orders), 'second_count': len(confirmed_orders)})
    with screening_check('verify_listings', 'invalid_listing_verification', 'Listing search could not be verified on the second pass'):
        confirmed_identities = read_listings()
        if identities != confirmed_identities:
            raise ScreeningCheckError('verify_listings', 'listing_search_changed', 'Listing search changed between reads',
                                      {'first_count': len(identities), 'second_count': len(confirmed_identities)})
    with screening_check('verify_products', 'invalid_product_verification', 'Product detail could not be verified on the second pass'):
        confirmed_products = read_products()
        changed = [{'item_id': first['id'], 'fields': [key for key in first if first[key] != second[key]]}
                   for first, second in zip(products, confirmed_products) if first != second]
        if changed:
            raise ScreeningCheckError('verify_products', 'product_details_changed', 'Product details changed between reads',
                                      {'changed_count': len(changed), 'items': changed[:10]})
    source = dict(orders_complete=filter_sales, provider='mercadolibre-cbt-v1',
                  pagination='offset-total-two-pass', consistency='two-pass-observation-not-atomic-platform-snapshot')
    if filter_sales:
        source.update(order_count=len(orders), orders_digest=hashlib.sha256(
            json.dumps(orders, sort_keys=True).encode()).hexdigest())
    return products, orders, source


def mx_criteria(data, now):
    """Freeze a distinct order-count policy, separate from historic unit thresholds."""
    from datetime import timedelta, timezone
    required = {'site_id', 'stock_min', 'orders_max'}
    if (not isinstance(data, dict) or not required <= data.keys()
            or data.keys() - required - {'start', 'end', 'sales_policy', 'timezone'}
            or data['site_id'] != 'MLM' or data.get('timezone', 'UTC') != 'UTC'
            or data.get('sales_policy', 'paid_distinct_orders') != 'paid_distinct_orders'
            or any(type(data[k]) is not int or data[k] < 0 for k in ('stock_min', 'orders_max'))):
        raise ValueError('本土店筛选需要 MLM、最低库存和最高已付款订单数')
    end = timestamp(data['end']) if 'end' in data else now.replace(microsecond=0)
    end = end.astimezone(timezone.utc)
    start = end - timedelta(days=7)
    if ('start' in data and ('end' not in data or timestamp(data['start']) != start)) or (now and end > now):
        raise ValueError('本土订单仅支持截至指定时间的连续 168 小时')
    return dict(data, timezone='UTC', sales_policy='paid_distinct_orders',
                start=start.isoformat(), end=end.isoformat())


def collect_mx(client, criteria):
    """Two complete observations, including membership and stock. No CBT resources."""
    client.verify_identity()

    def fetch(cursor):
        page = client.list_items(cursor)
        total = page['paging']['total']
        return dict(rows=[{'id': i} for i in page['results']], total=total, snapshot=str(total),
                    next=page['next_cursor'])

    def observe():
        products = []
        for ref in collect_pages(fetch):
            raw = client.get_item(ref['id'])
            products.append({k: raw.get(k) for k in ('id', 'seller_id', 'site_id', 'title',
                                                     'available_quantity', 'variations')})
        return products, client.paid_orders(criteria['start'], criteria['end'])

    products, orders = observe()
    if (products, orders) != observe():
        raise ScreeningCheckError('verify_products', 'mx_evidence_changed', '本土商品或订单在采集期间发生变化')
    source = dict(orders_complete=True, provider='mercadolibre-local-mlm', order_count=len(orders),
                  pagination='offset-total-two-pass', sales_policy=criteria['sales_policy'])
    return products, orders, source


def mx_order_metrics(orders, seller_id, start, end):
    import re
    ids, units, seen = {}, {}, set()
    for order in orders:
        oid = str(order.get('id'))
        if (not re.fullmatch(r'[1-9][0-9]{0,19}', oid) or oid in seen
                or str((order.get('seller') or {}).get('id')) != str(seller_id)
                or order.get('status') != 'paid' or not start <= timestamp(order.get('date_created')) < end
                or not isinstance(order.get('order_items'), list) or not order['order_items']):
            raise ValueError('Invalid local order evidence')
        seen.add(oid)
        for line in order['order_items']:
            item, qty = line['item']['id'], line['quantity']
            if not re.fullmatch(r'MLM[0-9]+', item) or type(qty) is not int or qty <= 0:
                raise ValueError('Invalid local order line')
            ids.setdefault(item, set()).add(oid)
            units[item] = units.get(item, 0) + qty
    return ids, units


def screen_mx(products, orders, criteria, seller_id, orders_complete):
    if orders_complete is not True:
        raise ValueError('Complete MLM orders required')
    ids, units = mx_order_metrics(orders, seller_id, timestamp(criteria['start']), timestamp(criteria['end']))
    # Require the authenticated listing quantity, corroborated by the SKU sum
    # where variations exist. This does not infer a warehouse-specific balance.
    matches, unknown = [], []
    for product in products:
        item = product['id']
        if product.get('site_id') != 'MLM' or str(product.get('seller_id')) != str(seller_id):
            raise ValueError('MLM product scope mismatch')
        stock, variants = product.get('available_quantity'), product.get('variations')
        if (type(stock) is not int or stock < 0 or not isinstance(variants, list)
                or any(not isinstance(v, dict) or not v.get('id') or type(v.get('available_quantity')) is not int
                       or v['available_quantity'] < 0 for v in variants)
                or len({str(v['id']) for v in variants}) != len(variants)
                or (variants and stock != sum(v['available_quantity'] for v in variants))):
            unknown.append(dict(item_id=item, reason='listing_stock_unknown'))
            continue
        count = len(ids.get(item, ()))
        if stock >= criteria['stock_min'] and count <= criteria['orders_max']:
            matches.append(dict(product, order_count=count, sales_units=units.get(item, 0)))
    return dict(matches=matches, unknown=unknown, evaluated=len(products))
