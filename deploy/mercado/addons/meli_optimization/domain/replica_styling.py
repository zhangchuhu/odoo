"""Version-one replica policy shared by the observer, renderer and Odoo.

An observation describes only the images it was given. Eligibility, voting,
identity policy and the actual per-panel permissions are derived server-side.
"""
from collections import Counter, defaultdict
from math import isfinite

SLOTS = ('shoes', 'bag', 'jewelry', 'hair', 'makeup', 'model')
ATTRIBUTES = dict(shoes=('shape', 'toe', 'heel', 'color', 'material'),
                  bag=('shape', 'size', 'color', 'material'), jewelry=('density',),
                  hair=('style',), makeup=('style',), model=('identity',))
DETAILS = dict(toe=('pointed', 'round', 'square', 'open'), heel=('flat', 'low', 'medium', 'high'),
               size=('small', 'medium', 'large'), material=('leather', 'suede', 'textile', 'woven', 'metallic'),
               shape=('pump', 'strappy', 'loafer', 'flat', 'sandal', 'sneaker', 'clutch', 'structured', 'soft', 'crossbody'),
               color=('ivory', 'beige', 'light_beige', 'black', 'champagne', 'neutral', 'light', 'tan', 'cream',
                      'muted', 'dark', 'bright'))
DISPLAY = ('person', 'hanger', 'flat', 'mannequin', 'product', 'detail', 'macro', 'chart', 'unknown')
FRAMING = ('full', 'half', 'back', 'partial', 'unknown')
FOCUS = ('outfit', 'detail', 'text', 'unknown')
VISIBILITY = ('visible', 'partial', 'off_frame', 'unknown')
OWNERS = ('prop', 'person', 'product', 'unknown')
CONFLICTS = ('none', 'series_identity_conflict', 'styling_role_conflict')
REVIEW = ('pass', 'unknown', 'identity_changed', *SLOTS[:-1])
LENGTHS = ('mini', 'short', 'knee', 'midi', 'maxi', 'floor')
PRODUCT = dict(category=('dress', 'set', 'top', 'skirt', 'trousers', 'jacket', 'jumpsuit', 'shorts'),
               temperature=('warm', 'cool', 'neutral'), brightness=('light', 'medium', 'dark'),
               lighting=('daylight', 'studio', 'evening'), silhouette=('fitted', 'straight', 'flared', 'loose'))
TAGS = dict(style=('romantic', 'formal', 'tailored', 'casual', 'resort', 'sport', 'floral', 'striped'),
            scene=('date', 'evening', 'work', 'daily', 'holiday', 'sport'),
            material=('lace', 'velvet', 'suiting', 'knit', 'cotton', 'linen', 'denim', 'satin', 'jersey'),
            length=LENGTHS)
# Each shoe/bag is an observed combination. Never synthesize a combination
# from independently winning shape and color votes.
LOOKS = dict(
    shoes=('ivory_pointed', 'beige_strappy', 'black_heel', 'champagne_heel', 'neutral_loafer',
           'light_flat', 'tan_sandal', 'cream_sandal', 'muted_sneaker', 'canvas_sneaker'),
    bag=('light_beige_small', 'black_clutch', 'neutral_structured', 'light_soft', 'plain_woven', 'plain_crossbody'),
    jewelry=('studs', 'one_accent', 'fine_metal', 'minimal'),
    hair=('low_bun', 'soft_waves', 'clean_updo', 'low_ponytail', 'straight', 'relaxed', 'tied'),
    makeup=('warm_natural', 'eye_accent', 'natural', 'sheer'),
)
# Compatible alternatives, in preference order within each occasion.
OPTIONS = {
    'date': ((0, 1), (0,), (0,), (0, 1), (0, 2)),
    'evening': ((2, 3), (1,), (1,), (2,), (1,)),
    'work': ((4, 0), (2,), (2,), (3, 4), (2,)),
    'daily': ((5, 0), (3, 0), (3,), (5,), (2,)),
    'holiday': ((6, 7), (4, 0), (3,), (1,), (3,)),
    'sport': ((8, 9), (5,), (3,), (6,), (2,)),
}


def parse_mode(value):
    if value not in ('strict', 'coordinate', 'restyle'):
        raise ValueError('Invalid styling mode')
    return value


def _require(valid):
    if not valid:
        raise ValueError('Invalid styling evidence')


def _fields(value, allowed):
    _require(isinstance(value, dict) and value.keys() <= set(allowed))


