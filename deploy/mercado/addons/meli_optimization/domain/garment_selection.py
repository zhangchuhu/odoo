"""Ordered selection and colour evidence shared by preview and submission."""
import unicodedata

from .variant_groups import attribute_signature, color_identity


def merge_sources(snapshot_rows: list[dict], garment_rows: list[dict]) -> list[dict]:
    """Inputs are already in snapshot/line order. Keep every selected origin."""
    by_digest = {}
    for row in snapshot_rows + garment_rows:
        source = by_digest.setdefault(row['digest'], dict(
            ref=row['ref'], digest=row['digest'], aliases=[], origins=[]))
        source['aliases'].append(row['ref'])
        source['origins'].append(row.copy())
    return list(by_digest.values())


def color_name(value):
    """Literal comparison only. Translation cannot prove two garments match."""
    if not isinstance(value, str):
        return None
    name = unicodedata.normalize('NFC', value.strip()).casefold()
    if (name in ('', '默认商品', '未知', 'unknown', 'default', 'n/a', 'none', '不详', '未指定')
            or name.startswith('规格 ') or not any(c.isalpha() for c in name)):
        return None
    return name


def _verified_site_color(scope, rows):
    """Allow a localized label only for a complete, signed parent-to-site group."""
    site_ids = scope.get('site_variant_ids')
    signature = scope.get('attribute_signature')
    if (not signature or not site_ids or len(set(site_ids)) != len(rows)
            or len(rows) != len(scope['variant_ids'])):
        return False
    for row in rows:
        attrs = row.get('attribute_combinations') or []
        by_id = {a['id']: a for a in attrs if isinstance(a.get('id'), str)}
        color = by_id.get('COLOR') or {}
        if (len(by_id) != len(attrs) or not color.get('value_id')
                or not color_name(color.get('value_name'))
                or attribute_signature(color_identity(by_id)) != signature):
            return False
    return True


def target_color(payload, members):
    """Match parent IDs to the case and site IDs to screening variations."""
    scope = payload.get('variant_scope')
    label = None
    if members is not None or scope is not None:
        if (not isinstance(scope, dict) or scope.get('model') != 'traditional'
                or not isinstance(members, list) or scope.get('variant_ids') != members):
            return None
        if members:
            label = color_name(scope.get('label'))
    rows = payload.get('variations') or []
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        return None
    if scope and rows:
        ids = scope.get('site_variant_ids') or members
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            return None
        rows = [row for row in rows if str(row.get('id')) in ids]
        if sorted(str(row.get('id')) for row in rows) != sorted(ids):
            return None
    names = set()
    color_ids = set()
    for row in [payload, *rows]:
        for field in ('attributes', 'attribute_combinations'):
            attrs = row.get(field) or []
            if not isinstance(attrs, list) or any(not isinstance(a, dict) for a in attrs):
                return None
            for attr in attrs:
                if attr.get('id') == 'COLOR':
                    names.add(color_name(attr.get('value_name')))
                    if attr.get('value_id'):
                        color_ids.add(str(attr['value_id']))
    if len(names) > 1 or None in names or len(color_ids) > 1:
        return None
    if label and names and label not in names:
        return label if rows and _verified_site_color(scope, rows) else None
    return label or next(iter(names), None)
