"""Bound, one-listing access to Global Selling promotions v2."""
from datetime import datetime
import json
import re

from . import transport
from .errors import PlatformError
from .promotions import DETAIL_TYPES, money, quote

ROOT = '/marketplace/seller-promotions'
JOINED = ('started', 'pending', 'programmed', 'participating')


class Campaigns:
    def __init__(self, token, seller, item_id):
        self.token, self.seller, self.item_id = token, str(seller), item_id
        if not re.fullmatch('[1-9][0-9]{0,19}', self.seller) or not re.fullmatch('MLM[0-9]{1,20}', item_id):
            raise PlatformError(403, 'Invalid marketplace identity')
        self.query = [('user_id', self.seller)]

    def _get(self, path, query=(), array=False):
        response = transport.send('GET', path, token=self.token, query=query, timeout=12,
                                  extra_headers={'version': 'v2'} if path.startswith(ROOT) else None)
        try:
            if response.status != 200:
                raise PlatformError(response.status if 400 <= response.status < 600 else 502,
                                    'Promotion resource unavailable')
            return response.peek_json_array() if array else response.peek_json()
        finally:
            response.close()

    def _scope(self, row):
        return (isinstance(row, dict) and row.get('site_id', 'MLM') == 'MLM'
                and str(row.get('seller_id', self.seller)) == self.seller
                and row.get('item_id', self.item_id) == self.item_id
                and not any(key in row for key in ('variation_id', 'variation_ids', 'user_product_id')))

    def load(self):
        item = self._get('/marketplace/items/' + self.item_id)
        if (item.get('id') != self.item_id or item.get('site_id') != 'MLM'
                or str(item.get('seller_id')) != self.seller):
            raise PlatformError(403, 'Item does not belong to this shop')
        self.item = item
        model = self._get(ROOT + '/users/' + self.seller + '/pricing-model')
        if model.get('pricing_model') != 'listing_price':
            raise PlatformError(409, 'Listing price model required')
        rows = self._get(ROOT + '/items/' + self.item_id, self.query, array=True)
        if not all(isinstance(r, dict) and isinstance(r.get('id', ''), str) and isinstance(r.get('type'), str)
                   for r in rows):
            raise PlatformError(502, 'Incomplete promotion list')
        self.rows = [dict(r, id=r.get('id', '')) for r in rows]
        return self

    def _detail(self, target, kind):
        page = self._get(ROOT + '/promotions/' + target + '/items',
                         self.query + [('promotion_type', kind), ('item_id', self.item_id)])
        paging, rows = page.get('paging'), page.get('results')
        if (not isinstance(paging, dict) or paging.get('offset') != 0 or paging.get('total') != 1
                or paging.get('searchAfter') or not isinstance(rows, list) or len(rows) != 1
                or not self._scope(rows[0]) or rows[0].get('id') != self.item_id
                or rows[0].get('promotion_id', target) != target or rows[0].get('promotion_type', kind) != kind):
            raise PlatformError(502, 'Ambiguous campaign details')
        return rows[0]

    def evaluate(self, event, cap, inclusive):
        target, kind = event['id'], event['type']
        base = dict(promotion_id=target, promotion_type=kind, name=event.get('name'), status=event.get('status'))
        if event.get('status') != 'candidate':
            return dict(base, reason='not_candidate'), None
        if kind not in DETAIL_TYPES:
            return dict(base, reason='unsupported_type'), None
        pattern = 'LGH-MLM[0-9]{1,30}' if kind == 'LIGHTNING' else 'P-MLM[0-9]{1,30}'
        if (not re.fullmatch(pattern, target) or not self._scope(event) or event.get('offer_id')
                or sum(r['id'] == target for r in self.rows) != 1):
            return dict(base, reason='ambiguous_candidate'), None
        try:
            if kind != 'LIGHTNING':
                meta = self._get(ROOT + '/promotions/' + target, self.query + [('promotion_type', kind)])
                try:
                    deadline = datetime.fromisoformat(meta.get('deadline_date'))
                except (TypeError, ValueError):
                    deadline = None
                if (meta.get('id') != target or meta.get('type') != kind or not self._scope(meta)
                        or meta.get('status') not in ('pending', 'started')
                        or meta.get('allow_combination') is not False or not deadline or not deadline.tzinfo):
                    return dict(base, reason='campaign_unverified'), None
                event = dict(event, deadline_date=meta['deadline_date'])
            detail = self._detail(target, kind)
        except PlatformError as error:
            return dict(base, reason='detail_unavailable', http_status=error.status), None
        row, body = quote(self.item, event, detail, cap, inclusive)
        row['deadline_date'] = event.get('deadline_date')
        stock = self.item.get('available_quantity')
        if body and (type(stock) is not int or stock <= 0):
            return dict(row, reason='stock_unverified'), None
        return row, body

    def verify(self, row, receipt=None):
        detail = self._detail(row['promotion_id'], row['promotion_type'])
        return (detail.get('status') in JOINED and detail.get('currency_id') == 'USD'
                and money(detail.get('price')) == money(row['price'])
                and money(detail.get('original_price')) == money(row['original_price'])
                and (not receipt or detail.get('offer_id') == receipt))

    def submit(self, row, body):
        """Internal only. Body must come directly from evaluate, never from MCP."""
        try:
            response = transport.send('POST', ROOT + '/items/' + self.item_id,
                                      query=self.query, extra_headers={'version': 'v2'}, token=self.token,
                                      body=json.dumps(body, allow_nan=False).encode(), content_type='application/json',
                                      timeout=20)
            try:
                if response.status in (400, 401, 403, 404, 422):
                    return dict(state='rejected', http_status=response.status)
                if not 200 <= response.status < 300:
                    return dict(state='unverified', http_status=response.status)
                data = response.peek_json()
            finally:
                response.close()
            receipt = data.get('offer_id')
            if (receipt is not None and (not isinstance(receipt, str)
                    or not re.fullmatch('OFFER-' + self.item_id + '-[0-9]+', receipt))):
                return dict(state='unverified')
            if any(k in data and data[k] != row[k] for k in ('price', 'original_price', 'currency_id')):
                return dict(state='unverified', reason='unexpected_receipt')
            try:
                verified = self.verify(row, receipt)
            except PlatformError:
                verified = False
            return dict(state='confirmed' if verified else 'unverified', offer_id=receipt)
        except PlatformError as error:
            return dict(state='unverified', http_status=error.status)