def validate_product(product):
    _fields(product, (*PRODUCT, *TAGS, 'locked'))
    for key, values in PRODUCT.items():
        _require(product.get(key, 'unknown') in (*values, 'unknown'))
    for key, values in {**TAGS, 'locked': SLOTS}.items():
        tags = product.get(key, [])
        _require(isinstance(tags, list) and len(tags) <= len(values)
                 and all(tag in (*values, 'unknown') for tag in tags))
    return product


def _validate_scene(scene, ids):
    flags = ('matched', 'adult', 'clear_front', 'thematic_face')
    _fields(scene, ('target_id', 'panel', 'display', 'framing', 'focus', 'role', 'slots', 'identity', *flags))
    _require(scene.get('target_id') in ids and scene.get('display') in DISPLAY
             and scene.get('framing') in FRAMING and scene.get('focus') in FOCUS
             and scene.get('identity', 'unknown') in ('same', 'different', 'unknown'))
    _require(all(type(scene.get(k, False)) is bool for k in flags))
    _require(all(type(scene.get(k)) is int and 0 <= scene[k] <= 99 for k in ('panel', 'role')))
    _require((scene['display'] == 'person') == (scene['role'] > 0))
    _fields(scene.get('slots'), SLOTS)
    for name, entry in scene['slots'].items():
        _fields(entry, ('visibility', 'owner', 'evidence', 'value', 'attributes', 'details'))
        _require(entry.get('evidence') == scene['target_id']
                 and entry.get('visibility') in VISIBILITY and entry.get('owner') in OWNERS
                 and entry.get('value', 'unknown') in (*LOOKS.get(name, ()), 'unknown'))
        attrs = entry.get('attributes', [])
        _require(isinstance(attrs, list) and all(a in ATTRIBUTES[name] for a in attrs)
                 and len(set(attrs)) == len(attrs))
        details = entry.get('details', {})
        _fields(details, set(attrs).intersection(DETAILS))
        _require(all(v in DETAILS[k] for k, v in details.items()))


def validate_observations(value, target_ids):
    ids = list(map(str, target_ids))
    _fields(value, ('product', 'scenes', 'conflict', 'requires_uniformity', 'compatible_look'))
    validate_product(value.get('product'))
    _require(value.get('conflict', 'none') in CONFLICTS and all(
        type(value.get(key, False)) is bool for key in ('requires_uniformity', 'compatible_look')))
    scenes = value.get('scenes')
    _require(ids and isinstance(scenes, list) and len(scenes) <= 100 * len(ids))
    panels = defaultdict(list)
    for scene in scenes:
        _validate_scene(scene, ids)
        panels[scene['target_id'], scene['panel']].append(scene['role'])
    _require(set(ids) == {key[0] for key in panels} and len(set(ids)) == len(ids))
    for roles in panels.values():
        _require(roles == [0] or sorted(roles) == list(range(1, len(roles) + 1)))
    for target in ids:
        indices = sorted(i for t, i in panels if t == target)
        _require(indices == list(range(len(indices))))
    ordered = sorted(scenes, key=lambda s: (ids.index(s['target_id']), s['panel'], s['role']))
    return dict(value, scenes=ordered)


def validate_review(value, target_ids):
    _fields(value, ('items',))
    items = value.get('items')
    _require(isinstance(items, dict) and set(items) == set(map(str, target_ids)) and items
             and all(status in REVIEW for status in items.values()))
    return {'items': items}


def allowed_slots(mode, scene):
    if parse_mode(mode) == 'strict' or scene.get('focus') != 'outfit' or scene.get('framing') == 'unknown':
        return ()
    if scene['display'] in ('hanger', 'flat'):
        possible = SLOTS[:2]
    elif scene['display'] == 'person' and scene['framing'] != 'partial':
        possible = SLOTS
    else:
        return ()
    result = []
    for name in possible:
        entry = scene['slots'].get(name, {})
        owner = 'person' if name in ('hair', 'makeup', 'model') else 'prop'
        if (entry.get('owner') != owner or entry.get('visibility') not in ('visible', 'partial')
                or entry.get('evidence') != scene['target_id'] or not entry.get('attributes')):
            continue
        if name == 'model' and not (mode == 'restyle' and scene.get('adult') and scene.get('matched')):
            continue
        if scene['display'] == 'person' and (
            (name == 'shoes' and scene['framing'] == 'half') or
            (name == 'makeup' and scene['framing'] == 'back')
        ):
            continue
        result.append(name)
    return tuple(result)


