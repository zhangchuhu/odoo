"""Resolve the selected colour from a single product-tab receipt, without browsing."""
import json
import re
import unicodedata
from urllib.parse import urlsplit

from .detail_link import collection_url, parse_detail_link
from .gallery_evidence_v2 import validate_gallery_evidence


def _name(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('无法核对颜色名称')
    return unicodedata.normalize('NFC', value.strip())


def _selected(evidence):
    options = evidence['options']
    if not isinstance(options, list) or not options:
        raise ValueError('缺少商品颜色选项')
    names, ids = set(), set()
    selected = None
    for option in options:
        name, key = _name(option['name']), option['id']
        if not isinstance(key, str) or key.strip() != key or name in names or (key and key in ids):
            raise ValueError('颜色选项不唯一或标识无效')
        names.add(name)
        ids.add(key)
        for field in ('sku_ids', 'spec_ids'):
            values = option[field]
            if not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values):
                raise ValueError('颜色规格映射无效')
        if name == _name(evidence['selected_name']) and key == evidence['selected_id']:
            selected = option
    if not selected:
        raise ValueError('当前颜色与选项不匹配')
    return selected


def _selectors(selectors, options, selected, images):
    # matched_selectors includes checked size controls. Only a colour-specific
    # mapping can establish which option the link selected.
    explicit = False
    sku = ''
    seen = {}
    for key, value in selectors:
        key = key.lower()
        if seen.setdefault(key, value) != value:
            raise ValueError('链接中的规格互相冲突')
        if key in ('size', 'size_id'):
            continue
        if key == 'top_gallery_url':
            if value != images[0]:
                raise ValueError('首图与所选颜色不匹配')
            continue
        if key == 'color':
            matches = _name(value) == _name(selected['name'])
        elif key == 'color_id':
            matches = value == selected['id']
        elif key in ('sku', 'sku_id', 'sku_code', 'variation', 'variation_id', 'searchvariation'):
            matches = [opt for opt in options if value in opt['sku_ids']] == [selected]
            if key.startswith('sku'):
                if sku and sku != value:
                    raise ValueError('链接中的 SKU 互相冲突')
                sku = value
        elif key in ('spec_id', 'spec_ids', 'spec_gallery_id'):
            # spec_ids may also contain size IDs. Only colour IDs appear in the map.
            values = set(value.split(','))
            matches = [opt for opt in options if values.intersection(opt['spec_ids'])] == [selected]
        else:
            matches = False
        if not matches:
            raise ValueError('链接指定的颜色或规格与当前选中项不匹配')
        explicit = True
    if not explicit and len(options) != 1:
        raise ValueError('请提交明确选中颜色的商品链接')
    return sku


def _gallery(target, observed, images, name, href, option_count):
    platform = target['platform']
    if platform == 'temu':
        if (observed['item'] != target['item'] or observed['selectors'] != target['selectors']
                or observed['images'] != images or len(set(images)) != len(images)
                or any(not re.fullmatch(r'https://img\.kwcdn\.com/product/[\w/-]+\.(?:jpg|jpeg|png|webp)',
                                        image, re.ASCII) for image in images)):
            raise ValueError('Temu 商品、规格或图片清单不匹配')
        return

    identity = platform + ':' + target['item']
    detail, selectors, labels = json.loads(observed['variant'])
    # Direct gallery readers store a query-free detail URL and query selectors
    # separately. Fragment selectors are checked on the complete receipt href.
    url = urlsplit(href)
    query = parse_detail_link(url._replace(fragment='').geturl())
    if (observed['identity'] != identity or observed['detail_url'] != detail
            or detail != url._replace(query='', fragment='').geturl()
            or sorted(selectors) != query['selectors'] or not isinstance(labels, list)):
        raise ValueError('图库商品或规格不匹配')
    colors = set()
    for label in labels:
        match = re.fullmatch(r'Colou?r\s*[:：]\s*(?P<name>.+)', label, re.I)
        if not match and platform == 'mercado-libre-mx':
            match = re.fullmatch(r'Botón (\d+) de (\d+), Seleccionado, (?P<name>.+)', label, re.I)
            if match and (int(match[2]) != option_count or not 1 <= int(match[1]) <= option_count):
                raise ValueError('美客多色板与商品颜色选项不一致')
        if match:
            colors.add(_name(match['name']))
    if colors != {_name(name)}:
        raise ValueError('图库与所选颜色不匹配')
    validate_gallery_evidence(dict(version='gallery_evidence_v2', platform=platform, identity=identity,
                                   variant=observed['variant'], photos=observed['photos']),
                              platform, identity, images)


def resolve_color(target: dict, receipt: dict) -> dict:
    """Verify the page, selected option and ordered originals before deriving keys."""
    try:
        href = receipt['href']
        final = parse_detail_link(href)
        if parse_detail_link(collection_url(href, final)) != target:
            raise ValueError('跳转后商品或规格已变化，请重新提交带选色信息的链接')
        evidence = receipt['color_evidence']
        if receipt['listing'] != evidence['listing']:
            raise ValueError('商品、刊登或选中的规格无法核对')
        result = resolve_selection(target, evidence)
        _gallery(target, receipt['observation'], result['images'], result['color_name'], href, len(evidence['options']))
        return result
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError('缺少有效的选色证据，请重新提交带选色信息的链接') from exc


def resolve_selection(target: dict, evidence: dict) -> dict:
    """Derive the same identity from the stored option and selector evidence."""
    try:
        listing, platform = evidence['listing'], target['platform']
        if (evidence['item'] != target['item']
                or (target['listing'] and listing != target['listing'])
                or evidence['matched_selectors'] != target['selectors']):
            raise ValueError('商品、刊登或选中的规格无法核对')
        if platform == 'mercado-libre-mx':
            if not re.fullmatch(r'MLM[0-9]+', listing):
                raise ValueError('无法核对美客多刊登号')
        elif listing != '':
            raise ValueError('商品刊登号无效')
        images = evidence['images']
        if not isinstance(images, list) or not 1 <= len(images) <= 100:
            raise ValueError('缺少所选颜色的原图清单')
        selected = _selected(evidence)
        sku = _selectors(target['selectors'], evidence['options'], selected, images)
        name = evidence['selected_name']
        key = 'id:' + selected['id'] if selected['id'] else 'value:' + _name(name)
        return dict(platform=platform, item_key=listing or target['item'], color_key=key,
                    color_name=name, sku=sku, images=images, evidence=evidence)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError('缺少有效的选色证据，请重新提交带选色信息的链接') from exc
