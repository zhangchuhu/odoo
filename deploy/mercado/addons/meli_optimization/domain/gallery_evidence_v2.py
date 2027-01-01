"""Structural validation for screenshot-free ordered gallery evidence."""
import copy
import re
from urllib.parse import urlsplit

from .detail_link import SHEIN_HOSTS


def gallery_image_identity(url, platform):
    if not isinstance(url,str) or len(url)>2048:raise ValueError('Invalid image URL')
    parsed=urlsplit(url)
    hosts=('ltwebstatic.com','sheincdn.com') if platform in SHEIN_HOSTS else ('mlstatic.com',)
    host=(parsed.hostname or '').lower()
    if (parsed.scheme!='https' or not any(host==h or host.endswith('.'+h) for h in hosts)
            or parsed.username or parsed.password or parsed.port or parsed.fragment or not parsed.path):
        raise ValueError('Invalid image host')
    path=parsed.path
    if platform in SHEIN_HOSTS:
        path=re.sub(r'_thumbnail_\d+(?:x\d*)?(?=\.[a-z0-9]+$)','',path,flags=re.I)
        path=re.sub(r'\.(?:avif|webp|jpe?g|png)$','',path,flags=re.I)
    else:
        # Mercado serves one photograph under different card, thumbnail and viewer filenames.
        asset = re.fullmatch(
            r'/D_(?:(?:N?Q_)?NP_(?:2X_)?)?(\d+-(?:ML[A-Z]|CBT)\d+_\d{6})-[A-Z](?:-[^/]*)?\.(?:webp|jpe?g|png)',
            path, re.IGNORECASE,
        )
        if asset:
            return host + '/asset/' + asset.group(1).upper()
        path=re.sub(r'-[A-Z](?=\.(?:webp|jpe?g|png)$)','',path,flags=re.I)
        path=re.sub(r'\.(?:webp|jpe?g|png)$','',path,flags=re.I)
    return host+path


def validate_gallery_evidence(evidence, platform, identity, images):
    if (platform not in (*SHEIN_HOSTS, 'mercado-libre-mx') or not isinstance(identity,str)
            or not isinstance(evidence,dict) or set(evidence)!={'version','platform','identity','variant','photos'}
            or evidence['version']!='gallery_evidence_v2' or evidence['platform']!=platform
            or evidence['identity']!=identity or not isinstance(evidence['variant'],str)
            or not 1<=len(evidence['variant'])<=3500 or not isinstance(images,list)
            or not 1<=len(images)<=100 or not isinstance(evidence['photos'],list)
            or len(evidence['photos'])!=len(images)):
        raise ValueError('Invalid gallery evidence')
    seen, thumbnails = set(), set()
    for index,(photo,source) in enumerate(zip(evidence['photos'],images)):
        if (not isinstance(photo,dict) or set(photo)!={'order','thumbnail','source'}
                or type(photo['order']) is not int or photo['order']!=index or photo['source']!=source):
            raise ValueError('Gallery order mismatch')
        key=gallery_image_identity(source,platform)
        thumbnail = gallery_image_identity(photo['thumbnail'],platform)
        # SHEIN can reuse a preview across positions. Only originals must be unique.
        if key in seen or (platform == 'mercado-libre-mx' and thumbnail in thumbnails):
            raise ValueError('Duplicate gallery image')
        if platform == 'mercado-libre-mx' and key != thumbnail:
            raise ValueError('Thumbnail identity mismatch')
        seen.add(key)
        thumbnails.add(thumbnail)
    return copy.deepcopy(evidence)


def normalize_shein_variant(raw, product_id, *, platform="shein-us", archived_key=None):
    """Bind a captured gallery selection to the expected SHEIN product."""
    import json
    parts = json.loads(raw)
    if not isinstance(parts, list) or len(parts) not in (3, 4):
        raise ValueError('Invalid SHEIN selection')
    url, sku, labels = parts[:3]
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or parsed.netloc != SHEIN_HOSTS.get(platform)
            or not re.search(r'-p-' + re.escape(product_id) + r'\.html/?$', parsed.path, re.I)
            or not isinstance(sku, list) or not isinstance(labels, list)):
        raise ValueError('Invalid SHEIN selection identity')
    if len(parts) == 4:
        if parts[3] == 'product' and not sku and not labels:
            return 'product', ''
        raise ValueError('Conflicting product-level selection')
    if any(not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(s,str) and s.strip() for s in pair) for pair in sku):
        raise ValueError('Invalid selected SKU')
    if any(not isinstance(label, str) for label in labels):
        raise ValueError('Invalid selected variant label')
    labels = sorted({label.strip() for label in labels if label.strip()})
    if any(re.fullmatch(r'(?:colo[u]?r|size|talla|couleur|coloris)\s*:?', label, re.I) for label in labels):
        raise ValueError('Unconfirmed SHEIN variant')
    sku = sorted([k.lower(), v.strip()] for k,v in sku)
    if not sku and not labels:
        raise ValueError('Unconfirmed SHEIN variant')
    if archived_key and len(labels) == 1:
        color = re.fullmatch(r'Color: (.+)', labels[0])
        if color:
            legacy = json.dumps([sku, [color[1]]], ensure_ascii=False, separators=(',', ':'))
            if legacy == archived_key:
                return 'variant', legacy
    return 'variant', json.dumps([sku,labels], ensure_ascii=False, separators=(',',':'))