def _anchor(scenes):
    people = [s for s in scenes if s['display'] == 'person']
    if any(s['display'] == 'unknown' for s in scenes):
        return None
    if any(s['role'] != 1 or 'model' not in allowed_slots('restyle', s) for s in people):
        return None
    eligible = [s for s in people if s.get('clear_front') and s['framing'] in ('full', 'half')
                and s['slots']['model']['visibility'] == 'visible']
    best = min(eligible, key=lambda s: s['framing'] != 'full', default=None)
    return best['target_id'] if best else None


def resolve_mode(requested, allow_restyle, observations):
    if parse_mode(requested) != 'coordinate':
        return requested, ''
    conflict = observations.get('conflict', 'none')
    if conflict == 'none':
        return requested, ''
    people = [s for s in observations['scenes'] if s['display'] == 'person']
    if conflict == 'series_identity_conflict':
        proven = len({s['target_id'] for s in people}) > 1 and any(s.get('identity') == 'different' for s in people)
    else:
        proven = conflict == 'styling_role_conflict' and any(s.get('thematic_face') for s in people)
    if (allow_restyle is True and proven and observations.get('requires_uniformity') is True
            and observations.get('compatible_look') is False and _anchor(observations['scenes'])
            and 'model' not in observations['product'].get('locked', [])):
        return 'restyle', conflict
    return requested, 'conflict_needs_review'


def _known(value):
    return value not in (None, '', 'unknown', 'off_frame')


def _tags(value):
    return [v for v in (value if isinstance(value, list) else [value]) if _known(v)]


def _score(product, row):
    other = row.get('observations', {}).get('product', row)
    if not _known(product.get('category')) or product['category'] != other.get('category'):
        return {}
    scores = {'category': 20}
    for key, weight in (('style', 20), ('material', 15), ('scene', 10)):
        a, b = _tags(product.get(key)), _tags(other.get(key))
        scores[key] = weight * (1 if a and b and a[0] == b[0] else .5 if set(a) & set(b) else 0)
    scores['palette'] = 7.5 * sum(_known(product.get(key)) and product[key] == other.get(key)
                                   for key in ('temperature', 'brightness'))
    left, right = product.get('length', []), other.get('length', [])
    scores['length'] = 0
    if left and len(left) == len(right):
        scores['length'] = min(max(0, 10 - abs(LENGTHS.index(a) - LENGTHS.index(b)) * 5)
                               if a in LENGTHS and b in LENGTHS else 0 for a, b in zip(left, right))
    scores['market'] = 10 * row.get('market', 0)
    return scores


def similarity(product, row):
    return sum(_score(product, row).values())


def _market_scores(rows):
    pools = defaultdict(list)
    for row in rows:
        row['market'] = 0
        age = row.get('age_days')
        if row.get('platform') and type(age) is int and age >= 0:
            pools[row['platform'], 0 if age <= 30 else 1 if age <= 90 else 2].append(row)
    for pool in pools.values():
        if len(pool) < 10:
            continue
        for metric, weight in (('sales', .5), ('rating', .25), ('reviews', .25)):
            ranked = sorted((r for r in pool if type(r.get(metric)) in (float, int)
                             and isfinite(r[metric]) and r[metric] >= 0), key=lambda r: r[metric])
            if len(ranked) < 2:
                continue
            start = 0
            while start < len(ranked):
                end = start + 1
                while end < len(ranked) and ranked[end][metric] == ranked[start][metric]:
                    end += 1
                percentile = (start + end - 1) / (2 * (len(ranked) - 1))
                for row in ranked[start:end]:
                    row['market'] += weight * percentile
                start = end


def top_groups(product, rows):
    """Input is the authorized, complete pool. Rank before limiting to 20."""
    latest = {}
    for row in sorted(rows, key=lambda r: r['id']):
        if row.get('source') and row.get('digests'):
            latest[row['source']] = dict(row)
    excluded = set(product.get('digests', ()))
    pool = [r for r in latest.values() if r['source'] != product.get('source')
            and not excluded.intersection(r['digests'])
            and r['observations']['product'].get('category') == product.get('category')]
    _market_scores(pool)
    ranked = []
    for row in pool:
        scores = _score(product, row)
        if sum(scores.values()) >= 60:
            ranked.append(dict(row, scores=scores, score=sum(scores.values())))
    selected, seen = [], set()
    for row in sorted(ranked, key=lambda r: (-r['score'], r['id'])):
        if not seen.intersection(row['digests']):
            selected.append(row)
            seen.update(row['digests'])
            if len(selected) == 20:
                break
    return selected


