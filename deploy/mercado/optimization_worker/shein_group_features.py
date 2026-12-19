"""Controlled, evidence-bound vocabulary for V5. No attributes from search results."""
import re

from .visual_profile import CATEGORY_CODES
from . import mercado_group_terms as es

AUDIENCES = {'women': '女装|女士|女性', 'men': '男装|男士|男性',
             'girls': '女童', 'boys': '男童', 'baby': '婴儿|婴幼儿'}
STYLES = {'casual': '休闲', 'elegant': '优雅', 'boho': '波西米亚', 'party': '派对风',
          'sporty': '运动风', 'vintage': '复古', 'sexy': '性感', 'minimalist': '极简',
          'streetwear': '街头风'}
# axis, English phrase, evidence pattern, priority (zero denotes a core-only design)
RULES = {
    'shirt': ('subtype', 'shirt', r'shirt (?:collar|dress)|衬衫(?:式)?(?:尖?翻领|裙|连衣裙)', 0),
    'lace': ('texture', 'lace', r'lace|蕾丝', 0),
    'striped': ('pattern', 'striped', r'striped|stripes|条纹', 0),
    'floral': ('pattern', 'floral', r'floral|花卉|碎花', 0),
    'sequin': ('texture', 'sequin', r'sequins?|亮片', 0),
    'denim': ('texture', 'denim', r'denim|牛仔纹理', 0),
    'button_front': ('closure', 'button front', r'button (?:front|down)|前(?:中)?(?:单排纽扣|排扣|排纽扣|开扣)', 5),
    'maxi_length': ('length', 'maxi', r'maxi|ankle length|及踝|及地|(?<!中)长裙', 5),
    'mini_length': ('length', 'mini', r'mini|迷你裙?|短裙', 5),
    'midi_length': ('length', 'midi', r'midi|中长裙|及膝裙', 5),
    'wide_leg': ('cut', 'wide leg', r'wide leg|阔腿|宽腿', 5),
    'long_sleeve': ('sleeve', 'long sleeve', r'long sleeves?|长袖', 4),
    'short_sleeve': ('sleeve', 'short sleeve', r'short sleeves?|短袖', 4),
    'sleeveless': ('sleeve', 'sleeveless', r'sleeveless|无袖', 4),
    'v_neck': ('neck', 'v neck', r'v neck|v领', 3),
    'a_line': ('shape', 'a line', r'a line|a字', 3),
    'belted': ('waist', 'belted', r'belt(?:ed)?|腰带|系带收腰', 2),
    'slit': ('slit', 'slit', r'slit|开衩|开叉', 2),
    'ruched': ('detail', 'ruched', r'ruched|抽褶', 2),
}
NEGATIVE = re.compile(r'疑似|不确定|不清|未见|没有|不含|非|仿扣|假扣|无(?!袖)|\b(?:no|not|without|unclear)\b')


def _text(value):
    return re.sub(r'[-_\s]+', ' ', value.casefold()).strip()


def _matches(pattern, value):
    return re.search(r'(?<![a-z])(?:' + pattern + r')(?![a-z])', value)


