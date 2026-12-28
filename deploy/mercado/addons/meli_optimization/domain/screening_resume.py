"""Ordered, sanitized read checkpoints. Repeated paths in pass two stay distinct."""
import json
from datetime import datetime, timedelta, timezone

MAX_OBSERVATION_AGE = timedelta(hours=2)


class CheckpointExpired(ValueError):
    pass


def observation_window(checkpoint, now=None):
    now = now or datetime.now(timezone.utc)
    rows = checkpoint.get('responses', [])
    if not rows:
        return {}
    try:
        dates = [(datetime.fromisoformat(r['read_started_at']), datetime.fromisoformat(r['observed_at'])) for r in rows]
        previous = dates[0][0]
        for started, observed in dates:
            if started.tzinfo is None or observed.tzinfo is None or not previous <= started <= observed <= now:
                raise ValueError()
            previous = observed
        if now - dates[0][0] > MAX_OBSERVATION_AGE:
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise CheckpointExpired('Observation checkpoint is older than 2 hours or lacks trustworthy read timestamps') from None
    return {'collection_started_at': dates[0][0].isoformat(), 'observed_at': dates[-1][1].isoformat(), 'max_observation_age_seconds': 7200}



class CollectionPending(Exception):
    pass


def minimized(path, data):
    if path == '/users/me':
        return {'id': data.get('id'), **({'site_id': data['site_id']} if 'site_id' in data else {})}
    if path.startswith('/items/'):
        result = {k: data.get(k) for k in ('id', 'seller_id', 'site_id', 'title', 'available_quantity')}
        variations = data.get('variations')
        result['variations'] = [{k: v.get(k) for k in ('id', 'available_quantity')} for v in variations] if isinstance(variations, list) else None
        return result
    if path == '/orders/search':
        return {**{k: data[k] for k in ('seller_id', 'site_id') if k in data},
                'paging': {k: data['paging'].get(k) for k in ('total', 'limit', 'offset')},
                'results': [minimized('/orders/' + str(row.get('id')), row) for row in data['results']]}
    if path.startswith('/orders/'):
        result = {k: data[k] for k in ('id', 'site_id', 'date_created', 'status') if k in data}
        for key, field in [('seller', 'id'), ('context', 'site')]:
            if data.get(key) is not None:
                result[key] = {field: data[key][field]} if field in data[key] else {}
        lines = data.get('order_items')
        result['order_items'] = [dict(quantity=line.get('quantity'), item={'id': line['item'].get('id')})
                                 for line in lines] if isinstance(lines, list) else None
        return result
    if path.startswith('/marketplace/users/') and not path.endswith('/items/search'):
        markets = data.get('marketplaces')
        return {'user_id': data.get('user_id'), 'marketplaces': [{k: m.get(k) for k in ('user_id', 'site_id', 'logistic_type')} for m in markets] if isinstance(markets, list) else None}
    if path.endswith('/items/search'):
        return {'seller_id': data.get('seller_id'), 'results': data.get('results'), 'paging': {k: (data.get('paging') or {}).get(k) for k in ('total', 'limit', 'offset')}}
    if path == '/marketplace/orders/search':
        rows = data.get('results')
        return {'paging': {k: (data.get('paging') or {}).get(k) for k in ('total', 'limit', 'offset') if k in (data.get('paging') or {})}, 'results': [{'id': r.get('id'), 'orders': [{'id': o.get('id')} for o in r['orders']] if isinstance(r.get('orders'), list) else None} for r in rows] if isinstance(rows, list) else None}
    if path.startswith('/marketplace/orders/'):
        lines = data.get('order_items')
        return {'id': data.get('id'), 'seller': {'id': (data.get('seller') or {}).get('id')}, 'context': {'site': (data.get('context') or {}).get('site')},
            'date_created': data.get('date_created'), 'status': data.get('status'),
            'order_items': [{'quantity': line.get('quantity'), 'item': {k: (line.get('item') or {}).get(k) for k in ('id', 'variation_id')}} for line in lines] if isinstance(lines, list) else None}
    if path.startswith('/marketplace/items/'):
        def attrs(values):
            return [{k: value.get(k) for k in ('id', 'name', 'value_id', 'value_name')} for value in values] if isinstance(values, list) else None
        result = {k: data.get(k) for k in ('id', 'seller_id', 'site_id', 'title', 'permalink', 'available_quantity', 'thumbnail', 'seller_custom_field', 'cbt_item_id', 'tags', 'catalog_listing', 'user_product_id')}
        mappings=data.get('marketplace_items')
        result['marketplace_items']=[{k:m.get(k) for k in ('item_id','site_id','user_id','logistic_type','parent_id','parent_user_id','user_product_id','siteless_user_product_id')} if isinstance(m,dict) else None for m in mappings] if isinstance(mappings,list) else None
        pictures = data.get('pictures')
        result['pictures'] = [{k: picture[k] for k in ('id', 'secure_url', 'url') if k in picture}
                              if isinstance(picture, dict) else None
                              for picture in pictures] if isinstance(pictures, list) else None
        result['attributes'] = attrs(data.get('attributes'))
        variations = data.get('variations')
        result['variations'] = [dict(id=v.get('id'), available_quantity=v.get('available_quantity'), picture_ids=v.get('picture_ids'), attributes=attrs(v.get('attributes', [])), attribute_combinations=attrs(v.get('attribute_combinations', []))) for v in variations] if isinstance(variations, list) else None
        return result
    raise ValueError('Unsupported checkpoint resource')


class ReplayReads:
    def __init__(self, checkpoint, fetch, now=None):
        self.now = now or (lambda: datetime.now(timezone.utc))
        observation_window(checkpoint, self.now())
        self.checkpoint, self.fetch, self.index = checkpoint, fetch, 0
        checkpoint.setdefault('responses', [])

    def get(self, path, query=()):
        query = [list(pair) for pair in query]
        responses = self.checkpoint['responses']
        if self.index < len(responses):
            row = responses[self.index]
            self.index += 1
            if row['path'] != path or row['query'] != query:
                raise ValueError('Checkpoint request sequence changed')
            return row['data']
        read_started_at = self.now().isoformat()
        # JSON signatures use arrays; urllib transport requires tuple pairs.
        data = minimized(path, self.fetch(path, [tuple(pair) for pair in query]))
        observed_at = self.now().isoformat()
        responses.append({'path': path, 'query': query, 'data': data, 'read_started_at': read_started_at, 'observed_at': observed_at})
        observation_window(self.checkpoint, self.now())
        if len(json.dumps(self.checkpoint, ensure_ascii=False).encode()) > 8 * 1024 * 1024:
            raise ValueError('Screening checkpoint exceeds 8 MiB; no partial batch created')
        # Always yield after exactly one new read, even if it was the final read.
        raise CollectionPending()


def bind_mx(checkpoint, company_id, shop_id, seller_id, criteria):
    scope = dict(company_id=company_id, shop_id=shop_id, account_type='local', seller_id=seller_id,
                 policy=criteria['sales_policy'], start=criteria['start'], end=criteria['end'])
    if checkpoint.get('responses') and checkpoint.get('mx_scope') != scope:
        raise CheckpointExpired('MLM checkpoint scope changed')
    checkpoint['mx_scope'] = scope