def attribute_consensus(rows, field):
    counts = Counter(row[field] for row in rows if _known(row.get(field)))
    n = sum(counts.values())
    value, votes = counts.most_common(1)[0] if n else (None, 0)
    if n < 3:
        strength = 'insufficient'
    elif votes * 5 < n * 3:
        strength = 'split'
    else:
        strength = 'normal' if n >= 10 else 'weak'
    return dict(value=value if strength in ('normal', 'weak') else None,
                total=n, votes=votes, strength=strength, excluded=len(rows) - n)


def _most_visible(scenes, name, options):
    # Counter breaks ties by first occurrence, so put complete views first.
    values = []
    for scene in sorted(scenes, key=lambda s: s['framing'] != 'full'):
        item = scene['slots'].get(name, {})
        if (item.get('visibility') == 'visible' and item.get('value') in options
                and name in allowed_slots('coordinate', scene)):
            values.append(item['value'])
    return Counter(values).most_common(1)[0][0] if values else None


def _sample(scenes, name, values):
    sample = {name: _most_visible(scenes, name, values)}
    if name not in ('shoes', 'bag'):
        return sample
    counts = defaultdict(Counter)
    for scene in sorted(scenes, key=lambda s: s['framing'] != 'full'):
        if name not in allowed_slots('coordinate', scene):
            continue
        item = scene['slots'][name]
        details = item.get('details', {}).copy()
        if 'color' in item['attributes'] and item.get('value') in values:
            color = item['value'].rsplit('_', 1)[0]
            if color in DETAILS['color']:
                details.setdefault('color', color)
        for key, value in details.items():
            counts[name + '.' + key][value] += 1
    sample.update({k: counter.most_common(1)[0][0] for k, counter in counts.items()})
    return sample


def choose_look(product, scenes, examples, mode):
    parse_mode(mode)
    locked = set(product.get('locked', ()))
    locked.update(name for scene in scenes for name, entry in scene['slots'].items()
                  if entry['owner'] == 'product')
    anchor = _anchor(scenes) if mode == 'restyle' and 'model' not in locked else None
    by_target, permitted = {}, set()
    for scene in scenes:
        permitted_here = [name for name in allowed_slots(mode, scene)
                          if name not in locked and (name != 'model' or anchor)]
        permitted.update(permitted_here)
        panel = {k: scene[k] for k in ('panel', 'display', 'framing', 'focus', 'role')}
        panel.update(allowed=permitted_here, visibility={
            name: scene['slots'].get(name, {}).get('visibility', 'unknown') for name in SLOTS},
            attributes={name: scene['slots'][name]['attributes'] for name in permitted_here})
        by_target.setdefault(scene['target_id'], []).append(panel)
    look, votes, origins = {}, {}, {}
    occasion = next(iter(_tags(product.get('scene'))), None)
    for index, (name, values) in enumerate(LOOKS.items()):
        if name not in permitted:
            continue
        options = tuple(values[i] for i in OPTIONS[occasion][index]) if occasion in OPTIONS else values
        original = _most_visible(scenes, name, options)
        sample = [_sample(row['observations']['scenes'], name, values) for row in examples]
        votes[name] = vote = attribute_consensus(sample, name)
        if name in ('shoes', 'bag'):
            for attr in ATTRIBUTES[name]:
                key = name + '.' + attr
                votes[key] = attribute_consensus(sample, key)
        if original:
            look[name], origins[name] = original, 'same_group'
        elif vote['value'] in options and (occasion or vote['strength'] == 'normal'):
            look[name], origins[name] = vote['value'], 'gallery_' + vote['strength']
        elif occasion in OPTIONS:
            look[name], origins[name] = options[0], 'occasion_' + occasion
        else:
            origins[name] = 'keep_unknown'
    reasons = list(dict.fromkeys(origins.values()))
    reasons.extend(name + '_product' for name in SLOTS if name in locked)
    if not permitted:
        reasons.append('no_editable_slots')
    if mode == 'restyle' and not anchor:
        reasons.append('no_reliable_anchor')
    return dict(look=look, model_policy='replace' if anchor else 'keep', anchor_target_id=anchor,
                by_target=by_target, reasons=reasons, origins=origins, votes=votes,
                references=[{k: row[k] for k in ('id', 'scores', 'score') if k in row} for row in examples])


def make_look(mode, allow_restyle, observations, examples):
    ids = list(dict.fromkeys(s['target_id'] for s in observations['scenes']))
    data = validate_observations(observations, ids)
    effective, reason = resolve_mode(mode, allow_restyle, data)
    choice = choose_look(data['product'], data['scenes'], examples, effective)
    return dict(choice, effective_mode=effective, switch_reason=reason, styling_version=1,
                category=data['product'].get('category', 'unknown'))
