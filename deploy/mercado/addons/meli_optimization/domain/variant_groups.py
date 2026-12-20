"""Conservative grouping of traditional listing variations by image attribute."""
import hashlib
import json
import re
from .snapshot_image_fetch import validate_url


def color_identity(attrs_by_id):
    """Stable group identity shared by parent snapshots and localized site variants."""
    color = attrs_by_id['COLOR']
    extras = tuple(sorted(
        (key, str(attr.get('value_id') or '') or str(attr.get('value_name') or '').strip().casefold())
        for key, attr in attrs_by_id.items() if key not in ('COLOR', 'SIZE')
    ))
    return ('color', str(color.get('value_id') or '') or color['value_name'].strip().casefold(), extras)


def attribute_signature(identity):
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def traditional_groups(parent):
    if not isinstance(parent,dict) or not isinstance(parent.get('variations'),list) or not isinstance(parent.get('pictures'),list):
        raise ValueError('平台变体或图片数据不完整')
    pictures={}
    for p in parent['pictures']:
        if not isinstance(p,dict) or not isinstance(p.get('id'),str) or p['id'] in pictures:
            raise ValueError('平台图库图片身份无效')
        try: url=validate_url(p.get('secure_url'))
        except ValueError: url=None
        pictures[p['id']]=url
    variations=parent['variations']
    if not variations:
        refs=list(pictures)
        return [{'key':'default','label':'默认商品','variant_ids':[],'sizes':[], 'stock':None,
                 'picture_ids':refs,'picture_urls':[pictures[x] for x in refs], 'selectable':bool(refs and all(pictures[x] for x in refs)),
                 'reason':None if refs and all(pictures[x] for x in refs) else '商品图片缺失'}]
    groups={};seen=set()
    for v in variations:
        if not isinstance(v,dict) or type(v.get('id')) not in (str,int) or not re.fullmatch(r'[0-9]{1,30}',str(v['id'])) or str(v['id']) in seen:
            raise ValueError('平台变体身份无效或重复')
        vid=str(v['id']);seen.add(vid);attrs=v.get('attribute_combinations')
        if not isinstance(attrs,list) or any(not isinstance(a,dict) for a in attrs):raise ValueError('平台变体属性不完整')
        attrs_by_id={a.get('id'):a for a in attrs if isinstance(a.get('id'),str)}
        if len(attrs_by_id)!=len(attrs): raise ValueError('平台变体属性身份缺失或重复')
        color=attrs_by_id.get('COLOR') or {}; name=color.get('value_name')
        if not isinstance(name,str) or not name.strip():
            identity=('individual',vid);label='规格 '+vid
        else:
            identity=color_identity(attrs_by_id);label=name.strip()
        sizes=attrs_by_id.get('SIZE') or {};size=sizes.get('value_name')
        g=groups.setdefault(identity,{'label':label,'variant_ids':[],'sizes':[],'picture_ids':None,'picture_urls':[], 'stock':0,'selectable':True,'reason':None})
        g['variant_ids'].append(vid)
        if isinstance(size,str) and size and size not in g['sizes']:g['sizes'].append(size)
        qty=v.get('available_quantity')
        if type(qty) is not int or qty<0:g['stock']=None
        elif g['stock'] is not None:g['stock']+=qty
        refs=v.get('picture_ids')
        if not isinstance(refs,list) or not refs or len(refs)>50 or any(not isinstance(x,str) or x not in pictures or not pictures[x] for x in refs) or len(set(refs))!=len(refs):
            g['selectable']=False;g['reason']='变体图片缺失或无法验证';continue
        if g['picture_ids'] is None:g['picture_ids']=refs;g['picture_urls']=[pictures[x] for x in refs]
        elif g['picture_ids']!=refs:g['selectable']=False;g['reason']='同组规格的图片或顺序不一致'
    result=[]
    for identity,g in groups.items():
        g['variant_ids'].sort();g['picture_ids']=g['picture_ids'] or []
        g['key']=hashlib.sha256(json.dumps(g['variant_ids'],separators=(',',':')).encode()).hexdigest()
        g['attribute_signature']=attribute_signature(identity)
        result.append(g)
    return result

