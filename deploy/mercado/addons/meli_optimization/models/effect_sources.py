"""Read-only source adapters. Every fetch is bound to the authorized listing."""
from datetime import datetime, time, timedelta, timezone
from math import isfinite
import re
from zoneinfo import ZoneInfo

from odoo.exceptions import UserError
from odoo.addons.meli_bff import service
from odoo.addons.meli_platform_adapter import transport

from ..domain.effects import aggregate_orders, exact_visit_total
from ..domain.screening import SITE_ZONES, timestamp, mx_order_metrics


class SourceIssue(Exception):
    def __init__(self, code, *, retry=False):
        super().__init__(code)
        self.code = code
        self.retry = retry


def _response(response):
    try:
        if response.status in (401, 403):
            raise SourceIssue('authorization_required')
        if not 200 <= response.status < 300:
            raise SourceIssue(f'http_{response.status}', retry=response.status == 429 or response.status >= 500)
        data = response.json()
        if not isinstance(data, dict):
            raise SourceIssue('invalid_source_response')
        return data
    finally:
        response.close()


def _get(shop, path, query=(), version=None):
    headers = {'api-version': version} if version else {}
    return _response(transport.send('GET', path, token=shop._token(), query=query, timeout=15, extra_headers=headers))


def _item(shop, item_id):
    data = _get(shop, '/marketplace/items/' + item_id)
    if (data.get('id') != item_id or data.get('site_id') != shop.site
            or str(data.get('seller_id')) != shop.marketplace_seller_id):
        raise SourceIssue('item_scope_mismatch')
    return data


def _pages(fetch):
    offset, total, seen = 0, None, []
    while total is None or offset < total:
        page = fetch(offset)
        paging, rows = page.get('paging') or {}, page.get('results')
        count = paging.get('total')
        if (type(count) is not int or not 0 <= count <= 1000 or total not in (None, count)
                or paging.get('offset') != offset or not isinstance(rows, list) or len(rows) > 50
                or offset + len(rows) > count or (offset < count and not rows)):
            raise SourceIssue('pagination_incomplete', retry=True)
        total = count
        seen.extend(rows)
        offset += len(rows)
    return seen


def listing_order_counts(shop, items, end):
    """Paid orders over the preceding 168 hours, counted once per (listing, order)."""
    start = end - timedelta(days=7)
    if shop.account_type == 'local':
        client = shop._mx_client('paid_orders')
        client.verify_identity()
        orders = client.paid_orders(start, end)
        ids, _units = mx_order_metrics(orders, shop.seller_id, start, end)
        return {item: len(ids.get(item, ())) for item in items}
    seller = shop.marketplace_seller_id
    wanted = set(items)
    counts = dict.fromkeys(wanted, 0)
    seen = set()

    def utc(value):
        return value.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')

    query = [('seller.id', seller), ('site', shop.site), ('order.status', 'paid'),
             ('date_created.from', utc(start)), ('date_created.to', utc(end - timedelta(milliseconds=1))),
             ('sort', 'date_asc'), ('limit', '50')]

    def fetch(offset):
        page = _get(shop, '/marketplace/orders/search', query + [('offset', str(offset))])
        # Some CBT responses report only total and limit. Overlapping order IDs
        # are rejected below even if the API does not echo the requested offset.
        paging = page.get('paging')
        if not isinstance(paging, dict) or paging.get('limit') != 50:
            raise SourceIssue('pagination_incomplete')
        return dict(page, paging={'offset': offset, **paging})

    def listing_ids(rows):
        if not isinstance(rows, list) or not rows:
            raise SourceIssue('order_items_missing')
        result = set()
        for row in rows:
            item = row.get('id') if isinstance(row, dict) else None
            if not isinstance(item, str) or not re.fullmatch(re.escape(shop.site) + r'[0-9]+', item):
                raise SourceIssue('order_item_scope_mismatch')
            result.add(item)
        return result

    def detail_items(oid):
        order = _get(shop, '/marketplace/orders/' + oid)
        if (str(order.get('id')) != oid or str((order.get('seller') or {}).get('id')) != seller
                or (order.get('context') or {}).get('site') != shop.site
                or order.get('status') != 'paid' or not start <= timestamp(order.get('date_created')) < end):
            raise SourceIssue('order_scope_mismatch')
        return listing_ids([line.get('item') for line in order['order_items']])

    for group in _pages(fetch):
        orders = group.get('orders')
        if not isinstance(orders, list) or not orders:
            raise SourceIssue('order_group_incomplete')
        configured = (group.get('config') or {}).get('items')
        group_items = listing_ids(configured) if configured else set()
        for order in orders:
            oid = str(order.get('id'))
            if not re.fullmatch(r'[1-9][0-9]{0,19}', oid) or oid in seen:
                raise SourceIssue('invalid_order_identities')
            seen.add(oid)
            if (str((order.get('seller') or {}).get('id')) != seller
                    or order.get('status', 'paid') != 'paid'
                    or ('date_created' in order and not start <= timestamp(order['date_created']) < end)):
                raise SourceIssue('order_scope_mismatch')
            if group_items and group_items.isdisjoint(wanted):
                continue
            # config.items describes the entire group. Do not pair arrays by
            # position or attribute every order to every product in a pack.
            if group_items and (len(orders) == 1 or len(group_items) == 1):
                assigned = group_items
            else:
                assigned = detail_items(oid)
                if group_items and not assigned <= group_items:
                    raise SourceIssue('order_group_mismatch')
            for item in assigned & wanted:
                counts[item] += 1
    return counts