def normalize_group_features(*, snapshot: dict, profile: dict, facts: dict, keywords: dict) -> dict:
    code = profile['category_code']
    if code not in CATEGORY_CODES:
        raise ValueError('Unknown garment category')
    category = code.removeprefix('womens_').replace('_', ' ')
    mx = snapshot.get('site_id') == 'MLM'

    def text(raw):
        value = _text(raw)
        return es.fold(value) if mx else value

    def negative(value):
        return NEGATIVE.search(value) or (mx and re.search(r'\b(?:sin(?! mangas?\b)|incierto|ningun[oa]?)\b',value))

    garment = text(snapshot.get('garment') or '')
    rows = [r for r in facts['facts'] if r.get('category') == 'visual']
    categories = [text(r['value']) for r in rows if r['name'] in ('服装类别','类别','category')]
    is_set = category.endswith(' set') or category == 'suit'
    components = {'pants':r'pants|trousers|长裤|阔腿裤|裤装|(?<!短)裤套装',
                  'shorts':r'shorts|短裤', 'skirt':r'skirt|半身裙|短裙|长裙'}
    for value in categories:
        if not negative(value):
            if mx:
                value = es.category_evidence(value)
            if code == 'dress' and _matches(r'top|blouse|上衣|半身裙|连体裤|短裤|夹克|外套',value):
                raise ValueError('Conflicting garment category')
            if is_set and category.endswith(' set') and any(
                    category != part+' set' and _matches(pattern,value)
                    for part,pattern in components.items()):
                raise ValueError('Conflicting set component')
            stated_set = bool(_matches(r'set|suit|套装|两件套', value))
            if ((stated_set and not is_set) or
                    (is_set and not stated_set and _matches(r'dress|连衣裙|单件', value)) or
                    (code == 'dress' and _matches(r'pants|shorts|裤装|长裤', value))):
                raise ValueError('Conflicting garment category')
    sources = [garment, *categories, *(text(r['value']) for r in rows
        if r['name'] in ('适用人群','目标人群','性别','audience'))]
    style_sources = [garment, *categories, *(text(r['value']) for r in rows
        if r['name'] in ('风格','主风格','服装风格','style'))]
    audiences = {a for a, cn in AUDIENCES.items() if any(
        _matches(a+'|'+cn+('|'+es.fold(es.AUDIENCES[a]) if mx else ''), s)
        for s in sources if not negative(s))}
    if code.startswith('womens_'):
        audiences.add('women')
    explicit = snapshot.get('search_audience')
    if explicit:
        if explicit not in AUDIENCES:
            raise ValueError('Invalid audience')
        audiences.add(explicit)
    if len(audiences) > 1 and (explicit or code.startswith('womens_')):
        raise ValueError('Conflicting audience')
    audience = next(iter(audiences)) if len(audiences) == 1 else None
    style = next((s for s in profile['style_codes'] if s in STYLES and
                  (s != 'sexy' or audience in ('women','men')) and
                  any(_matches(s+'|'+STYLES[s]+('|'+es.fold(es.STYLES[s][0]) if mx else ''), v)
                      for v in style_sources if not negative(v))), None)
    observations = [(part, 'profile') for part in
                    [*profile['selling_point_codes'], *profile.get('construction', []),
                     *profile.get('defining_features', []), profile.get('subtype',''), profile.get('silhouette','')]]
    observations.extend((row['value'], 'fact:'+str(i)) for i, row in enumerate(rows))
    axes = {}
    for raw, ref in observations:
        for part in re.split(r'[，,。；;]', text(raw)):
            if negative(part):
                continue
            for key, (axis, phrase, pattern, weight) in RULES.items():
                if key == 'shirt' and code != 'dress':
                    continue
                if axis == 'length' and code not in ('dress','formal_gown','skirt','womens_skirt_set'):
                    continue
                if mx:
                    pattern += '|' + es.PATTERNS[key]
                if _matches(pattern, part):
                    axes.setdefault(axis, {}).setdefault(key, set()).add(ref)
    warnings, items = [], []
    for axis, options in sorted(axes.items()):
        if len(options) != 1:
            warnings.append('conflict:'+axis)
            continue
        key, refs = next(iter(options.items()))
        _, phrase, _, weight = RULES[key]
        items.append(dict(code=key, axis=axis, phrase=phrase, weight=weight, source_ids=sorted(refs),
                          dual='profile' in refs and len(refs)>1))
    priority = {'subtype': 0, 'texture': 1, 'pattern': 1, 'cut': 2, 'shape': 2}
    core = min((f for f in items if f['axis'] in priority),
               key=lambda f: (priority[f['axis']], not f['dual'], f['code']), default=None)
    secondary = sorted((f for f in items if f != core and f['weight']),
                       key=lambda f: (-f['weight'], not f['dual'], f['code']))[:6]
    features = dict(category=category, components='set' if is_set else 'single', audience=audience,
                style=style, core=core, features=secondary, warnings=warnings,
                evidence={'fact:'+str(i):r['evidence_ids'] for i,r in enumerate(rows)})
    return es.localized(features, code) if mx else features
