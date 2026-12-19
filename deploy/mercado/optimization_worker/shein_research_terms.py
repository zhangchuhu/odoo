"""Evidence-bound English search terms for SHEIN shirt dresses."""
import re

from .domain import canonical_hash
from .handlers import keyword_visual_facts
from .home_suggestions import _normalized
from .query_terms import contains_color_or_size

# Match image facts against the profile, allowing a dedicated length fact
# to fill an omission. Never derive features from suggested queries.
_FEATURES = {
    'shirt': (r'衬衫(?:式)?(?:尖?翻)?领', r'shirt (?:collar|dress)'),
    'button': (r'前(?:中)?(?:单排纽扣|排扣|排纽扣|开扣)', r'button (?:front|down)'),
    'short': (r'短袖', r'short sleeves?'),
    'maxi': (r'及踝|及地|长裙', r'ankle length|maxi'),
    'belt': (r'腰带', r'belt(?:ed)?'),
    'aline': (r'a字(?:形|裙)', r'a line'),
}
_CONFLICTS = {
    'short': (r'长袖|无袖', r'long sleeves?|sleeveless'),
    'maxi': (r'短裙|迷你裙|及膝裙', r'mini|midi'),
}
_PHRASES = {
    'collared shirt': 'shirt', 'shirt collar': 'shirt', 'shirt': 'shirt',
    'button front': 'button', 'button down': 'button', 'belt': 'belt', 'belted': 'belt',
    'short sleeve': 'short', 'short sleeves': 'short', 'ankle length': 'maxi',
    'maxi': 'maxi', 'a line': 'aline',
}


def _supported(facts, profile, revision):
    values = [part for row in facts for part in re.split(
        r'[，,。；;]', re.sub(r'\s+', '', row['value'].lower()))]
    categories = {row['value'].casefold() for row in facts if row['name'] in ('服装类别', '类别', 'category')}
    shirt_category = revision >= 3 and bool(categories & {'衬衫式连衣裙', '衬衫连衣裙', '衬衫裙', 'shirt dress'})
    if not shirt_category and not categories.intersection({'dress', '连衣裙'}):
        return set()
    fields = [*profile['selling_point_codes'], *profile['construction'],
              *profile['defining_features'], profile['subtype'], profile['silhouette']]
    english = [re.sub(r'[-_ ]+', ' ', field.casefold()) for field in fields]
    supported = set()
    for name, (cn, en) in _FEATURES.items():
        pattern = rf'\b(?:{en})\b'
        observed = (name == 'shirt' and shirt_category) or any(re.search(cn, s) for s in values)
        if not observed or not any(re.search(pattern, s) for s in english):
            continue
        if name == 'button' and any(
                re.search(r'(?:纽扣|排扣|钮扣)', s) and re.search(r'装饰|假扣|仿扣', s)
                for s in values if re.search(cn, s)):
            continue
        if (any(re.search(cn, s) and re.search(r'不含|非|无|没有|未见|不确定|不清|疑似|无法确认', s)
                for s in values)
                or any(re.search(rf'\b(?:no|not|without) (?:a )?{pattern}', s) for s in english)):
            continue
        if name in _CONFLICTS:
            other_cn, other_en = _CONFLICTS[name]
            if any(re.search(other_cn, s) for s in values) or any(
                    re.search(rf'\b(?:{other_en})\b', s) for s in english):
                continue
        supported.add(name)
    if revision == 1:
        return supported

    # A validated short profile may omit length. Only a dedicated image fact
    # can supply it, never a search seed, a suggested phrase or the title.
    lengths = [re.sub(r'\s+', '', row['value']) for row in facts
               if row['name'] in ('长度', '裙长', '衣长')]
    if any(re.search(r'及踝|及地|长裙|到脚踝|接近脚踝', value) for value in lengths):
        supported.add('maxi')
    if (any(re.search(r'短裙|迷你|及膝|中长裙|膝上|膝盖|小腿中|膝下|中裙', s) for s in values)
            or any(re.search(r'疑似|可能|不|无|未|非|或|模糊|难以|无法|看似|未知|待确认|[?？]', s)
                   for s in lengths)
            or any(re.search(r'\b(?:mini|midi|short dress|knee|calf length|'
                             r'(?:not|no|non|without) (?:a )?(?:maxi|ankle length))\b', s)
                   for s in [*english, profile['fit'].casefold().replace('-', ' ')])):
        supported.discard('maxi')
    patterns = [r['value'] for r in facts if r['name'] in ('图案', '花型', '印花')]
    if (any(re.search(r'花卉|花朵|碎花', s) for s in patterns)
            and not any(re.search(r'无|非|未|不|疑似|纯色|素色', s) for s in patterns)
            and any(re.search(r'\bfloral\b', s) for s in english)
            and not any(re.search(r'\b(?:non|not|no|without) floral\b', s) for s in english)):
        supported.add('floral')
    return supported


