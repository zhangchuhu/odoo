"""Exact product classes and whole-gallery ranking. No image similarity."""
from collections import defaultdict
import re


# Odoo is installed without the worker package. The domain test checks parity
# against optimization_worker.visual_profile.CATEGORY_CODES.
CATEGORY_CODES = frozenset("""
    dress formal_gown jumpsuit overalls womens_pants_set womens_shorts_set
    womens_skirt_set womens_suit top blouse shirt vest blazer jacket coat sweater
    cardigan pants shorts skirt shoes
""".split())
_LABELS = {
    '连衣裙': 'dress', 'vestido': 'dress', '礼服裙': 'formal_gown',
    '连体裤': 'jumpsuit', '背带裤': 'overalls', '女式西装': 'womens_suit',
    '长裤套装': 'womens_pants_set', '短裤套装': 'womens_shorts_set',
    '裙装套装': 'womens_skirt_set', '半裙套装': 'womens_skirt_set',
    'pants_set': 'womens_pants_set', 'shorts_set': 'womens_shorts_set', 'skirt_set': 'womens_skirt_set',
    '上衣': 'top', '衬衫': 'shirt', '背心': 'vest', '夹克': 'jacket', '大衣': 'coat',
    '毛衣': 'sweater', '开衫': 'cardigan', '长裤': 'pants', '短裤': 'shorts',
    '半身裙': 'skirt', '鞋': 'shoes',
}


def category_code(value):
    if isinstance(value, str):
        key = re.sub(r'[\s-]+', '_', value.strip().casefold())
        return key if key in CATEGORY_CODES else _LABELS.get(key)


def rank_groups(groups: list[dict], history: dict) -> list[dict]:
    """Use only complete, distinct versions. Counts are keyed by stable source."""
    category = history.get('category')
    if category not in CATEGORY_CODES or history.get('unresolved'):
        return []
    current, recent = history.get('current', {}), history.get('recent', {})
    excluded = set(history.get('groups', []))
    used = set(history.get('digests', []))

    def quality(row):
        return (row.get('sold') is None, -(row.get('sold') or 0),
                row.get('rating') is None, -(row.get('rating') or 0), row['group_key'])

    versions = {}
    for row in groups:
        digests = row.get('digests') or []
        if (row.get('category') != category or not row.get('group_key') or row['group_key'] in excluded
                or not 1 <= len(digests) <= 100
                or not all(isinstance(d, str) and re.fullmatch('[0-9a-f]{64}', d) for d in digests)
                or len(set(digests)) != len(digests) or used.intersection(digests)):
            continue
        key = row['group_key']
        if key not in versions or row['library_id'] > versions[key]['library_id']:
            versions[key] = row

    # Select a stable representative before comparing usage. Otherwise a
    # reimport with a fresh source ID can win a second turn in every round.
    aliases = defaultdict(list)
    for row in versions.values():
        aliases[frozenset(row['digests'])].append(row)
    ranked = []
    for copies in aliases.values():
        best = min(copies, key=quality)
        keys = [copy['group_key'] for copy in copies]
        rank = (sum(current.get(k, 0) for k in keys), sum(recent.get(k, 0) for k in keys), quality(best))
        ranked.append((rank, best))
    return [row for _, row in sorted(ranked)]
