"""Identify supported detail links without losing marketplace listing selectors."""
import re
from urllib.parse import parse_qsl, urlsplit


def parse_detail_link(raw):
    if not isinstance(raw, str) or not 1 <= len(raw) <= 2048 or re.search(r'[\x00-\x20\x7f\\]', raw):
        raise ValueError('请输入完整的 HTTPS 商品详情链接')
    url = urlsplit(raw)
    if url.scheme != 'https' or url.username is not None or url.password is not None or url.port not in (None, 443):
        raise ValueError('商品链接地址无效')
    if url.hostname == 'us.shein.com':
        match = re.search(r'-p-(\d+)\.html/?$', url.path, re.I)
        platform = 'shein-us'
    elif url.hostname in ('www.mercadolibre.com.mx', 'articulo.mercadolibre.com.mx'):
        match = re.search(r'/(MLMU?)-?(\d+)(?=[-/]|$)', url.path, re.I)
        platform = 'mercado-libre-mx'
    else:
        raise ValueError('仅支持 SHEIN 美国站和美客多墨西哥站')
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