def parse_term(text: str, supported: set[str]) -> tuple[tuple[str, ...], str]:
    try:
        words = _normalized(text).split()
    except ValueError:
        return (), 'invalid_text'
    if len(text) > 120 or not re.fullmatch(r'[A-Za-z -]+', text):
        return (), 'invalid_text'
    if contains_color_or_size(text, 'en-US'):
        return (), 'color_size'
    if (sum(w in ('dress', 'dresses') for w in words) != 1
            or re.search(r'\bdress(?:es)? shirt\b', ' '.join(words))
            or set(words) & {'pants', 'skirt', 'set', 'shorts', 'top', 'blouse'}):
        return (), 'category'
    attrs = set()
    while words:
        if words[0] in ('dress', 'dresses'):
            words.pop(0)
            continue
        if words[0] == 'floral' and 'floral' in supported:
            attrs.add(words.pop(0))
            continue
        phrase = ' '.join(words[:2])
        if phrase not in _PHRASES:
            phrase = words[0]
        if phrase not in _PHRASES:
            conflict = words[0] in ('long', 'sleeveless', 'mini', 'midi', 'no', 'not', 'without')
            return (), 'contradiction' if conflict else 'unsupported'
        attrs.add(_PHRASES[phrase])
        del words[:len(phrase.split())]
    if not attrs <= supported:
        return (), 'contradiction'
    return tuple(sorted(attrs)), ''


def _archive(context, ref, rows):
    artifact = context['artifacts'].get(ref)
    snapshot = context['snapshot']
    if (not isinstance(artifact, dict) or str(artifact.get('artifact_id')) != ref
            or artifact.get('company_id') != snapshot['company_id']
            or artifact.get('case_id') != snapshot['case_id']
            or not isinstance(artifact.get('payload'), dict)
            or canonical_hash(artifact['payload']) != artifact.get('digest')):
        raise ValueError('Research artifact mismatch')
    data = artifact['payload']
    if not isinstance(data.get(rows), list) or not isinstance(data.get('evidence'), list):
        raise ValueError('Missing research evidence')
    ids = {r['id'] for r in data['evidence'] if isinstance(r, dict) and isinstance(r.get('id'), str)}
    if len(ids) != len(data['evidence']) or '' in ids:
        raise ValueError('Invalid research evidence')
    for row in data[rows]:
        refs = row.get('evidence_ids') if isinstance(row, dict) else None
        if not isinstance(refs, list) or not refs or not all(isinstance(i, str) and i in ids for i in refs):
            raise ValueError('Unbound research evidence')
    return artifact


def verified_archives(record, claim, site):
    context = record['context']
    snap = context['snapshot']
    payload = claim['payload']
    if (record.get('payload') != payload or snap['snapshot_id'] != claim['snapshot_id']
            or snap['company_id'] != claim['company_id'] or payload.get('site_id') != site
            or snap['payload'].get('site_id') != payload['site_id']):
        raise ValueError('Research snapshot mismatch')
    facts = _archive(context, payload.get('facts_artifact_id'), 'facts')
    words = _archive(context, payload.get('keywords_artifact_id'), 'keywords')
    images = {f'image:{i}' for i in snap['payload'].get('source_image_artifact_ids', [])}
    visual = [row for row in facts['payload']['facts'] if row.get('category') == 'visual']
    verified = keyword_visual_facts(facts)
    if len(verified) != len(visual) or any(not set(r['evidence_ids']) <= images for r in visual):
        raise ValueError('Visual facts lack source image evidence')
    proofs = {e['id']: e.get('source') for e in facts['payload']['evidence']}
    for ref in {i for row in visual for i in row['evidence_ids']}:
        key = ref.removeprefix('image:')
        artifact = context['artifacts'].get(key) or {}
        if (artifact.get('case_id') != snap['case_id'] or artifact.get('company_id') != claim['company_id']
                or proofs[ref] != f"artifact:{key}:sha256:{artifact.get('digest')}"):
            raise ValueError('Research source image digest mismatch')
    status = words['payload'].get('status')
    keywords = words['payload']['keywords']
    if status not in ('complete', 'partial', 'empty') or (status == 'empty') != (not keywords):
        raise ValueError('Invalid keyword status')
    return facts, words, verified


