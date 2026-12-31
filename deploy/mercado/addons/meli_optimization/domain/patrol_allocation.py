"""Standard product classes and whole-gallery ranking. No image similarity."""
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
    '半身裙': 'skirt', '鞋': 'shoes', '女式衬衫': 'blouse', '西装外套': 'blazer',
    '半身长裙': 'skirt', '半身短裙': 'skirt', '衬衫式连衣裙': 'dress', '衬衫裙': 'dress',
}


def category_code(value):
    if not isinstance(value, str):
        return None
    key = re.sub(r'[\s-]+', '_', value.strip().casefold())
    if key in CATEGORY_CODES or key in _LABELS:
        return key if key in CATEGORY_CODES else _LABELS[key]
    # Older visual facts described the complete outfit in Chinese. Require both
    # set evidence and unambiguous components, never classify a styling suggestion.
    if (not re.search(r'套装|[两二三23]件套', key) or not re.search('上衣|马甲|衬衫|背心|外套', key)
            or re.search('或|可能|不|无法|疑似|建议|另配|可选|仅|连衣裙|连体|裙裤|待确认', key)):
        return None
    bottoms = {code for pattern, code in (
        ('长裤|阔腿裤', 'womens_pants_set'), ('短裤', 'womens_shorts_set'),
        ('半身裙|半身长裙|半裙|短裙|长裙', 'womens_skirt_set')) if re.search(pattern, key)}
    return next(iter(bottoms)) if len(bottoms) == 1 else None


def category_evidence(values):
    """Keep explicit codes separate from legacy descriptions of the same input."""
    fields = [(name, value) for name, value in values if value]
    codes = [value if isinstance(value, str) and value in CATEGORY_CODES else None
             for name, value in fields if name in ('category_code', 'visual_category_code')]
    labels = [value for name, value in fields if name in ('visual_category', 'category', '服装类别', '类别')]
    legacy = [category_code(label) for label in labels]
    if not codes and legacy == [None] and _pants_chart(labels[0], fields):
        legacy = ['womens_pants_set']
    return codes, legacy


def _pants_chart(description, fields):
    """A size chart needs both pieces, an explicit set title and long trouser lengths."""
    if not isinstance(description, str) or not re.fullmatch(
            r'(?:女式|女士)?上衣(?:（Blusa）)?[、，和与]裤子(?:（Pantalón）)?', description, re.I):
        return False
    title = next((v for k, v in fields if k == 'title' and isinstance(v, str)), '')
    length = next((v for k, v in fields if k == '长度' and isinstance(v, str)), '')
    if (not re.search(r'\bconjunto\b.*\bpantalones\b', title, re.I)
            or re.search(r'cortos|shorts|bermuda|短裤|不确定|无法|未知', title + length, re.I)):
        return False
    # Restrict measurements to the trouser-length field, excluding waist, hip or top sizes.
    segment = re.split(r'[；;。\n]|腰围|臀围|衣长', length.partition('裤长')[2])[0]
    sizes = re.findall(r'(\d+(?:\.\d+)?)\s*(?:厘米|cm)', segment, re.I)
    return bool(sizes) and all(90 <= float(size) <= 130 for size in sizes)


def rank_groups(groups: list[dict], history: dict) -> list[dict]:
    """Use only complete, distinct versions. Counts are keyed by stable source."""
    category = history.get('category')
    preferred = set(history.get('preferred', ()))
    if history.get('unresolved') or (not preferred and category not in CATEGORY_CODES):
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
        automatic = category in CATEGORY_CODES and row.get('category') == category
        if ((not automatic and row.get('group_key') not in preferred)
                or not row.get('group_key') or row['group_key'] in excluded
                or not 1 <= len(digests) <= 100
                or not all(isinstance(d, str) and re.fullmatch('[0-9a-f]{64}', d) for d in digests)
                or len(set(digests)) != len(digests) or used.intersection(digests)):
            continue
        key = row['group_key']
        if key not in versions or row['library_id'] > versions[key]['library_id']:
            versions[key] = row

    # The preferred pool is exclusive only for this choice, never for other listings.
    bound = {key: row for key, row in versions.items() if key in preferred}
    if bound:
        versions = bound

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