def bind_site_variations(groups, site_variations):
    """Match whole image groups, never assume site and CBT variation IDs coincide."""
    if not isinstance(groups,list) or not isinstance(site_variations,list):raise ValueError('变体列表缺失')
    if len({tuple(g.get('picture_ids') or []) for g in groups}) != len(groups):
        raise ValueError('母商品图片分组不唯一')
    used=set();result=[]
    for group in groups:
        refs=group.get('picture_ids')
        if not refs or not group.get('variant_ids'):raise ValueError('母商品图片分组不完整')
        members=[v for v in site_variations if isinstance(v,dict) and v.get('picture_ids')==refs]
        if len(members)!=len(group['variant_ids']):raise ValueError('站点与母商品变体组无法完整对应')
        ids=[];quantities=[]
        for v in members:
            vid=str(v.get('id') or '')
            if not re.fullmatch(r'[0-9]{1,30}',vid) or vid in used:raise ValueError('站点变体身份无效')
            used.add(vid);ids.append(vid);quantities.append(v.get('available_quantity'))
        result.append(dict(group,site_variant_ids=sorted(ids),stock=sum(quantities) if all(type(q) is int and q>=0 for q in quantities) else None))
    if len(used)!=len(site_variations):raise ValueError('站点存在未匹配的变体')
    return result

def _color_name_bridge(listing, members):
    """Describe a single group's color and other grouping attributes without mixing ID and name."""
    signatures = set()
    for variant in listing['variations']:
        if str(variant['id']) not in members:
            continue
        attrs = {a['id']: a for a in variant['attribute_combinations']}
        color = attrs.get('COLOR') or {}
        name = color.get('value_name')
        if not isinstance(name, str) or not name.strip():
            return None
        extras = tuple(sorted((key, str(a.get('value_id') or ''), str(a.get('value_name') or '').strip().casefold()
                               if not a.get('value_id') else '') for key,a in attrs.items() if key not in ('COLOR','SIZE')))
        signatures.add((str(color.get('value_id') or ''), name.strip().casefold(), extras))
    return next(iter(signatures)) if len(signatures) == 1 else None


def site_gallery_group(scope, parent, item):
    """Resolve a saved traditional variant group for read-only site image archiving."""
    parents = traditional_groups(parent)
    selected = next((group for group in parents if group['key'] == scope.get('key')
                     and group['variant_ids'] == scope.get('variant_ids')), None)
    if selected is None or selected.get('attribute_signature') != scope.get('attribute_signature'):
        raise ValueError('母商品规格组成或属性已变化，请重新核对')

    if not parent.get('variations') and not item.get('variations'):
        if scope.get('site_variant_ids') or not selected['selectable']:
            raise ValueError('默认商品范围或图库无法确认')
        return selected

    site_ids = scope.get('site_variant_ids')
    individual = not any(attr.get('id') == 'COLOR' and str(attr.get('value_name') or '').strip()
                         for variant in parent['variations'] if str(variant['id']) in selected['variant_ids']
                         for attr in variant['attribute_combinations'])
    if not site_ids or individual:
        bound = bind_site_variations(parents, item.get('variations'))
        matched_ids = next(group['site_variant_ids'] for group in bound if group['key'] == selected['key'])
        if site_ids and matched_ids != site_ids:
            raise ValueError('站点规格组成已变化，请重新核对')
        site_ids = matched_ids
    site_groups = traditional_groups(item)
    site_group = next((group for group in site_groups if group['variant_ids'] == site_ids), None)
    if site_group is None:
        same_identity = next((group for group in site_groups
                              if group.get('attribute_signature') == selected.get('attribute_signature')), {})
        raise ValueError(f'站点规格组成已变化：原有 {len(site_ids)} 个，'
                         f'当前同属性组 {len(same_identity.get("variant_ids", []))} 个，请重新核对')
    if not individual and site_group['attribute_signature'] != selected['attribute_signature']:
        parent_color = _color_name_bridge(parent, selected['variant_ids'])
        site_color = _color_name_bridge(item, site_ids)
        if not (parent_color and site_color and bool(parent_color[0]) != bool(site_color[0])
                and parent_color[1:] == site_color[1:]):
            raise ValueError('站点与母商品颜色或规格属性不一致')
    if not site_group['selectable']:
        raise ValueError(site_group['reason'])
    return site_group