def _dated_orders(shop, start, end):
    def utc(d):
        return d.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')

    query = [('seller.id', shop.marketplace_seller_id), ('site', shop.site), ('sort', 'date_asc'),
             ('date_created.from', utc(start)), ('date_created.to', utc(end)), ('limit', '50')]
    def ids():
        rows = _pages(lambda offset: _get(shop, '/marketplace/orders/search', query + [('offset', str(offset))]))
        if any(not isinstance(row.get('orders'), list) or not row['orders'] for row in rows):
            raise SourceIssue('order_group_incomplete', retry=True)
        numbers = [str(entry['id']) for row in rows for entry in row['orders']]
        if len(set(numbers)) != len(numbers) or any(not re.fullmatch(r'[1-9][0-9]{0,19}', n) for n in numbers):
            raise SourceIssue('invalid_order_identities', retry=True)
        return numbers
    before = ids()
    orders = []
    for oid in before:
        order = _get(shop, '/marketplace/orders/' + oid)
        if (str(order.get('id')) != oid or str((order.get('seller') or {}).get('id')) != shop.marketplace_seller_id
                or (order.get('context') or {}).get('site') != shop.site or not order.get('order_items')):
            raise SourceIssue('order_scope_incomplete', retry=True)
        if start <= timestamp(order.get('date_created')) < end:
            orders.append(order)
    if set(before) != set(ids()):
        raise SourceIssue('order_search_changed', retry=True)
    return orders


def _visit_report(shop, item_id, day):
    data = _get(shop, f'/items/{item_id}/visits/time_window',
                [('last', '1'), ('unit', 'day'), ('ending', day.isoformat())])
    if data.get('item_id') != item_id:
        raise SourceIssue('visit_scope_mismatch')
    cutoff = timestamp(data.get('date_to'))
    if cutoff.date() != day or cutoff.time() != time.min:
        raise SourceIssue('visit_day_boundary_unverified')
    return data, cutoff


