"""Conservative ranking of observed autocomplete terms for homepage research."""
import re
import unicodedata

from .domain import PLURAL_WORDS
from .query_terms import contains_color_or_size
from .visual_profile import _CATEGORY_ANCHORS

_CATEGORIES = {
    'womens_skirt_set': ({'conjunto', 'traje'}, {'falda'}),
    'womens_pants_set': ({'conjunto', 'traje'}, {'pantalon', 'pantalones','pants','trousers'}),
    'womens_shorts_set': ({'conjunto', 'traje'}, {'short', 'shorts'}),
    'dress': ({'vestido'}, set()),
}
_PRODUCT_TERMS={'falda','skirt','pantalon','pantalones','pants','trousers','short','shorts','vestido','dress','zapatos','shoes','abrigo','coat'}
_PRODUCT_ALIASES={'dress':{'dress'},'formal_gown':{'dress'},'pants':{'pants','trousers'},
                  'skirt':{'skirt'},'shoes':{'shoes'},'coat':{'coat'}}


def _normalized(value):
    if not isinstance(value,str) or not 3 <= len(value.strip()) <= 120:
        raise ValueError('Invalid search term')
    if any(ord(c)<32 or ord(c)==127 for c in value) or '://' in value or '/' in value or '\\' in value:
        raise ValueError('Invalid search term')
    value=unicodedata.normalize('NFKD',value.casefold())
    value=''.join(c for c in value if not unicodedata.combining(c))
    return ' '.join(re.findall(r'[^\W_]+',value,flags=re.UNICODE))


def rank_suggestions(category, observed, image_features, *, rejections=None, match_spanish_plurals=False):
    if not isinstance(observed,list) or not isinstance(image_features,list):
        raise ValueError('Invalid suggestion observations')
    if category in _CATEGORIES:core, component=_CATEGORIES[category]
    elif category in _CATEGORY_ANCHORS:core, component=_CATEGORY_ANCHORS[category][0],set()
    else:return []
    canonical = (lambda words: {PLURAL_WORDS.get(w, w) for w in words}) if match_spanish_plurals else set
    core, component = canonical(core), canonical(component)
    conflicts = canonical(_PRODUCT_TERMS) - component - core - canonical(_PRODUCT_ALIASES.get(category, set()))
    features=canonical(' '.join(_normalized(x) for x in image_features).split())
    seen=set(); ranked=[]
    for row in observed:
        if not isinstance(row,dict) or type(row.get('position')) is not int or row['position']<1:
            raise ValueError('Invalid suggestion position')
        text=row.get('text'); norm=_normalized(text); words=canonical(norm.split())
        duplicate = norm in seen
        seen.add(norm)
        if duplicate:
            reason = '与本轮已读取的联想重复'
        elif not words & core:
            reason = '未包含已核实的商品品类'
        elif contains_color_or_size(text, 'es-MX'):
            reason = '包含当前筛选规则排除的颜色或尺码'
        elif words & conflicts:
            reason = '联想包含其他商品品类或不匹配的套装组成'
        else:
            reason = None
        if reason:
            if rejections is not None:
                rejections[row['id']] = reason
            continue
        specificity=1 if component and words & component else 0
        score=len(words & features)
        ranked.append(((-specificity,-score,row['position']),{'text':text.strip(),'source':'platform_suggestion','position':row['position']}))
    return [row for _,row in sorted(ranked,key=lambda x:x[0])]


def rank_shein_suggestions(category, observed, image_features):
    """Rank visibly observed English suggestions without changing Mercado rules."""
    if not isinstance(observed,list) or not isinstance(image_features,list):raise ValueError('Invalid suggestion observations')
    if category not in _CATEGORY_ANCHORS:return []
    core=_CATEGORY_ANCHORS[category][1]
    components={'womens_skirt_set':{'skirt'},'womens_pants_set':{'pants','trousers'},'womens_shorts_set':{'short','shorts'}}
    component=components.get(category,set())
    features=set(' '.join(_normalized(x) for x in image_features).split())
    seen=set();ranked=[]
    for row in observed:
        if not isinstance(row,dict) or type(row.get('position')) is not int or row['position']<1:raise ValueError('Invalid suggestion position')
        text=row.get('text');norm=_normalized(text);words=set(norm.split())
        if norm in seen:continue
        seen.add(norm)
        if not words & core or contains_color_or_size(text,'en-US'):continue
        if words & (_PRODUCT_TERMS-component-core-_PRODUCT_ALIASES.get(category,set())):continue
        specificity=1 if component and words & component else 0
        ranked.append(((-specificity,-len(words & features),row['position']),{'text':text.strip(),'source':'platform_suggestion','position':row['position']}))
    return [row for _,row in sorted(ranked,key=lambda x:x[0])]


# Audience is taken only from the source profile, never from an unrelated suggestion.
_AUDIENCES = (
    ('mujer', 'women', {'mujer', 'mujeres', 'dama', 'damas', 'woman', 'women', 'womens', 'ladies'}),
    ('hombre', 'men', {'hombre', 'hombres', 'caballero', 'caballeros', 'man', 'men', 'mens'}),
    ('niña', 'girls', {'niña', 'niñas', 'girl', 'girls'}),
    ('niño', 'boys', {'niño', 'niños', 'boy', 'boys'}),
)