def gallery_append_preserves_inputs(old, new, old_digests, new_digests):
    """Allow reuse only when the synced variant gallery gained a suffix."""
    gallery_fields = {'pictures', 'site_gallery', 'source_image_artifact_ids'}
    if any(old.get(key) != new.get(key) for key in (old.keys() | new.keys()) - gallery_fields):
        return False
    scope = old.get('variant_scope') or {}
    previous, current = old.get('site_gallery'), new.get('site_gallery')
    if (scope.get('model') != 'traditional' or not scope.get('site_variant_ids')
            or not isinstance(previous, dict) or not isinstance(current, dict)):
        return False
    identity = {'source': 'site_variations', 'item_id': old.get('item_id'),
                'site_variant_ids': scope['site_variant_ids']}
    if not identity['item_id'] or any(previous.get(k) != v or current.get(k) != v for k, v in identity.items()):
        return False
    before, after = previous.get('picture_ids'), current.get('picture_ids')
    return (isinstance(before, list) and bool(before) and isinstance(after, list)
            and len(after) > len(before) and after[:len(before)] == before
            and len(old_digests) == len(before) and len(new_digests) == len(after)
            and all(old_digests) and old_digests == new_digests[:len(before)])



def publishable_variants(scope,current,target,site_gallery=None):
    groups=[g for g in current.get('groups',[]) if g.get('key')==scope.get('key') and g.get('variant_ids')==scope.get('variant_ids')]
    if (len(groups)!=1 or groups[0].get('attribute_signature')!=scope.get('attribute_signature')
            or not set(scope.get('site_variant_ids',[])).issubset(set(current.get('site_variation_ids',[])))):
        raise ValueError('平台变体或参考原图已变化，请重新核对')
    variants=target.get('variants') or []
    if not variants:
        if groups[0].get('picture_ids')!=scope.get('picture_ids'):raise ValueError('平台原图已变化，请重新核对')
        return []
    if not scope.get('variant_ids') or not set(scope['variant_ids']).issubset({v['id'] for v in variants}):
        raise ValueError('平台变体组成已变化，请重新核对')
    reference = scope.get('picture_ids')
    if site_gallery is not None:
        group = groups[0]
        if (not isinstance(site_gallery, dict) or site_gallery.get('source') != 'site_variations'
                or site_gallery.get('item_id') != current.get('item_id')
                or not scope.get('site_variant_ids')
                or site_gallery.get('site_variant_ids') != scope['site_variant_ids']
                or group.get('site_variant_ids') != scope['site_variant_ids']
                or not group.get('selectable')):
            raise ValueError('站点原图与所选规格不匹配，请重新核对')
        reference = site_gallery.get('picture_ids')
        if (not reference or reference != group.get('picture_ids')
                or any(v['picture_ids'] != reference for v in variants if v['id'] in scope['variant_ids'])):
            raise ValueError('所选规格的图库与最近同步的站点原图或顺序不一致，请同步原图后重新核对')
    allowed=[v['id'] for v in variants if v['id'] in scope['variant_ids'] and v['picture_ids']==reference]
    if not allowed or (target.get('selected_variant_id') and target['selected_variant_id'] not in allowed):
        raise ValueError('所选规格的原图已变化，请重新核对')
    return allowed