def read_item_daily_visits(shop, item_id, day):
    data, start = _visit_report(shop, item_id, day)
    _, end = _visit_report(shop, item_id, day + timedelta(days=1))
    if not timedelta(hours=23) <= end - start <= timedelta(hours=25):
        raise SourceIssue('visit_day_boundary_unverified')
    rows = [row for row in data.get('results', []) if timestamp(row['date']).date() == day]
    total = rows[0].get('total') if len(rows) == 1 else None
    if not rows:
        # The time-window API omits days with no visits. Ask for the exact
        # day and require an explicit count with matching boundaries.
        ds = day.isoformat()
        response = transport.send('GET', '/items/visits', token=shop._token(), timeout=15,
                                  query=[('ids', item_id), ('date_from', ds), ('date_to', ds)])
        try:
            if response.status == 200:
                total = exact_visit_total(response.peek_json_array(), item_id, start.isoformat())
            else:
                _response(response)
        finally:
            response.close()
    if type(total) is not int or total < 0:
        raise SourceIssue('visit_day_missing', retry=True)
    return 'ok', {'visits': total, 'day_basis': 'platform_visits',
                  'start': start.isoformat(), 'end': end.isoformat()}


def read_item_ad_groups(shop, item_id):
    def fetch(offset):
        return _response(service.read_product_ads(shop.env, shop, {'item_id': item_id, 'limit': 50, 'offset': offset}))
    return _pages(fetch)


def read_item_daily_ads(shop, item_id, day, currency=None, *, groups=None):
    if groups is None:
        groups = read_item_ad_groups(shop, item_id)
    if not groups:
        raise SourceIssue('no_verified_ad_group')
    # ITEM plus the exact external ID are durable listing identity. A family
    # report could contain sales and impressions from other products.
    if (len(groups) != 1 or groups[0].get('ad_group_type') != 'ITEM'
            or groups[0].get('ad_group_external_id') != item_id):
        raise SourceIssue('shared_or_ambiguous_ads')
    group = groups[0]
    group_id = str(group.get('id'))
    if not group_id.isdecimal() or timestamp(group['date_created']).date() > day:
        raise SourceIssue('ad_group_history_unavailable')
    fields = {'prints': 'impressions', 'clicks': 'clicks', 'cost': 'cost', 'direct_amount': 'direct_sales',
              'total_amount': 'ad_sales', 'direct_units_quantity': 'direct_units'}
    ds = day.isoformat()
    path = f'/marketplace/advertising/{shop.site}/product_ads/ad_groups/{group_id}/ads'
    query = [('date_from', ds), ('date_to', ds), ('filters[item_ids]', item_id),
             ('metrics', ','.join(field.upper() for field in fields)), ('limit', '50')]
    rows = _pages(lambda offset: _get(shop, path, query + [('offset', str(offset))], '2'))
    if (len(rows) != 1 or rows[0].get('item_id') != item_id
            or str(rows[0].get('ad_group_id')) != group_id or rows[0].get('advertiser_id') != group.get('advertiser_id')
            or rows[0].get('campaign_id') != group.get('campaign_id')):
        raise SourceIssue('ad_item_report_unverified')
    item_ad = rows[0]
    campaign_id = str(group.get('campaign_id'))
    if not campaign_id.isdecimal():
        raise SourceIssue('ad_campaign_unverified')
    campaign = _get(shop, f'/marketplace/advertising/{shop.site}/product_ads/campaigns/{campaign_id}', version='2')
    if str(campaign.get('id')) != campaign_id:
        raise SourceIssue('ad_campaign_unverified')
    report_currency = item_ad.get('currency_id') or campaign.get('currency_id') or currency
    values = {'group_id': group_id, 'campaign_id': campaign_id, 'advertiser_id': str(group['advertiser_id']),
              'currency': report_currency if re.fullmatch(r'[A-Z]{3}', report_currency or '') else None,
              'ad_attribution': 'direct_units_total_sales'}
    for field, name in fields.items():
        value = (item_ad.get('metrics') or {}).get(field)
        values[name] = value if type(value) in (int, float) and isfinite(value) and value >= 0 else None
    # Current configuration is usable as historical context only from the day it was observed.
    if day == datetime.now(ZoneInfo(SITE_ZONES[shop.site])).date() - timedelta(days=1):
        values.update(observed_budget=campaign.get('budget'), observed_target_roas=campaign.get('roas_target'),
                      observed_ad_status=item_ad.get('status'), observed_settings_on=(day + timedelta(days=1)).isoformat())
    return 'ok', values


