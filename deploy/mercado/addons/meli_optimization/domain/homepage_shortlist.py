"""Deterministic card selection shared by the research host and Odoo."""
import re
import unicodedata

from . import homepage_profiles
from .contracts import canonical_hash

VERSION = 'title-rank-v1'
ADMISSION = 'fill-to-k-v1'


def quota(platform):
    if platform == 'shein-us':
        limits = {s: dict(text=8, page=2) for s in ('popular', 'rated')}
    elif platform == 'mercado-libre-mx':
        limits = {'default': dict(text=16, page=4)}
    else:
        raise ValueError('Unsupported shortlist platform')
    return dict(version=VERSION, per_term=20, by_sort=limits)


def active(policy):
    from . import global_pool
    if global_pool.active(policy):
        global_pool.validate(policy)
        return True
    if 'shortlist' not in policy and 'admission' not in policy:
        return False
    if (policy.get('admission') != ADMISSION or
            canonical_hash(policy.get('shortlist')) != canonical_hash(quota(policy['platform']))):
        raise ValueError('Invalid homepage quota or admission version')
    return True


# Match complete phrases before individual words. Separate garment and sleeve lengths.
VOCAB = {
    'group': {'set':'sets?|conjuntos?|two piece|2 pieces?|dos piezas',
              'dress':'dresses|dress|vestidos?'},
    'top_type': {'blouse':'blouses?|blusas?', 'shirt':'shirts?|camisas?', 'top':'tops?', 'vest':'vests?|chalecos?'},
    'bottom_type': {'pants':'pants|trousers|pantalon(?:es)?', 'shorts':'shorts|pantalon corto|pantalones cortos',
                    'skirt':'skirts?|faldas?'},
    'silhouette': {'a_line':'a line|linea a|corte a', 'bodycon':'bodycon|ajustado', 'straight':'straight|recto',
                   'mermaid':'mermaid|sirena', 'wrap':'wrap|cruzado', 'fit_and_flare':'fit and flare'},
    'length': {'long':'maxi|long (?:dress|skirt|pants|trousers)|vestido largo|falda larga|pantalon largo',
               'mini':'mini|short (?:dress|skirt)|vestido corto|falda corta', 'midi':'midi',
               'knee':'knee length|a la rodilla', 'short':'shorts|pantalon corto|pantalones cortos',
               'ankle':'ankle length|al tobillo', 'cropped':'cropped|capri'},
    'collar': {'shirt_collar':'shirt collar|collared|cuello camisero', 'v_neck':'v neck|escote en v|cuello en v',
               'round_neck':'round neck|cuello redondo', 'square_neck':'square neck|escote cuadrado'},
    'sleeve_length': {'short':'short sleeves?|mangas? cortas?', 'long':'long sleeves?|mangas? largas?',
                      'sleeveless':'sleeveless|sin mangas?|no sleeves?', 'three_quarter':'three quarter sleeves?|manga 3 4'},
    'texture': {'lace':'lace|encaje', 'satin':'satin|saten', 'knitted':'knit|knitted|tejido de punto',
                'denim':'denim|mezclilla','ribbed':'ribbed|acanalado','mesh':'mesh|malla'},
    'style': {'elegant':'elegant|elegante', 'casual':'casual', 'boho':'boho|bohemio',
              'romantic':'romantic|romantico', 'formal':'formal', 'vintage':'vintage', 'party':'party|fiesta'},
}
PATTERNS = {axis: re.compile(r'\b(?:' + '|'.join('(?P<%s>%s)' % pair for pair in options.items()) + r')\b')
            for axis, options in VOCAB.items()}


def _words(title):
    raw = unicodedata.normalize('NFKD', title.casefold())
    text = re.sub('[^a-z0-9]+', ' ', ''.join(c for c in raw if not unicodedata.combining(c)))
    def match(axis):
        values = {m.lastgroup for m in PATTERNS[axis].finditer(text)
                  if not re.search(r'\b(?:no|not|without|sin) $', text[:m.start()])}
        return next(iter(values)) if len(values) == 1 else None

    return match


def category_conflict(profile, title):
    match = _words(title)
    group, bottom = match('group'), match('bottom_type')
    if profile == 'dress.v1':
        return group == 'set' or (group != 'dress' and bool(bottom or match('top_type')))
    if group == 'dress' or re.search(
            r'\b(?:(?:blouse|shirt|top|vest|pants|trousers|shorts|skirt) only|'
            r's[oó]lo (?:blusa|camisa|top|chaleco|pantal[oó]n|shorts|falda))\b', title.casefold()):
        return True
    return bottom == 'skirt' if profile == 'pants_set.v1' else bottom in ('pants', 'shorts')


def text_score(profile, source, title, *, ignored_axes=()):
    match = _words(title)
    src = homepage_profiles.normalize_observation(profile, source)
    def same(axis, key=None):
        value = src[axis]['value']
        return value and value == match(key or axis)

    if profile == 'dress.v1':
        category = match('group') == 'dress' and src['category']['value'] == 'dress'
        structure = same('silhouette')
        length = same('length')
    elif profile in ('pants_set.v1','skirt_set.v1'):
        category = match('group') == 'set' and homepage_profiles.resolve_profile(src['category']['value']) == profile
        structure = same('top_type') and same('bottom_type')
        length = same('pants_length' if profile == 'pants_set.v1' else 'skirt_length', 'length')
    else:
        raise ValueError('Unsupported shortlist profile')
    axes = [('category',30,category), ('structure',20,structure), ('length',15,length),
            ('collar',10,same('collar')), ('sleeve_length',10,same('sleeve_length')),
            ('texture',10,same('texture')), ('style',5,same('style'))]
    axes = [axis for axis in axes if axis[0] not in ignored_axes]
    return sum(w for _,w,ok in axes if ok), [key for key,_,ok in axes if ok]


def select(policy, exposures, prior_ids):
    if not active(policy):
        raise ValueError('Missing shortlist')
    limits = quota(policy['platform'])['by_sort']
    blocked = set(prior_ids)
    eligible, picks, audit, selected, counts = set(), [], [], [], {}
    for code, cap in limits.items():
        pool = {}
        for exp in exposures:
            if exp['sort_code'] != code:
                continue
            card = exp['card']
            pid = card['product_id']
            row = [pid, code, exp['batch_index'], exp['position'], 'quota_excluded']
            audit.append(row)
            if card.get('is_ad') is not False:
                row[4] = 'ad'
            elif not exp['usable']:
                row[4] = exp['excluded']
            elif pid in blocked or pid in pool:
                row[4] = 'duplicate'
            else:
                eligible.add(pid)
                points, matches = text_score(policy['profile'], policy['source'], card['title'])
                pool[pid] = (row, points, matches)
        ranked = sorted(pool, key=lambda pid: -pool[pid][1])
        text = set(ranked[:cap['text']])
        page = set([pid for pid in pool if pid not in text][:cap['page']])
        counts[code] = dict(text=len(text), page=len(page))
        for pid, (row, points, matches) in pool.items():
            if pid in text or pid in page:
                blocked.add(pid)
                row[4] = 'candidate'
                selected.append(tuple(row[1:4]))
                picks.append(row[:4] + ['text' if pid in text else 'page', points, matches])
    if len(audit) != len(exposures):
        raise ValueError('Unexpected shortlist sort')
    return dict(selected=selected, audit=audit, picks=picks,
                counts=dict(eligible=len(eligible), excluded=len(eligible)-len(picks), by_sort=counts,
                            zero=sum(p[5] == 0 for p in picks)))
