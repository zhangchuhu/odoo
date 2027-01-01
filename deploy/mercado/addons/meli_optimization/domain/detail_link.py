"""Identify supported detail links without losing marketplace listing selectors."""
import re
from urllib.parse import parse_qsl, urlsplit, urlencode


SHEIN_HOSTS = {'shein-us': 'us.shein.com', 'shein-mx': 'www.shein.com.mx'}
_SHEIN_SITES = {host: site for site, host in SHEIN_HOSTS.items()}


def _temu(url):
    match = re.fullmatch(r'/(?:[a-z]{2}(?:-[a-z]{2})?/)?(?:[^/]+-g-([0-9]+)|goods)\.html/?', url.path)
    if not match:
        raise ValueError('请使用 Temu 商品详情链接')
    params = {}
    for key, value in parse_qsl(url.query, keep_blank_values=True):
        if key == 'top_gallery_url':
            value = value.split('?')[0]
            if not re.fullmatch(r'https://img\.kwcdn\.com/product/[\w/-]+\.(?:jpg|jpeg|png|webp)', value, re.ASCII) or params.setdefault(key, value) != value:
                raise ValueError('Temu 首图地址无效')
            continue
        if key not in ('goods_id', 'spec_id', 'spec_ids', 'spec_gallery_id', 'sku_id'):
            continue
        pattern = r'[0-9]+(?:,[0-9]+)*' if key == 'spec_ids' else r'[0-9]+'
        if not re.fullmatch(pattern, value) or params.setdefault(key, value) != value:
            raise ValueError('Temu 商品或规格参数无效')
    item = params.pop('goods_id', match[1])
    if not item or (match[1] and item != match[1]):
        raise ValueError('Temu 商品编号缺失或冲突')
    if 'spec_id' in params and 'spec_ids' in params and params['spec_id'] not in params['spec_ids'].split(','):
        raise ValueError('Temu 规格冲突')
    return dict(platform='temu', item=item, listing='', selectors=sorted([k,v] for k,v in params.items()))


def collection_url(raw, target):
    if target['platform'] != 'temu':
        return raw
    url = urlsplit(raw)
    params = dict(target['selectors'])
    if url.path.rstrip('/').endswith('/goods.html'):
        params['goods_id'] = target['item']
    return url._replace(query=urlencode(params), fragment='').geturl()


def parse_detail_link(raw):
    if not isinstance(raw, str) or not 1 <= len(raw) <= 2048 or re.search(r'[\x00-\x20\x7f\\]', raw):
        raise ValueError('请输入完整的 HTTPS 商品详情链接')
    url = urlsplit(raw)
    if url.scheme != 'https' or url.username is not None or url.password is not None or url.port not in (None, 443):
        raise ValueError('商品链接地址无效')
    if url.hostname == 'www.temu.com':
        return _temu(url)
    if url.hostname in _SHEIN_SITES:
        match = re.search(r'-p-(\d+)\.html/?$', url.path, re.I)
        platform = _SHEIN_SITES[url.hostname]
    elif url.hostname in ('www.mercadolibre.com.mx', 'articulo.mercadolibre.com.mx'):
        match = re.search(r'/(MLMU?)-?(\d+)(?=[-/]|$)', url.path, re.I)
        platform = 'mercado-libre-mx'
    else:
        raise ValueError('仅支持 SHEIN 美国站、SHEIN 墨西哥站、美客多墨西哥站和 Temu')
    if not match:
        raise ValueError('请使用商品详情链接')
    item = ''.join(match.groups()).upper()
    listings = set()
    selectors = []
    for key, value in parse_qsl(url.query) + parse_qsl(url.fragment):
        if platform == 'mercado-libre-mx':
            if key == 'wid':
                listings.add(value.upper())
            if key == 'pdp_filters':
                listings.update(re.findall(r'(?:^|[|,])item_id:([^|,]+)', value, re.I))
        if key.lower() in ('attributes','sku','sku_id','sku_code','searchvariation','variation','variation_id','color','color_id','size','size_id'):
            selectors.append([key, value])
    if platform == 'mercado-libre-mx' and item.startswith('MLM') and not item.startswith('MLMU'):
        listings.add(item)
    if len(listings) > 1 or any(not re.fullmatch(r'MLM\d+', v) for v in listings):
        raise ValueError('链接中的刊登标识无效或互相冲突')
    return dict(platform=platform, item=item, listing=next(iter(listings), ''), selectors=sorted(selectors))


# Only descriptive terms present in the product title, never inferred materials.
_FEATURES = (
    ('dress|vestido', '连衣裙'), ('set|conjunto', '套装'), ('vest|chaleco', '马甲'),
    ('pants|pantal[oó]n', '长裤'), ('skirt|falda', '半身裙'), ('blouse|blusa', '衬衫'),
    ('sleeveless|sin mangas', '无袖'), ('long sleeve[s]?|manga larga', '长袖'),
    ('short sleeve[s]?|manga corta', '短袖'), ('lantern sleeve[s]?|manga linterna', '灯笼袖'),
    ('high[ -]neck|cuello alto', '高领'), ('high[ -]waist(?:ed)?|tiro alto', '高腰'),
    ('lace|encaje', '蕾丝'), ('hollow|calado', '镂空'), ('lapel|solapa', '翻领'),
    ('pearl button[s]?', '珍珠扣'), ('wide[ -]leg|pierna ancha', '阔腿'),
    ('side slit|abertura lateral', '侧开衩'), ('plaid|cuadros', '格纹'),
    ('houndstooth', '千鸟格'), ('wine red', '酒红色'), ('brown', '棕色'),
    ('white|blanc[oa]', '白色'), ('black|negr[oa]', '黑色'),
)


def title_features(title):
    return '；'.join(label for pattern,label in _FEATURES
                    if re.search(r'\b(?:' + pattern + r')\b', title, re.I))