def constrained_suggestions(ranked, profile):
    spanish = profile['query_language'] == 'es-MX'
    source = ' '.join([profile['category'], profile['subtype'], *profile['query_seeds']])
    source_words = set(re.findall(r"[^\W_]+", source.casefold()))
    audiences = [group for group in _AUDIENCES if source_words & group[2]]
    if profile['category_code'].startswith('womens_'):
        audiences = [_AUDIENCES[0]]
    audience = audiences[0] if len(audiences) == 1 else None
    styles = profile['style']
    result = []
    seen = set()
    for row in ranked:
        original = row['text']
        words = set(re.findall(r"[^\W_]+", original.casefold()))
        if audience and any(words & aliases for _, _, aliases in _AUDIENCES if aliases != audience[2]):
            continue
        parts = [original]
        if audience and not words & audience[2]:
            parts.append(audience[0 if spanish else 1])
        normalized = ' ' + _normalized(original) + ' '
        def contains_style(style):
            label = _normalized(style)
            if not spanish:
                return f' {label} ' in normalized
            forms = {label, label + 's', label + 'es'}
            if label.endswith('o'):
                forms.update({label[:-1] + 'a', label[:-1] + 'as'})
            return any(f' {form} ' in normalized for form in forms)

        if not any(contains_style(style) for style in styles):
            parts.append(styles[0])
        query = ' '.join(parts)
        if len(query) > 120:
            continue
        key = _normalized(query)
        if key not in seen:
            result.append(dict(row, text=query, observed_text=original))
            seen.add(key)
    return result


def initial_queries(anchor, ranked, fallback):
    if not isinstance(ranked,list) or not isinstance(fallback,list):raise ValueError('Invalid query sources')
    seen={_normalized(anchor)}; result=[{'text':anchor.strip(),'source':'category_anchor'}]
    for source,values in (('platform_suggestion',ranked),('image_fallback',fallback)):
        for value in values:
            if source=='platform_suggestion' and (not isinstance(value,dict) or value.get('source')!='platform_suggestion'
                    or type(value.get('position')) is not int or value['position']<1):
                raise ValueError('Verified ranked suggestion required')
            if source=='image_fallback' and not isinstance(value,str):raise ValueError('Invalid image fallback')
            text=value.get('text') if isinstance(value,dict) else value
            norm=_normalized(text)
            if norm in seen or contains_color_or_size(text,'es-MX'):continue
            seen.add(norm);item={'text':text.strip(),'source':source}
            if source=='platform_suggestion':
                item['position']=value['position']
                if 'observed_text' in value:
                    item['observed_text']=value['observed_text']
            result.append(item)
            if len(result)==3:return result
    raise ValueError('Insufficient verified or source-derived search terms')


def verify_sealed_queries(selected,ranked,fallback):
    if (not isinstance(selected,list) or len(selected)!=3 or not isinstance(selected[0],dict)
            or set(selected[0])!={'text','source'} or selected[0].get('source')!='category_anchor'):
        return False
    try:return selected==initial_queries(selected[0]['text'],ranked,fallback)
    except (ValueError,TypeError,KeyError):return False


def tiered_shein_queries(ranked, profile):
    """Keep observed wording intact; only append attributes confirmed by the source."""
    codes = set(profile.get('selling_point_codes', []))
    spanish = profile.get('query_language') == 'es-MX'
    sleeve_words = ('manga larga', 'manga corta', 'sin mangas') if spanish else ('long sleeve', 'short sleeve', 'sleeveless')
    sleeves = [word for code, word in zip(('long_sleeve', 'short_sleeve', 'sleeveless'), sleeve_words) if code in codes]
    lengths = [s for c,s in [('midi_length','midi'),('mini_length','mini'),('maxi_length','maxi')] if c in codes]
    sleeve = sleeves[0] if len(sleeves)==1 else None
    length = lengths[0] if len(lengths)==1 else None
    seeds = [dict(text=t,source='image_fallback') for t in profile['query_seeds']]
    if 'query_language' in profile:
        seeds = [dict(r,observed_text=None) for r in constrained_suggestions(seeds,profile)]
    bases = ranked + seeds
    results = []
    seen = set()
    def add(base, constraints):
        words = _normalized(base['text'])
        extra = [s for s in constraints if s and s not in words]
        query = ' '.join([base['text'],*extra])
        if len(query)>120:
            return False
        key = _normalized(query)
        if key in seen:
            return False
        seen.add(key)
        results.append(dict(base,text=query,added_attributes=extra))
        return True

    for fields in ((sleeve,length),(sleeve,),(length,),()):
        constraints = {f for f in fields if f}
        for base in bases:
            words = _normalized(base['text'])
            fixed = {word for word in (*sleeve_words, 'mini', 'midi', 'maxi') if f' {word} ' in f' {words} '}
            if fixed <= constraints and add(base, fields):
                break
    for base in bases:
        if len(results)>=3:
            break
        add(base, ())
    return results[:4]
