"""Per-variant stock decisions and listing-level paid order evidence."""

import re
from collections.abc import Callable
from datetime import datetime, timezone

from .screening import timestamp


def interval_elapsed(last_verified: datetime | None, end: datetime, days: int) -> bool:
    if last_verified is None:
        return True
    elapsed = end.astimezone(timezone.utc) - last_verified.astimezone(timezone.utc)
    return elapsed.total_seconds() > days * 86400


def evaluate(qty: dict, orders: int | None, last_verified: datetime | None,
             end: datetime, filters: dict) -> dict:
    """Keep known zeroes visible even when the group's total cannot be trusted."""
    zero_skus = sorted(key for key, n in qty.items() if type(n) is int and n == 0)
    complete = bool(qty) and all(type(n) is int and n >= 0 for n in qty.values())
    stock = sum(qty.values()) if complete else None
    broken = True if zero_skus else (False if complete else None)
    reasons = []
    if stock is None:
        reasons.append('stock_unknown')
    elif stock <= filters['stock_gt']:
        reasons.append('stock_gt')
    if type(orders) is not int or orders < 0:
        reasons.append('orders_unknown')
    elif orders >= filters['orders_lt']:
        reasons.append('orders_lt')
    if not interval_elapsed(last_verified, end, filters['days_gt']):
        reasons.append('days_gt')
    mode = filters['size_mode']
    if (mode == 'broken' and broken is not True) or (mode == 'intact' and broken is not False):
        reasons.append('size_mode')
    return dict(eligible=not reasons, stock=stock, broken=broken, zero_skus=zero_skus, reasons=reasons)


class OrderEvidenceError(ValueError):
    """A safe diagnostic code independent of seller and order contents."""


def _listing_ids(rows, site):
    if not isinstance(rows, list) or not rows:
        raise OrderEvidenceError('order_items_missing')
    result = set()
    for row in rows:
        item = row.get('id') if isinstance(row, dict) else None
        if not isinstance(item, str) or not re.fullmatch(re.escape(site) + r'[0-9]+', item):
            raise OrderEvidenceError('order_item_scope_mismatch')
        result.add(item)
    return result


def _in_scope(order, scope, *, reference=None):
    """Return None when a search reference needs a detail read for evidence."""
    is_detail = reference is not None
    seller = order.get('seller')
    context = order.get('context', {})
    site = scope['site']
    if (not isinstance(seller, dict) or str(seller.get('id')) != str(scope['seller_id'])
            or not isinstance(context, dict) or context.get('site', None if is_detail else site) != site
            or order.get('site_id', site) != site):
        raise OrderEvidenceError('order_scope_mismatch')
    filtered = scope.get('filtered_search')
    created = None
    if 'date_created' in order:
        try:
            created = timestamp(order['date_created'])
        except ValueError:
            raise OrderEvidenceError('order_scope_mismatch') from None
        if is_detail and 'date_created' in reference and created != timestamp(reference['date_created']):
            raise OrderEvidenceError('order_scope_mismatch')
    status = order.get('status')
    if 'status' in order and status != 'paid':
        if filtered or status not in ('cancelled', 'invalid', 'payment_required', 'payment_in_process', 'partially_paid'):
            raise OrderEvidenceError('order_scope_mismatch')
        return False
    if created is not None and not scope['start'] <= created < scope['end']:
        if filtered:
            raise OrderEvidenceError('order_scope_mismatch')
        return False
    if 'status' not in order or created is None:
        if is_detail:
            raise OrderEvidenceError('order_scope_mismatch')
        if not filtered:
            return None
    return True


