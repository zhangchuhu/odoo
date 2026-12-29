"""Per-variant stock decisions and listing-level paid order evidence."""

import re
from collections.abc import Callable
from datetime import datetime, timezone

from .screening import timestamp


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
    if last_verified is not None:
        elapsed = end.astimezone(timezone.utc) - last_verified.astimezone(timezone.utc)
        if elapsed.total_seconds() <= filters['days_gt'] * 86400:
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
    legacy = scope.get('filtered_search')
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
        if legacy or status not in ('cancelled', 'invalid', 'payment_required', 'payment_in_process', 'partially_paid'):
            raise OrderEvidenceError('order_scope_mismatch')
        return False
    if created is not None and not scope['start'] <= created < scope['end']:
        if legacy:
            raise OrderEvidenceError('order_scope_mismatch')
        return False
    if 'status' not in order or created is None:
        if is_detail:
            raise OrderEvidenceError('order_scope_mismatch')
        if not legacy:
            return None
    return True


def paid_pairs(groups: list, detail: Callable, scope: dict) -> set[tuple[str, str]]:
    """Verify grouped CBT orders for site, seller_id (site seller), [start, end).

    Supply a shared seen set across pages, including orders that do not count.
    Only the legacy listing counter trusts missing fields from its filtered search.
    """
    wanted = scope.get('wanted')
    seen = scope.get('seen', set())
    page_ids = set()
    pairs = set()
    for group in groups:
        orders = group.get('orders') if isinstance(group, dict) else None
        if not isinstance(orders, list) or not orders:
            raise OrderEvidenceError('order_group_incomplete')
        config = group.get('config') or {}
        if not isinstance(config, dict):
            raise OrderEvidenceError('order_group_incomplete')
        items = _listing_ids(config['items'], scope['site']) if config.get('items') else set()
        uncovered = items.copy()
        excluded = False
        for order in orders:
            oid = str(order.get('id')) if isinstance(order, dict) else ''
            if not re.fullmatch(r'[1-9][0-9]{0,19}', oid) or oid in seen or oid in page_ids:
                raise OrderEvidenceError('invalid_order_identities')
            page_ids.add(oid)
            valid = _in_scope(order, scope)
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
