"""Seller-bound MLM reads. No caller-supplied destination, method or seller."""
from datetime import datetime, timedelta, timezone
import re

from . import transport
from .errors import PlatformError


def _require(condition):
    if not condition:
        raise PlatformError(502, 'Incomplete or mismatched MLM evidence')


def _item_id(value):
    return isinstance(value, str) and re.fullmatch(r'MLM[0-9]{1,18}', value)


def _utc(value):
    try:
        stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
        if isinstance(stamp, datetime) and stamp.tzinfo is not None:
            return stamp.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    raise PlatformError(502, 'Invalid MLM timestamp')


def _page(data, offset):
    paging, rows = data.get('paging'), data.get('results')
    _require(isinstance(paging, dict) and isinstance(rows, list))
    total = paging.get('total')
    _require(type(total) is int and 0 <= total <= 1000 and paging.get('limit') == 50
             and type(paging.get('offset')) is int and paging['offset'] == offset
             and len(rows) <= 50 and offset + len(rows) <= total and (rows or total == 0))
    return rows, total


class LocalMXClient:
    def __init__(self, shop, token, route):
        if (shop.account_type != 'local' or shop.site != 'MLM' or not token
                or getattr(route, 'code', None) != 'mx_01'
                or not re.fullmatch(r'[1-9][0-9]{0,19}', shop.seller_id or '')):
            raise PlatformError(403, 'Local MLM credentials and route required')
        self.seller = shop.seller_id
        self._token = token
        self.route = route

    def _read(self, path, query=()):
        if (self.route.code != 'mx_01' or (path not in ('/users/me', '/orders/search',
                '/users/' + self.seller + '/items/search') and not re.fullmatch(
                    r'/(items/MLM[0-9]{1,18}|orders/[1-9][0-9]{0,19})', path))):
            raise PlatformError(403, 'Unsupported MLM resource')
        response = transport.send('GET', path, token=self._token, query=query, timeout=30, route=self.route)
        if response.status != 200:
            response.close()
            raise PlatformError(response.status if response.status >= 400 else 502, 'MLM read failed')
        return response.json()

    def verify_identity(self):
        profile = self._read('/users/me')
        _require(str(profile.get('id')) == self.seller and profile.get('site_id') == 'MLM')

    def list_items(self, cursor=None):
        offset = 0 if cursor is None else cursor
        if type(offset) is not int or not 0 <= offset < 1000:
            raise PlatformError(400, 'Invalid MLM cursor')
        data = self._read('/users/' + self.seller + '/items/search', [('limit', '50'), ('offset', str(offset))])
        rows, total = _page(data, offset)
        _require(str(data.get('seller_id')) == self.seller and all(_item_id(i) for i in rows)
                 and len(set(rows)) == len(rows))
        following = offset + len(rows)
        return dict(results=rows, paging=dict(limit=50, offset=offset, total=total),
                    next_cursor=following if following < total else None)

    def get_item(self, item_id):
        if not _item_id(item_id):
            raise PlatformError(400, 'Invalid MLM item')
        item = self._read('/items/' + item_id)
        _require(item.get('id') == item_id and item.get('site_id') == 'MLM'
                 and str(item.get('seller_id')) == self.seller)
        return item

    def _order(self, row, oid):
        _require(isinstance(row, dict) and str(row.get('id')) == oid)
        seller, context = row.get('seller'), row.get('context') or {}
        _require(isinstance(seller, dict) and str(seller.get('id')) == self.seller
                 and isinstance(context, dict) and context.get('site', 'MLM') == 'MLM'
                 and row.get('site_id', 'MLM') == 'MLM' and row.get('status') == 'paid')
        created = _utc(row.get('date_created'))
        items = row.get('order_items')
        _require(isinstance(items, list) and items)
        lines = []
        for line in items:
            _require(isinstance(line, dict) and isinstance(line.get('item'), dict))
            item_id, quantity = line['item'].get('id'), line.get('quantity')
            _require(_item_id(item_id) and type(quantity) is int and quantity > 0)
            lines.append(dict(item=dict(id=item_id), quantity=quantity))
        return dict(id=oid, seller=dict(id=self.seller), date_created=created.isoformat(),
                    status='paid', order_items=lines)

    def paid_orders(self, start, end):
        start, end = _utc(start), _utc(end)
        if not timedelta(0) < end - start <= timedelta(days=7):
            raise PlatformError(400, 'Invalid MLM order window')
        # The search endpoint drops minutes and seconds. Query whole hours
        # covering the interval, then enforce the exact half-open UTC window.
        lower = start.replace(minute=0, second=0, microsecond=0)
        upper = end.replace(minute=0, second=0, microsecond=0)
        if upper < end:
            upper += timedelta(hours=1)
        query = [('seller', self.seller), ('order.status', 'paid'),
                 ('order.date_created.from', lower.isoformat(timespec='milliseconds')),
                 ('order.date_created.to', upper.isoformat(timespec='milliseconds')), ('limit', '50')]
        seen, orders, total = set(), [], None
        while total is None or len(seen) < total:
            offset = len(seen)
            data = self._read('/orders/search', query + [('offset', str(offset))])
            rows, count = _page(data, offset)
            _require(total in (None, count) and str(data.get('seller_id', self.seller)) == self.seller
                     and data.get('site_id', 'MLM') == 'MLM')
            total = count
            for row in rows:
                _require(isinstance(row, dict))
                oid = str(row.get('id'))
                _require(re.fullmatch(r'[1-9][0-9]{0,19}', oid) and oid not in seen)
                seen.add(oid)
                if not row.get('order_items'):
                    seller = row.get('seller')
                    context = row.get('context') or {}
                    _require(seller is None or (isinstance(seller, dict) and str(seller.get('id')) == self.seller))
                    _require(isinstance(context, dict) and context.get('site', 'MLM') == 'MLM'
                             and row.get('site_id', 'MLM') == 'MLM' and row.get('status', 'paid') == 'paid')
                    detail = self._read('/orders/' + oid)
                    if row.get('date_created') is not None:
                        _require(_utc(row['date_created']) == _utc(detail.get('date_created')))
                    row = detail
                order = self._order(row, oid)
                if start <= _utc(order['date_created']) < end:
                    orders.append(order)
        return orders