def fetch_day(shop, item_id, variant, source, day, currency=None, *, variants=None):
    if not re.fullmatch(r'[A-Z]{3}[0-9]+', item_id) or not item_id.startswith(shop.site):
        raise SourceIssue('item_scope_mismatch')
    try:
        item = _item(shop, item_id)
    except UserError as exc:
        if '授权' in str(exc):
            raise SourceIssue('authorization_required') from exc
        raise
    if source == 'visits':
        return {'listing': read_item_daily_visits(shop, item_id, day)}
    if source == 'ads':
        return {'ads': read_item_daily_ads(shop, item_id, day, currency)}
    members = set(variant.get('site_variant_ids') or [])
    item_variants = {str(v['id']): v for v in item.get('variations', [])}
    if source == 'orders':
        zone = ZoneInfo(SITE_ZONES[shop.site])
        start = datetime.combine(day, time.min, zone)
        end = datetime.combine(day + timedelta(days=1), time.min, zone)
        visits_bounds = None
        try:
            _, v = read_item_daily_visits(shop, item_id, day)
            visits_bounds = timestamp(v['start']), timestamp(v['end'])
        except (SourceIssue, TypeError, ValueError, KeyError):
            pass
        earliest, latest = (min(start, visits_bounds[0]), max(end, visits_bounds[1])) if visits_bounds else (start, end)
        orders = _dated_orders(shop, earliest, latest)

        def aggregate(first, stop):
            matching = [order for order in orders if first <= timestamp(order['date_created']) < stop]
            return aggregate_orders(matching, item_id, members | set(variant.get('variant_ids') or []), set(item_variants))

        result = aggregate(start, end)
        for _, values in result.values():
            values['day_basis'] = SITE_ZONES[shop.site]
        if visits_bounds:
            attribution = aggregate(*visits_bounds)['listing'][1]['orders']
            result['listing'][1].update(conversion_orders=attribution,
                                        visit_start=v['start'], visit_end=v['end'])
        local_orders = [order for order in orders if start <= timestamp(order['date_created']) < end]
        for key, group in (variants or {}).items():
            site_ids = set(group.get('site_variant_ids') or [])
            if site_ids and site_ids.issubset(item_variants):
                result[key] = aggregate_orders(local_orders, item_id, site_ids | set(group.get('variant_ids') or []),
                                               set(item_variants))['variant']
                result[key][1]['day_basis'] = SITE_ZONES[shop.site]
        if not members:
            result.pop('variant')
        return result
    result = {}
    for key, group in dict({'variant': variant}, **(variants or {})).items():
        try:
            result[key] = _variant_stock(item, item_variants, set(group.get('site_variant_ids') or []))
        except SourceIssue:
            if not variants:
                raise
    if not result:
        raise SourceIssue('variant_mapping_unavailable')
    return result


def _variant_stock(item, item_variants, members):
    if not members or not members.issubset(item_variants):
        raise SourceIssue('variant_mapping_unavailable')
    sizes = {}
    for member in sorted(members):
        row = item_variants[member]
        quantity = row.get('available_quantity')
        size = next((a.get('value_name') for a in row.get('attribute_combinations', []) if a.get('id') == 'SIZE'), None)
        if type(quantity) is not int or quantity < 0 or not size or size in sizes:
            raise SourceIssue('stock_incomplete')
        sizes[size] = quantity
    price = item.get('price')
    return 'ok', {'stock': sum(sizes.values()), 'sizes': sizes,
                               'out_of_size': int(item.get('status') == 'active' and 0 in sizes.values()),
                               'price': price if type(price) in (int, float) and isfinite(price) else None,
                               'currency': item.get('currency_id'), 'listing_status': item.get('status')}