def research_inputs(record: dict, claim: dict, profile: dict, *, revision=3) -> dict:
    if type(revision) is not int or revision not in (1, 2, 3):
        raise ValueError('Unknown SHEIN keyword revision')
    facts, words, verified = verified_archives(record, claim, 'SHEIN_US')
    supported = _supported(verified, profile, revision)
    accepted, rejected = [], []
    keywords = words['payload']['keywords']
    for i, row in enumerate(keywords, 1):
        text = row.get('text')
        attrs, reason = parse_term(text, supported)
        if reason:
            rejected.append(dict(index=i, reason=reason))
        else:
            accepted.append(dict(index=i, text=text.strip(), attributes=list(attrs)))
    return dict(artifact_id=words['artifact_id'], digest=words['digest'], facts_digest=facts['digest'],
                attributes=sorted(supported), accepted=accepted, rejected=rejected)


_SLOTS = (
    'button front shirt dress', 'button front maxi dress', 'short sleeve belted shirt dress',
    'collared shirt dress', 'belted maxi dress', 'A-line maxi dress',
    'short sleeve maxi dress', 'maxi dress',
)


def _cover(accepted, target):
    """Smallest supporting set, breaking ties by original research order."""
    paths = {frozenset(): ()}
    for row in accepted:
        useful = target.intersection(row['attributes'])
        if not useful:
            continue
        for attrs, indices in list(paths.items()):
            combined = attrs | useful
            key = indices + (row['index'],)
            old = paths.get(combined)
            if old is None or (len(key), key) < (len(old), old):
                paths[combined] = key
    return list(paths[target]) if target else [accepted[0]['index']]


def dress_queries(inputs: dict, ranked: list[dict], profile: dict) -> list[dict]:
    from .visual_profile import matches_plan_queries

    accepted = inputs['accepted']
    supported = set(inputs['attributes']) & {a for r in accepted for a in r['attributes']}
    if not supported & {'shirt', 'button'}:
        return []
    observed = {}
    for row in sorted(ranked, key=lambda r: (r['position'], r.get('observed_text') or r['text'])):
        text = row.get('observed_text') or row['text']
        attributes, reason = parse_term(text, supported)
        if not reason and row['source'] == 'platform_suggestion':
            observed.setdefault(attributes, (text, row['position']))

    def render(template):
        attrs, reason = parse_term(template, supported)
        if reason:
            return None
        same = [r for r in accepted if tuple(r['attributes']) == attrs]
        # The final length-only slot deliberately drops the precise ankle qualifier.
        if attrs == ('maxi',):
            same = [r for r in same if _normalized(r['text']) in ('maxi dress', 'maxi dresses')]
        if same:
            best = min(same, key=lambda r: (len(r['text'].split()), r['index']))
            text, origin, indices = best['text'], 'keyword', [best['index']]
        else:
            indices = _cover(accepted, frozenset(attrs))
            text, origin = template, 'combined' if len(indices) > 1 else 'relaxed'
        row = dict(text=text, source='image_fallback', added_attributes=[])
        if attrs in observed:
            original, position = observed[attrs]
            row.update(text=original, source='platform_suggestion', observed_text=original, position=position)
            origin = 'observed'
        row['audit'] = dict(origin=origin, keyword_indices=indices, attributes=list(attrs), slot=template)
        return row

    rows = [row for template in _SLOTS if (row := render(template))]
    structure = 'shirt dress' if 'shirt' in supported else 'button front dress'
    modifiers = ('belted', 'short sleeve', 'A-line', 'floral')
    extras = ['button front dress', *(f'{m} {structure}' for m in modifiers),
              *(f'{m} dress' for m in modifiers)]
    for template in extras:
        if len(rows) < 3 and (row := render(template)):
            rows.append(row)
    if len(rows) < 3:
        return []
    direct = next((i for i, r in enumerate(rows) if r['audit']['origin'] in ('keyword', 'observed')
                   and {'shirt', 'button'}.intersection(r['audit']['attributes'])), None)
    if direct is None:
        return []
    if direct >= 3:
        rows[2], rows[direct] = rows[direct], rows[2]
    rows.append(render('dress'))
    first = {row['text']: row for row in rows[:3]}
    if not matches_plan_queries(profile, 'shein-home-v1', list(first)):
        seeds = profile['query_seeds']
        if set(first) != set(seeds):
            return []
        rows[:3] = [first[text] for text in seeds]
    return rows
