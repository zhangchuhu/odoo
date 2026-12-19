"""Mexican Spanish vocabulary for the shared V5 group selector."""
import re
import unicodedata

from .domain import PLURAL_WORDS
from .visual_profile import STYLES

CATEGORIES = {
    'dress': 'vestido', 'formal_gown': 'vestido de gala', 'jumpsuit': 'mono',
    'overalls': 'overol', 'womens_pants_set': 'conjunto pantalón',
    'womens_shorts_set': 'conjunto short', 'womens_skirt_set': 'conjunto falda',
    'womens_suit': 'traje', 'top': 'top', 'blouse': 'blusa', 'shirt': 'camisa',
    'vest': 'chaleco', 'blazer': 'blazer', 'jacket': 'chaqueta', 'coat': 'abrigo',
    'sweater': 'suéter', 'cardigan': 'cárdigan', 'pants': 'pantalón',
    'shorts': 'shorts', 'skirt': 'falda', 'shoes': 'zapatos',
}
AUDIENCES = {'women':'mujer', 'men':'hombre', 'girls':'niña', 'boys':'niño', 'baby':'bebé'}
PHRASES = {
    'shirt':'camisero', 'lace':'encaje', 'striped':'rayas', 'floral':'flores',
    'sequin':'lentejuelas', 'denim':'mezclilla', 'button_front':'botones',
    'maxi_length':'largo', 'mini_length':'corto', 'midi_length':'midi',
    'wide_leg':'pierna ancha', 'long_sleeve':'manga larga', 'short_sleeve':'manga corta',
    'sleeveless':'sin mangas', 'v_neck':'escote v', 'a_line':'corte a',
    'belted':'cinturón', 'slit':'abertura', 'ruched':'fruncido',
}
# Only source evidence enters this mapping. Autocomplete may rank existing
# combinations but can never introduce a garment attribute.
ALIASES = {
    'shirt': r'camiser[oa]', 'floral': r'flor(?:es|al)', 'striped': r'rayad[oa]|rayas',
    'button_front': r'botones(?: frontales)?', 'maxi_length': r'(?<!manga )(?<!pelo )larg[oa]',
    'mini_length': r'(?<!manga )cort[oa]', 'belted': r'cinturon',
    'sleeveless': r'sin mangas?', 'ruched':r'fruncid[oa]',
}


def fold(text):
    return ''.join(c for c in unicodedata.normalize('NFD', text.casefold()) if not unicodedata.combining(c))


PATTERNS = {key: ALIASES.get(key, fold(phrase)) for key, phrase in PHRASES.items()}


def category_evidence(value):
    value = re.sub(r'\b(?:conjunto|traje)\b','set',value)
    value = re.sub(r'\bvestidos?\b','dress',value)
    value = re.sub(r'\bpantalon(?:es)?\b','pants',value)
    value = re.sub(r'\bfalda\b','skirt',value)
    value = re.sub(r'\bshort\b','shorts',value)
    value = re.sub(r'\bblusa\b','blouse',value)
    return value


def concepts(text):
    aliases = {'camiseros':'camisero', 'floral':'flores', 'florales':'flores',
               'largos':'largo', 'cortos':'corto', 'mangas':'manga', 'cortas':'corta',
               'largas':'larga', 'vestidos':'vestido', 'conjuntos':'conjunto'}
    return frozenset(aliases.get(w, PLURAL_WORDS.get(w, w)) for w in re.findall('[a-z]+',fold(text))
                     if w not in ('de','con','para'))


def localized(features, code):
    def translate(item):
        if not item:
            return None
        phrase = PHRASES[item['code']]
        if code in ('skirt','womens_skirt_set') and item['axis'] == 'length' and phrase.endswith('o'):
            phrase = phrase[:-1] + 'a'
        return dict(item, phrase=phrase)

    style = features['style']
    return dict(features, language='es-MX', category=CATEGORIES[code],
                audience=AUDIENCES.get(features['audience']),
                style=STYLES[style][0].lower() if style else None,
                core=translate(features['core']), features=[translate(a) for a in features['features']])
