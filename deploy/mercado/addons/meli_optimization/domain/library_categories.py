"""Display classification for the collected product, independent of the source SKU."""
import re
import unicodedata

STYLES = {
    'skirt_set': '半裙套装', 'pants_set': '裤装套装', 'dress': '连衣裙',
    'top': '上装', 'pants': '裤装', 'skirt': '半身裙', 'jumpsuit': '连体裤',
    'outerwear': '外套', 'unknown': '待确认',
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
    if key in STYLES and key != 'unknown':
        # A set title can name just one of its components.
        components = {'skirt_set': ('skirt', 'top'), 'pants_set': ('pants', 'top')}
        if inferred and inferred != key and inferred not in components.get(key, ()):
            return 'unknown', 'unknown'
        return key, 'collection'
    if inferred and inferred != 'unknown':
        return inferred, 'title'
    return 'unknown', 'unknown'
