"""Evidence-bound English search terms for the SHEIN shirt dress pilot."""
import re

from .domain import canonical_hash
from .handlers import keyword_visual_facts
from .home_suggestions import _normalized
from .query_terms import contains_color_or_size

# Positive evidence must occur independently in both the image observations
# and the validated profile. Never derive features from suggested queries.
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


def _supported(facts, profile):
    values = [re.sub(r'\s+', '', row['value'].lower()) for row in facts]
    if not any(row['name'] in ('服装类别', '类别', 'category') and
               row['value'].casefold() in ('dress', '连衣裙') for row in facts):
        return set()
    fields = [*profile['selling_point_codes'], *profile['construction'],
              *profile['defining_features'], profile['subtype'], profile['silhouette']]
    english = [re.sub(r'[-_ ]+', ' ', field.casefold()) for field in fields]
    supported = set()
    for name, (cn, en) in _FEATURES.items():
        pattern = rf'\b(?:{en})\b'
        if not any(re.search(cn, s) for s in values) or not any(re.search(pattern, s) for s in english):
            continue
        if (any(re.search(rf'(?:不含|非|无|没有|未见|无明显)(?:{cn})', s) for s in values)
                or any(re.search(rf'\b(?:no|not|without) (?:a )?{pattern}', s) for s in english)):
            continue
        if name in _CONFLICTS:
            other_cn, other_en = _CONFLICTS[name]
            if any(re.search(other_cn, s) for s in values) or any(
                    re.search(rf'\b(?:{other_en})\b', s) for s in english):
                continue
        supported.add(name)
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
            or set(words) & {'pants', 'skirt', 'set', 'shorts', 'top', 'blouse'}):
        return (), 'category'
    attrs = set()
    while words:
        if words[0] in ('dress', 'dresses'):
            words.pop(0)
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


def research_inputs(record: dict, claim: dict, profile: dict) -> dict:
    context = record['context']
    snap = context['snapshot']
    payload = claim['payload']
    if (record.get('payload') != payload or snap['snapshot_id'] != claim['snapshot_id']
            or snap['company_id'] != claim['company_id'] or payload.get('site_id') != 'SHEIN_US'
            or snap['payload'].get('site_id') != payload['site_id']):
        raise ValueError('Research snapshot mismatch')
    facts = _archive(context, payload.get('facts_artifact_id'), 'facts')
    words = _archive(context, payload.get('keywords_artifact_id'), 'keywords')
    images = {f'image:{i}' for i in snap['payload'].get('source_image_artifact_ids', [])}
    visual = [row for row in facts['payload']['facts'] if row.get('category') == 'visual']
    verified = keyword_visual_facts(facts)
    if len(verified) != len(visual) or any(not set(r['evidence_ids']) <= images for r in visual):
        raise ValueError('Visual facts lack source image evidence')
    supported = _supported(verified, profile)
    accepted, rejected = [], []
    status = words['payload'].get('status')
    keywords = words['payload']['keywords']
    if status not in ('complete', 'partial', 'empty') or (status == 'empty') != (not keywords):
        raise ValueError('Invalid keyword status')
    for i, row in enumerate(keywords, 1):
        text = row.get('text')
        attrs, reason = parse_term(text, supported)
        if reason:
            rejected.append(dict(index=i, reason=reason))
        else:
            accepted.append(dict(index=i, text=text.strip(), attributes=list(attrs)))
    return dict(artifact_id=words['artifact_id'], digest=words['digest'], facts_digest=facts['digest'],
                attributes=sorted(supported), accepted=accepted, rejected=rejected)
