"""Display classification for the collected product, independent of the source SKU."""
import re
import unicodedata

STYLES = {
    'skirt_set': '半裙套装', 'pants_set': '裤装套装', 'dress': '连衣裙',
    'top': '上装', 'pants': '裤装', 'skirt': '半身裙', 'jumpsuit': '连体裤',
    'outerwear': '外套', 'pending': '识别中', 'unknown': '待确认',
}
PLATFORMS = {
    'shein-us': 'SHEIN US', 'shein-mx': 'SHEIN México', 'mercado-libre-mx': '美客多墨西哥站',
    'temu': 'Temu', 'unknown': '其他平台',
}
_ALIASES = {
    'womens_skirt_set': 'skirt_set', 'womens_pants_set': 'pants_set',
    'shorts_set': 'pants_set', 'womens_shorts_set': 'pants_set',
    'shirt': 'top', 'blouse': 'top', 'vest': 'top', 'shorts': 'pants',
    'jacket': 'outerwear', 'coat': 'outerwear',
}


def platform_key(value):
    key = str(value or '').strip().casefold()
    if key in ('mlm', 'mercado libre méxico', 'mercado libre mexico'):
        return 'mercado-libre-mx'
    if key in ('shein mx', 'shein mexico', 'shein méxico'):
        return 'shein-mx'
    if key == 'shein us':
        return 'shein-us'
    return key if key in PLATFORMS else 'unknown'


def _title_style(title):
    text = unicodedata.normalize('NFKD', title.casefold())
    words = set(re.findall(r'[a-z0-9]+', ''.join(c for c in text if not unicodedata.combining(c))))
    skirt = words.intersection(('skirt', 'skirts', 'falda', 'faldas'))
    pants = words.intersection(('pant', 'pants', 'trousers', 'pantalon', 'pantalones', 'shorts', 'palazzo'))
    top = words.intersection(('blouse', 'vest', 'shirt', 'top', 'sweater', 'blusa', 'camisa', 'chaleco', 'sudadera'))
    combo = words.intersection(('set', 'conjunto', 'piezas', 'pieces', '2pcs', '3pcs'))
    if skirt and pants:
        return 'unknown'
    if (skirt or pants) and (combo or top or (skirt and 'suit' in words)):
        return 'skirt_set' if skirt else 'pants_set'
    if combo:
        return None  # "Dress Set" on its own doesn't identify the bottom.
    if words.intersection(('jumpsuit', 'enterizo')):
        return 'jumpsuit'
    if words.intersection(('dress', 'vestido', 'vestidos')) and not pants:
        return 'dress'
    if skirt:
        return 'skirt'
    if pants:
        return 'pants'
    if words.intersection(('coat', 'jacket', 'abrigo', 'chaqueta')):
        return 'outerwear'
    if top:
        return 'top'
    return None


def classify_style(candidate: dict) -> tuple[str, str]:
    key = str(candidate.get('visual_category') or '').strip().casefold()
    key = _ALIASES.get(key, key)
    inferred = _title_style(str(candidate.get('title') or ''))
    if key in STYLES and key not in ('unknown', 'pending'):
        # A set title can name just one of its components.
        components = {'skirt_set': ('skirt', 'top'), 'pants_set': ('pants', 'top')}
        if inferred and inferred != key and inferred not in components.get(key, ()):
            return 'unknown', 'unknown'
        return key, 'collection'
    if inferred and inferred != 'unknown':
        return inferred, 'title'
    return 'unknown', 'unknown'


# One presentation bucket may represent several distinct patrol categories.
CATEGORIES = {
    'dress': '连衣裙', 'womens_skirt_set': '半裙套装',
    'womens_pants_set': '长裤套装', 'womens_shorts_set': '短裤套装',
    'jumpsuit': '连体裤', 'top': '上装', 'pants': '长裤', 'shorts': '短裤',
    'skirt': '半身裙', 'outerwear': '外套',
}
REASONS = {
    'uncertain': '图片不足以判断款式', 'conflicting': '不同角度的款式判断不一致',
    'title_conflict': '图片与标题中的款式冲突', 'unsupported': '无法确定服装类别',
    'retry': '识别服务暂不可用，将自动重试',
}


def decide(candidate, observation, image_count):
    """Only an explicit, supported visual observation can accept a new gallery."""
    code, certainty, evidence = (observation.get(k) for k in ('category', 'certainty', 'evidence'))
    if (not isinstance(code, str) or code not in (*CATEGORIES, 'unknown')
            or certainty not in ('clear', 'uncertain', 'conflicting')
            or not isinstance(evidence, list) or len(evidence) > 5
            or any(type(i) is not int or not 0 <= i < image_count for i in evidence)
            or len(set(evidence)) != len(evidence) or (certainty == 'clear' and not evidence)):
        raise ValueError('Invalid style observation')
    text = str(candidate.get('title') or '')
    title = _title_style(text)
    explicit_set = (re.search(r'\b(?:2|3|two|three)[ -]*(?:pcs?|pieces?|piezas)\b', text, re.I)
                    and re.search(r'\b(?:conjunto|set)\b', text, re.I))
    style = _ALIASES.get(code, code)
    components = {'skirt_set': ('top', 'skirt'), 'pants_set': ('top', 'pants')}
    reason = ''
    if certainty != 'clear':
        reason = certainty
    elif code == 'unknown':
        reason = 'unsupported'
    elif (explicit_set and style not in components and not re.search(r'\b(?:dress|vestido)\b', text, re.I)):
        reason = 'title_conflict'
    elif title and title != style and title not in components.get(style, ()):
        reason = 'title_conflict'
    return dict(source='ai', category='unknown' if reason else code, reason=reason,
                observed=code, evidence=evidence, title_style=title)


def display(candidate, review):
    if not review:
        return classify_style(candidate)
    if review['source'] == 'queued':
        return 'pending', 'queued'
    code = review['category']
    return _ALIASES.get(code, code), review['source']