def _search_groups(groups, scope, page_ids):
    seen = scope.get('seen', set())
    for group in groups:
        orders = group.get('orders') if isinstance(group, dict) else None
        if not isinstance(orders, list) or not orders:
            raise OrderEvidenceError('order_group_incomplete')
        config = group.get('config') or {}
        if not isinstance(config, dict):
            raise OrderEvidenceError('order_group_incomplete')
        items = _listing_ids(config['items'], scope['site']) if config.get('items') else set()
        checked = []
        for order in orders:
            oid = str(order.get('id')) if isinstance(order, dict) else ''
            if not re.fullmatch(r'[1-9][0-9]{0,19}', oid) or oid in seen or oid in page_ids:
                raise OrderEvidenceError('invalid_order_identities')
            page_ids.add(oid)
            valid = _in_scope(order, scope)
            checked.append((oid, order, valid))
        yield items, checked


def _compact_reference(order):
    entry = dict(id=str(order['id']), seller=dict(id=str(order['seller']['id'])))
    if 'site_id' in order:
        entry['site_id'] = order['site_id']
    if 'site' in order.get('context', {}):
        entry['context'] = dict(site=order['context']['site'])
    if 'status' in order:
        entry['status'] = order['status']
    if 'date_created' in order:
        entry['date_created'] = timestamp(order['date_created']).astimezone(timezone.utc).isoformat()
    return entry


def compact_order_page(rows: list, scope: dict) -> list:
    """Check identities before sorting. Keep only evidence needed to replay a filtered page."""
    page = []
    for items, checked in _search_groups(rows, dict(scope, filtered_search=True), set()):
        orders = [_compact_reference(order) for oid, order, valid in checked]
        orders.sort(key=lambda row: int(row['id']))
        page.append(dict(config=dict(items=[dict(id=item) for item in sorted(items)]), orders=orders))
    return sorted(page, key=lambda group: int(group['orders'][0]['id']))


def compact_order_detail(data: dict) -> dict:
    """Project a detail only after paid_pairs has verified it."""
    entry = _compact_reference(data)
    items = {row['item']['id'] for row in data['order_items']}
    entry['order_items'] = [dict(item=dict(id=item)) for item in sorted(items)]
    return entry


def paid_pairs(groups: list, detail: Callable, scope: dict) -> set[tuple[str, str]]:
    """Verify grouped CBT orders for site, seller_id (site seller), [start, end).

    Supply a shared seen set across pages, including orders that do not count.
    Only trust omitted status and time on a filtered search.
    """
    wanted = scope.get('wanted')
    seen = scope.get('seen', set())
    page_ids = set()
    pairs = set()
    for items, orders in _search_groups(groups, scope, page_ids):
        uncovered = items.copy()
        excluded = False
        for oid, order, valid in orders:
            if valid is False or (wanted is not None and items and items.isdisjoint(wanted)):
                excluded = True
                continue
            # config.items describes the entire pack. Its order is not evidence
            # of which order owns each product.
            if valid and items and (len(orders) == 1 or len(items) == 1):
                assigned = items
            else:
                data = detail(oid)
                if not isinstance(data, dict) or str(data.get('id')) != oid:
                    raise OrderEvidenceError('order_scope_mismatch')
                if not _in_scope(data, scope, reference=order):
                    excluded = True
                    continue
                lines = data.get('order_items')
                if not isinstance(lines, list) or not all(isinstance(line, dict) for line in lines):
                    raise OrderEvidenceError('order_items_missing')
                assigned = _listing_ids([line.get('item') for line in lines], scope['site'])
                if items and not assigned <= items:
                    raise OrderEvidenceError('order_group_mismatch')
            uncovered.difference_update(assigned)
            pairs.update((item, oid) for item in assigned if wanted is None or item in wanted)
        if uncovered and not excluded:
            raise OrderEvidenceError('order_group_mismatch')
    seen.update(page_ids)
    return pairs


def filtered_paid_pairs(groups: list, detail: Callable, scope: dict) -> set[tuple[str, str]]:
    """For CBT search filtered by seller, site, paid status and creation window."""
    return paid_pairs(groups, detail, dict(scope, filtered_search=True))
