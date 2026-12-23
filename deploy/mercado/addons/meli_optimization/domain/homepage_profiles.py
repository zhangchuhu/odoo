"""Category-specific observations shared by the collector and the server."""
import re

from . import visual_ranking as vr

TOPS = 'top shirt blouse vest'
BOTTOMS = 'pants shorts skirt'
CATEGORIES = {
    'dress.v1': 'dress',
    'pants_set.v1': 'womens_pants_set womens_shorts_set pants_set shorts_set',
    'skirt_set.v1': 'womens_skirt_set skirt_set',
    'top.v1': TOPS,
    'bottom.v1': BOTTOMS,
}
SET = dict(top_shape=15, collar=10, sleeve_length=10, waist=10, texture=10, pattern=5, style=5)
WEIGHTS = {
    'pants_set.v1': dict(SET, pants_shape=20, pants_length=15),
    'skirt_set.v1': dict(SET, skirt_shape=20, skirt_length=15),
    'top.v1': dict(silhouette=20, collar=20, sleeve_length=15, sleeve_shape=5,
                   top_length=10, closure=10, texture=10, pattern=5, style=5),
    'bottom.v1': dict(bottom_shape=25, bottom_length=20, waist=15, fit=10, closure=5,
                      texture=10, pattern=10, style=5),
}
HARD = {
    'pants_set.v1': ('category', 'piece_count', 'top_type', 'bottom_type'),
    'skirt_set.v1': ('category', 'piece_count', 'top_type', 'bottom_type', 'skirt_length'),
    'top.v1': ('category', 'sleeve_length'),
    'bottom.v1': ('category', 'bottom_length'),
}
PANTS = 'wide_leg straight skinny tapered flared bootcut cargo palazzo jogger loose fitted'
SKIRTS = 'a_line pencil straight pleated flared mermaid wrap bodycon'
OPTIONS = dict(vr.OPTIONS, category=' '.join(CATEGORIES.values()) + ' jumpsuit coat set',
               piece_count='one two three', top_type=TOPS, bottom_type=BOTTOMS,
               top_shape=vr.OPTIONS['silhouette']+' loose fitted cropped oversized',
               pants_shape=PANTS, pants_length='short knee cropped ankle long',
               skirt_shape=SKIRTS, skirt_length=vr.OPTIONS['length'],
               top_length='cropped regular long tunic', bottom_shape=PANTS+' '+SKIRTS,
               bottom_length='short mini knee midi cropped ankle long',
               closure=vr.OPTIONS['closure']+' none elastic drawstring', collar=vr.OPTIONS['collar']+' none',
               silhouette=vr.OPTIONS['silhouette']+' loose fitted oversized')


def resolve_profile(category, components=None):
    if isinstance(components, dict):
        components = components.get('value')
    if isinstance(components, list) and len(components) > 1 and category in (TOPS+' '+BOTTOMS+' dress').split():
        raise ValueError('source_review_required: components')
    return next((key for key, values in CATEGORIES.items() if category in values.split()), None)


def fields(profile):
    if profile == 'dress.v1':
        return set(vr.OPTIONS)
    if profile not in WEIGHTS:
        raise ValueError('Unknown homepage profile')
    return set(WEIGHTS[profile]).union(HARD[profile], {'top_length'} if profile.endswith('_set.v1') else set())


def normalize_observation(profile, raw):
    keys = fields(profile)
    if not isinstance(raw, dict) or raw.keys() - keys:
        raise ValueError('Invalid apparel observations')
    result = {}
    for key in sorted(keys):
        result[key] = _normalize_field(key, raw.get(key))
    return result


def _normalize_field(key, value):
    if isinstance(value, dict):
        if value.get('status') == 'not_applicable' and value.get('value') is None:
            return dict(status='not_applicable', value=None)
        value = value.get('value') if value.get('status') == 'known' else None
    value = re.sub(r'[\s/-]+', '_', value.strip().lower()) if isinstance(value, str) else ''
    value = vr.ALIASES.get('length' if key == 'skirt_length' else key, {}).get(value, value)
    known = value in OPTIONS[key].split()
    return dict(status='known' if known else 'unknown', value=value if known else None)


SET_BY_BOTTOM = {name: f'womens_{name}_set' for name in BOTTOMS.split()}


