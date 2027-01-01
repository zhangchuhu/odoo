"""One literal search, fixed first-page scope and product-level admission."""
import re
import unicodedata
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .detail_link import SHEIN_HOSTS, parse_detail_link, title_features
from .homepage_sales import sales_parser

ROUNDS = {'mercado-libre-mx': ('default',), **{site: ('popular', 'rated') for site in SHEIN_HOSTS}}
LABELS = {'default': '美客多搜索首页', 'popular': 'Most Popular', 'rated': 'Top Rated'}
AUDIENCE = {
    'women': r'women[s]?|woman|ladies|mujer(?:es)?|dama[s]?|femenin[ao]',
    'men': r'men[s]?|man|hombres?|caballeros?|masculin[ao]',
    'girls': r'girls?|niñas?', 'boys': r'boys?|niños?', 'baby': r'baby|babies|beb[eé]s?',
}


def sort_label(platform, code):
    if platform == 'shein-mx':
        return {'popular': 'Más populares', 'rated': 'Mejor valorados'}[code]
    return LABELS[code]


def settings(raw):
    if not isinstance(raw, dict) or raw.get('platform') not in tuple(ROUNDS):
        raise ValueError('请选择美客多墨西哥站、SHEIN 美国站或墨西哥站')

    def text(name, limit):
        value = raw.get(name, '')
        if not isinstance(value, str) or not value.isprintable() or len(value) > limit:
            raise ValueError('搜索词或商品特征格式无效')
        return ' '.join(value.split())

    query = text('query', 120)
    if not query or not re.search(r'[^\W_]', query) or re.search(r'[/\\?#_%]', query):
        raise ValueError('请填写单个搜索词，不能包含链接或分页参数')
    audience = raw.get('search_audience', '')
    if not isinstance(audience, str) or (audience and audience not in AUDIENCE):
        raise ValueError('适用人群无效')
    sold, goal = raw.get('min_sold', 500), raw.get('result_limit', 15)
    if type(sold) is not int or not 0 <= sold <= 10**9 or type(goal) is not int or not 1 <= goal <= 10**6:
        raise ValueError('最低销量须为非负整数，期望结果数须为正整数')
    return dict(platform=raw['platform'], query=query, garment=text('garment', 200),
                search_audience=audience, min_sold=sold, result_limit=goal)


def search_url(config):
    if config['platform'] in SHEIN_HOSTS:
        return 'https://' + SHEIN_HOSTS[config['platform']] + '/pdsearch/' + quote(config['query'], safe='') + '/'
    return 'https://listado.mercadolibre.com.mx/' + quote(config['query'].replace(' ', '-'), safe='')


def matches_page(config, href):
    expected, actual = urlsplit(search_url(config)), urlsplit(href)
    if (actual.scheme != 'https' or actual.netloc != expected.netloc or
            any(k.lower() in ('page', 'page_num', 'page_number', 'offset', 'from', 'desde')
                and v != ('0' if k.lower() in ('offset', 'from', 'desde') else '1')
                for k, values in parse_qs(actual.query, keep_blank_values=True).items() for v in values)):
        return False

    def path(url):
        value = unquote(url.path).strip('/').casefold()
        if config['platform'] == 'mercado-libre-mx':
            value = ''.join(c for c in unicodedata.normalize('NFD', value) if not unicodedata.combining(c))
        return value
    return path(expected) == path(actual)


def _matches(config, title):
    audience = config['search_audience']
    if audience and not re.search(r'\b(?:' + AUDIENCE[audience] + r')\b', title, re.I):
        return False
    terms = re.split(r'[\s,，;；、]+', config['garment'].casefold())
    searchable = title.casefold() + ' ' + title_features(title)
    return all(term in searchable for term in terms if term)


def shortlist(config, pages):
    """Do not truncate at the progress target. A duplicate may supply missing sales."""
    platform = config['platform']
    parse = sales_parser(platform)
    chosen, seen = {}, set()
    duplicates = invalid = 0
    for code in ROUNDS[platform]:
        for card in pages[code]:
            try:
                target = parse_detail_link(card['url'])
                if target['platform'] != platform or target['item'] != card['product_id']:
                    raise ValueError('商品不符')
                title = card['title']
                if not isinstance(title, str) or not title.strip() or len(title) > 2000:
                    raise ValueError('标题无效')
            except (TypeError, ValueError, KeyError):
                invalid += 1
                continue
            key = target['item']
            duplicates += int(key in seen)
            seen.add(key)
            sales = parse(card.get('sales_text'))
            if config['min_sold'] and (sales is None or sales < config['min_sold']):
                continue
            if not _matches(config, title):
                continue
            if key in chosen and (chosen[key]['sold'] or 0) >= (sales or 0):
                continue
            chosen[key] = dict(product_id=key, url=card['url'], title=title, sort=code,
                               sold=sales, sales_text=card['sales_text'] if sales is not None else None,
                               query=config['query'])
    return list(chosen.values()), duplicates, invalid
