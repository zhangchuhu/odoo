"""Separate garment composition from independently visible lengths."""
import re

from .visual_v2_rules import _value


LEGACY_VERSION = 'skirt-set-v2'
VERSION = 'skirt-set-v5'
VERSIONS = (LEGACY_VERSION, 'skirt-set-v3', 'skirt-set-v4', VERSION)
CATEGORY = 'womens_skirt_set'
COMPONENT_TYPES = (
    (r'\b(vest|waistcoat)\b', 'vest'),
    (r'\b(kaftan|caftan)\b', 'kaftan'),
    (r'\b(skirt|skirts)\b', 'skirt'),
    (r'\b(pants|trousers|shorts)\b', 'pants'),
    (r'\b(top|blouse|shirt|sweater|pullover|camisole|tee)\b', 'top'),
    (r'\b(dress)\b', 'dress'),
)


def words(value):
    return re.sub(r'[^a-z0-9]+', ' ', value.casefold()).strip() if isinstance(value, str) else ''


def component_evidence(value):
    if not value:
        return None, None
    parts = value if isinstance(value, list) else re.split(r',|\+|\band\b', value, flags=re.I)
    tokens = [words(part) for part in parts if words(part)]
    pieces = [next((kind for pattern, kind in COMPONENT_TYPES if re.search(pattern, part)), None)
              for part in tokens]
    if not pieces or None in pieces:
        return None, None
    top = next((part for part, kind in zip(tokens, pieces) if kind == 'top'), '')
    if re.search(r'\b(crop|cropped|waist length)\b', top):
        top_length = 'cropped'
    elif re.search(r'\b(hip length|regular length|longline|tunic length|long top)\b', top):
        top_length = 'regular_or_long'
    else:
        top_length = None
    return sorted(pieces), top_length


def garment_length(value, dimension, *, current=False):
    label = words(value)
    if dimension == 'skirt':
        options = {'mini': ('mini', 'above knee', 'short'), 'midi': ('midi', 'mid calf'),
                   'knee': ('knee length', 'at knee'), 'long': ('long', 'maxi', 'ankle length', 'floor length')}
    else:
        options = {'sleeveless': ('sleeveless', 'no sleeve'), 'short': ('short', 'cap sleeve'),
                   'three_quarter': ('three quarter', '3 4'), 'long': ('long', 'full length')}
    if current:
        # Match specific endpoints before general words such as "knee".
        if dimension == 'skirt':
            options = {'mini': options['mini'] + ('above the knee',),
                       'midi': options['midi'] + ('below knee', 'below the knee', 'calf length'),
                       'long': options['long'] + ('ankle', 'floor'),
                       'knee': options['knee'] + ('knee',)}
        else:
            options['three_quarter'] += ('three quarters',)
            options['half'] = ('half', 'elbow',)
    return next((kind for kind, aliases in options.items()
                 if any(re.search(r'\b' + re.escape(alias) + r'\b', label) for alias in aliases)), None)


def observed(profile, *, current=False):
    values = {name: _value(value) for name, value in profile.items()}
    pieces, top_length = component_evidence(values['components'])
    category = words(values['category'])
    if category in ('women s skirt set', 'womens skirt set', 'women skirt set'):
        category = CATEGORY
    elif category == 'skirt set':
        category = None  # A broad category alone does not establish who it is for.
    structure = words(values['structure'])
    if structure in ('two piece', 'two pieces', 'separate top and skirt', 'separate pieces'):
        structure = 'two_piece'
    return dict(category=category or None, components=pieces, piece_count=len(pieces) if pieces else None,
                top_length=top_length, skirt_length=garment_length(values['length'], 'skirt', current=current),
                sleeve_length=garment_length(values['sleeve_length'], 'sleeve', current=current),
                shoulders=words(values['shoulders']) or None, structure=structure or None,
                silhouette=words(values['silhouette']) or None, fit=words(values['fit']) or None)


def excluded_length_label(label,version):
    if version in ('skirt-set-v4', VERSION) and re.search(
            r'\b(crop(?:ped)?|longline|(?:waist|hip|regular|tunic) length|'
            r'(?:short|long) (?:top|blouse|shirt|sweater|pullover|tee)|top length)\b', words(label)):
        return True
    if version == VERSION:
        return False
    return re.search(r'\b(mini|midi|maxi|above knee|mid calf|(?:knee|ankle|floor|calf) length|'
                     r'(?:short|long) skirt|skirt length)\b', words(label)) is not None


def compare_skirt_set(source, candidate, source_secondary, candidate_secondary, source_style, candidate_style, *, version):
    before, after = (observed(profile, current=version == VERSION) for profile in (source, candidate))
    if version in ('skirt-set-v3', 'skirt-set-v4'):
        del before['skirt_length']
    if version in ('skirt-set-v4', VERSION):
        del before['top_length']
    required = ('category', 'components', 'piece_count', 'top_length', 'skirt_length', 'sleeve_length', 'structure')
    matches, differences, unknown = [], [], []
    for field, expected in before.items():
        if expected is None and field not in ('category', 'components', 'piece_count'):
            continue
        actual = after[field]
        if expected is None or actual is None:
            unknown.append(field)
        elif actual == expected:
            matches.append(field)
        else:
            differences.append(field)
    reasons = [field + '_mismatch' for field in required if field in differences]
    missing = [field + '_unverified' for field in required if field in unknown]
    primary = sum(field in matches for field in ('top_length','skirt_length','sleeve_length','shoulders','structure','silhouette','fit'))
    shared_secondary = set(source_secondary or ()) & set(candidate_secondary or ())
    shared_style = (set(source_style or ()) & set(candidate_style or ())) - {'modern','simple','all_occasions','everyday'}
    if version != LEGACY_VERSION:
        shared_secondary = {label for label in shared_secondary if not excluded_length_label(label,version)}
        shared_style = {label for label in shared_style if not excluded_length_label(label,version)}
    secondary = len(shared_secondary)
    style = len(shared_style)
    level = ('reject' if reasons else 'review' if missing else 'highly_similar' if primary >= 3 and secondary
             else 'competitor' if primary else 'broad_competitor')
    return dict(level=level, matches=matches, differences=differences, unknown=unknown,
                primary_matches=primary, secondary_matches=secondary, style_matches=style,
                conflicts=len(differences), reason_codes=reasons + missing)