def canonical_set_features(features):
    """Only refine a set label supported by the candidate's own components."""
    result = dict(features)
    category, top, bottom = (_normalize_field(k, features.get(k))['value']
                             for k in ('category', 'top_type', 'bottom_type'))
    if category == 'set' or (top and bottom and category == f'{bottom}_set'):
        code = SET_BY_BOTTOM.get(bottom) if top else None
        result['category'] = (_normalize_field('category', code)
                              if isinstance(features['category'], dict) else code)
    return result


IGNORED_SET_FIELDS = {
    'skirt_set.v1': ('sleeve_length', 'skirt_length'),
    'pants_set.v1': ('sleeve_length',),
}


def source_covered(profile, weights_version, source_weight):
    from .global_pool import SET_RULES, STRUCTURE
    possible = 100
    if weights_version == SET_RULES:
        possible = sum(w for k, w in STRUCTURE[profile].items() if k not in IGNORED_SET_FIELDS[profile])
    return source_weight * 100 >= possible * 70


def _unknown_count(raw):
    return raw.get('piece_count') in (None, {'status': 'unknown', 'value': None})


def score(profile, source, candidate, level, *, weights_version='legacy', platform=None):
    from .global_pool import SET_RULES, STRUCTURE, WEIGHTS as version
    weights = {'legacy': WEIGHTS, version: STRUCTURE, SET_RULES: STRUCTURE}[weights_version][profile]
    ignored = ()
    if weights_version == SET_RULES:
        if platform != 'shein-us' or profile not in IGNORED_SET_FIELDS:
            raise ValueError('Unexpected set scoring rules')
        ignored = IGNORED_SET_FIELDS[profile]
        candidate = canonical_set_features(candidate)
    a, b = normalize_observation(profile, source), normalize_observation(profile, candidate)
    conflicts, unknown, parts = [], [], {}
    total = comparable = matched = 0
    for key in a:
        if key in ignored:
            continue
        x, y = a[key]['value'], b[key]['value']
        status = 'unknown' if not x or not y else 'match' if x == y else 'difference'
        parts[key] = dict(source=x, candidate=y, status=status)
        if key in HARD[profile]:
            if status == 'difference':
                conflicts.append(key)
            elif status == 'unknown':
                # Keep the observation unknown. Only an explicit incompatible
                # count conflicts with a SHEIN set. Invalid values still need review.
                optional = (key == 'piece_count' and platform == 'shein-us'
                            and (x or _unknown_count(source)) and (y or _unknown_count(candidate)))
                if not optional:
                    unknown.append(key)
        if x:
            weight = weights.get(key, 0)
            total += weight
            if y:
                comparable += weight
                if x == y:
                    matched += weight
    for item in (a, b):
        category = item['category']['value']
        if category and resolve_profile(category) != profile:
            conflicts.append('category')
        if 'piece_count' in item:
            bottom = item['bottom_type']['value']
            if item['piece_count']['value'] not in (None, 'two'):
                conflicts.append('piece_count')
            if bottom and ((bottom == 'skirt') != (profile == 'skirt_set.v1')
                           or 'shorts' in (category or '') and bottom != 'shorts'):
                conflicts.append('bottom_type')
            if profile == 'pants_set.v1':
                length = item['pants_length']['value']
                if length in ('short', 'cropped', 'ankle', 'long') and bottom and (length == 'short') != (bottom == 'shorts'):
                    conflicts.append('pants_length')
    critical = {'pants_set.v1': ('pants_shape', 'pants_length'), 'skirt_set.v1': ('skirt_shape',),
                'top.v1': ('silhouette', 'collar'), 'bottom.v1': ('bottom_shape',)}
    unknown.extend(key for key in critical[profile] if parts[key]['status'] == 'unknown')
    if not source_covered(profile, weights_version, total):
        unknown.append('source_coverage')
    if comparable * 5 < total * 4:
        unknown.append('candidate_coverage')
    if level == 'reject':
        conflicts.append('hard_reject')
    elif level not in ('competitor', 'highly_similar', 'broad_competitor'):
        unknown.append('hard_review')
    tier = vr.grade(matched, total)
    eligibility = ('reject' if conflicts else 'review' if unknown else 'qualified'
                   if tier in ('very_high', 'high', 'similar') else tier)
    return dict(eligibility=eligibility, grade=tier, matched_weight=matched, comparable_weight=comparable,
                source_weight=total, visual=(1000000*matched+total//2)//(total or 1), parts=parts,
                reasons=list(dict.fromkeys(conflicts+unknown)))
