"""Shop-bound targets shared by garment binding and automatic image patrol."""

from collections import Counter

from .garment_selection import target_color
from .variant_groups import bind_site_variations, site_gallery_group, traditional_groups


def _quantity(row):
    value = row.get('available_quantity')
    return value if type(value) is int and value >= 0 else None


def _blocked(target, reason):
    return {'target': target, 'sku_qty': {}, 'reason': reason}


def _group_target(base, group, parent, item, scope, unique_pictures):
    members = group['variant_ids']
    signature = group.get('attribute_signature', 'default')
    target = dict(base, variant_key=signature, signature=signature, members=members,
                  label=group['label'], sizes=group['sizes'], picture_ids=group['picture_ids'])
    if not group['selectable'] or not unique_pictures:
        return _blocked(target, 'group_unverified')
    target['thumbnail'] = group['picture_urls'][0]
    if not members:
        site_group, = traditional_groups(item)
        if (scope.get('variants') or item['variations'] or not site_group['selectable']
                or site_group['picture_ids'] != group['picture_ids']):
            return _blocked(target, 'group_unverified')
        target['color'] = target_color(dict(attributes=item.get('attributes')), None) or ''
        return dict(target=target, sku_qty={item['id']: _quantity(item)}, reason='')

    # The platform's publishable group must cover precisely the same parent SKUs.
    matches = [g for g in scope['picture_groups'] if sorted(g['variant_ids']) == members]
    if len(matches) != 1 or matches[0]['picture_ids'] != group['picture_ids']:
        return _blocked(target, 'group_unverified')
    for variant in parent['variations']:
        if str(variant['id']) not in members:
            continue
        attrs = {a['id']: a for a in variant['attribute_combinations'] if a['id'] != 'SIZE'}
        color = attrs.get('COLOR', {}).get('value_name')
        if (not isinstance(color, str) or not color.strip()
                or any(not str(a.get('value_name') or a.get('value_id') or '').strip() for a in attrs.values())):
            return _blocked(target, 'group_unverified')
        target['color'] = color.strip()
        extras = [str(a.get('value_name') or a['value_id']) for key, a in sorted(attrs.items()) if key != 'COLOR']
        target['label'] = ' · '.join([target['color'], *extras])

    # A missing site SKU blocks its own group. Check the membership against the
    # full site listing as well, so a shared gallery cannot hide a different pattern.
    rows = [v for v in item['variations'] if v['picture_ids'] == group['picture_ids']]
    try:
        bound, = bind_site_variations([group], rows)
        site_gallery_group(bound, parent, item)
    except ValueError:
        return _blocked(target, 'group_unverified')
    target['site_members'] = bound['site_variant_ids']
    return dict(target=target, sku_qty={str(v['id']): _quantity(v) for v in rows}, reason='')


def verified_targets(shop_info: dict, item: dict, parent: dict, scope: dict, *, for_source_binding=False) -> list[dict]:
    """Use the two listings read by collect_preflight, never client-supplied IDs."""
    base = {key: shop_info[key] for key in ('company_id', 'shop_id', 'site', 'seller_id',
                                            'marketplace_seller_id', 'logistic_type')}
    base.update(item_id=item['id'], parent_id=parent['id'], title=item.get('title') or parent.get('title') or '',
                variant_key='', signature='', members=[], site_members=[], color='', label='', sizes=[],
                thumbnail='', picture_ids=[])
    if (scope.get('model') != 'traditional' or shop_info.get('account_type') != 'global'
            or base['site'] != 'MLM' or 'user_product_listing' in item.get('tags', [])):
        return [_blocked(base, 'unsupported_model')]
    if (item.get('site_id') != base['site'] or scope.get('item_id') != item['id']
            or parent.get('site_id') != 'CBT' or parent['id'] != item.get('cbt_item_id')
            or parent['id'] != scope.get('parent_id') or scope.get('target_id') != parent['id']
            or str(parent.get('seller_id')) != base['seller_id']
            or str(item.get('seller_id')) != base['marketplace_seller_id']):
        return [_blocked(base, 'ownership_unverified')]
    affected = dict(site_id=base['site'], item_id=item['id'], logistic_type=base['logistic_type'])
    if not base['logistic_type'] or scope.get('affected_sites') != [affected]:
        return [_blocked(base, 'cross_site')]
    if item.get('status') != 'active' and not (for_source_binding and item.get('status') == 'paused'):
        return [_blocked(base, 'inactive')]
    try:
        groups = traditional_groups(parent)
        counts = Counter(tuple(g['picture_ids']) for g in groups)
        # Unclaimed site galleries cannot be assigned safely to any parent group.
        if (scope['picture_ids'] != [p['id'] for p in parent['pictures']]
                or any(tuple(v['picture_ids']) not in counts for v in item['variations'])):
            return [_blocked(base, 'group_unverified')]
        return [_group_target(base, g, parent, item, scope, counts[tuple(g['picture_ids'])] == 1)
                for g in groups]
    except (KeyError, TypeError, ValueError):
        return [_blocked(base, 'group_unverified')]
