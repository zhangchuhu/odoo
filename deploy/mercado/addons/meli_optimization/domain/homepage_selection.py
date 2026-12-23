"""Pure scoring and ordering shared by the research worker and Odoo."""
from . import global_pool, homepage_sales, homepage_shortlist as shortlist
from fractions import Fraction
import re

from . import visual_ranking as vr, homepage_profiles as profiles

VERSION = 'homepage-visual-v1'


def required_sorts(platform):
    if platform == 'shein-us':
        return ('popular', 'rated')
    if platform == 'mercado-libre-mx':
        return ('default',)
    raise ValueError('Unsupported homepage platform')


def snapshot_settings(platform, get, *, ordinary_v5):
    # Once deployed the ordinary V5 protocol is fixed. Only profile permissions vary.
    return settings(platform, lambda key: (global_pool.VERSION if ordinary_v5 else None)
                    if key == 'shortlist' else get(key))


def settings(platform, get):
    policy = _settings(platform, get)
    if get('shortlist') == global_pool.VERSION and platform in ('shein-us', 'mercado-libre-mx'):
        allowed = (policy or {}).get('profiles', [])
        return dict(version=VERSION, proof_version=2, platform=platform, batch=1, threshold=75,
                    profiles=[p for p in allowed if p in global_pool.PROFILES],
                    sorts=list(required_sorts(platform)), shortlist=global_pool.policy(platform),
                    admission=global_pool.ADMISSION)
    if policy and get('shortlist') == shortlist.VERSION:
        policy['profiles'] = [x for x in policy['profiles'] if x in ('dress.v1','pants_set.v1','skirt_set.v1')]
        if not policy['profiles']:
            return None
        policy.update(shortlist=shortlist.quota(platform), admission=shortlist.ADMISSION)
    return policy


def _settings(platform, get):
    if platform == 'mercado-libre-mx':
        requested = {key.strip() for key in (get('mx') or '').split(',')}
        allowed = [key for key in profiles.CATEGORIES if key in requested]
        return dict(version=VERSION, proof_version=2, platform=platform, profiles=allowed,
                    sorts=list(required_sorts(platform)), batch=5 if get('batch') == '5' else 1) if allowed else None
    if platform != 'shein-us' or get('shein') not in ('dress', 'apparel'):
        return None
    allowed = ['dress.v1']
    if get('shein') == 'apparel':
        requested = {key.strip() for key in (get('profiles') or '').split(',')}
        allowed.extend(key for key in profiles.WEIGHTS if key in requested)
    return dict(version=VERSION, proof_version=2, platform=platform, profiles=allowed,
                sorts=list(required_sorts(platform)), batch=5 if get('batch') == '5' else 1)


def enabled(policy):
    return isinstance(policy, dict) and policy.get('version') == VERSION


def uses_set_rules(policy):
    return (global_pool.active(policy) and policy.get('platform') == 'shein-us'
            and policy.get('selection_mode', 'visual') == 'visual'
            and policy.get('profile') in profiles.IGNORED_SET_FIELDS
            and policy['shortlist'].get('set_rules') == global_pool.SET_RULES)


def ignored_set_fields(policy):
    return profiles.IGNORED_SET_FIELDS[policy['profile']] if uses_set_rules(policy) else ()


def score_for(policy, source, candidate, level):
    weights = global_pool.WEIGHTS if global_pool.active(policy) else 'legacy'
    if uses_set_rules(policy):
        weights = global_pool.SET_RULES
    return score(policy['profile'], source, candidate, level, platform=policy.get('platform'),
                 weights_version=weights)


def source_review_reasons(policy, source):
    """Return None for an admissible source, otherwise the reasons for review."""
    evidence = score_for(policy, source, source, 'competitor')
    return None if evidence['eligibility'] == 'qualified' else evidence['reasons']


def score(profile, source, candidate, level, *, weights_version='legacy', platform=None):
    if weights_version not in ('legacy',global_pool.WEIGHTS,global_pool.SET_RULES):
        raise ValueError('Unknown scoring table')
    extra = {} if weights_version == 'legacy' else dict(weights_version=weights_version)
    if profile != 'dress.v1':
        return dict(profiles.score(profile, source, candidate, level, platform=platform, **extra), version=VERSION, profile=profile, **extra)
    result = vr.score_dress(source, candidate, {}, level, **extra)
    result.pop('market')
    result.pop('total')
    return dict(result, version=VERSION, profile=profile, **extra)


def rank_key(row):
    value = row['score']
    if global_pool.text_sales(value):
        return (-value['total'], -value['title_points'], -value['sold'], row['first_seen'], row['identity'])
    return (-Fraction(value['matched_weight'], value['source_weight']),
            -value['comparable_weight'], -(row['metrics']['sold_lower_bound'] or 0),
            row['first_seen'], row['identity'])


def ordered_ids(rows):
    eligible = (row for row in rows if not row.get('unavailable') and row['score']['eligibility'] == 'qualified')
    return [row['identity'] for row in sorted(eligible, key=rank_key)]


def reservable(value):
    return (value['eligibility'] in ('record', 'exclude') and not value['reasons']
            and profiles.source_covered(value.get('profile'), value.get('weights_version'), value['source_weight'])
            and value['comparable_weight'] * 5 >= value['source_weight'] * 4
            and value['matched_weight'] * 100 < value['source_weight'] * 75)


def final_reserve_ids(rows):
    pool = (r for r in rows if not r.get('unavailable') and reservable(r['score']))
    return [row['identity'] for row in sorted(pool, key=rank_key)]


def card_digest(card):
    from .contracts import canonical_hash
    return canonical_hash([card[k] for k in ('product_id','title','url','thumbnail_url','query','rank','sales_text')])


def verify_card_gallery(original, identity, variant, images):
    """Bind a locally ranked search card to its selected variant and original gallery."""
    import json
    from urllib.parse import parse_qsl, urlsplit
    from .gallery_evidence_v2 import gallery_image_identity, normalize_shein_variant
    platform, pid = identity.split(':', 1)
    manifest = original['ranking_manifest']
    if (not global_pool.text_sales(manifest) or manifest['platform'] != platform
            or original['photos'] or original['visual']):
        raise ValueError('Unexpected selection evidence')
    card, = [c for b in original['batches'] for c in b['cards'] if c['product_id'] == pid]
    if card['is_ad'] is not False or card_digest(card) != manifest['decisions'][pid]['card']:
        raise ValueError('Search card changed')
    selection = json.loads(variant)
    if not isinstance(selection, list) or not selection or not isinstance(selection[0], str):
        raise ValueError('Invalid selected variant')
    if platform == 'shein-us':
        normalize_shein_variant(variant, pid)
    else:
        url = urlsplit(selection[0])
        match = re.search(r'(?<![a-z0-9])MLM[-_ ]*([0-9]+)(?![0-9])', url.path, re.I)
        if (platform != 'mercado-libre-mx' or url.scheme != 'https'
                or url.hostname not in ('articulo.mercadolibre.com.mx', 'www.mercadolibre.com.mx')
                or url.username or url.password or url.port not in (None,443)
                or {'p','up'}.intersection(url.path.casefold().split('/'))
                or not match or 'MLM'+match[1] != pid or len(selection) != 3
                or not isinstance(selection[1], list) or not isinstance(selection[2], list)
                or any(not isinstance(pair, list) or len(pair) != 2
                       or not all(isinstance(v, str) and v.strip() for v in pair) for pair in selection[1])
                or any(not isinstance(v, str) for v in selection[2])):
            raise ValueError('Invalid Mercado gallery selection')
    selectors = {'sku','skucode','sku_code','skuid','sku_id','searchvariation','attributes',
                 'variation','variationid','variation_id','color','colorid','color_id','size','sizeid','size_id'}
    requested = {(k.casefold(), v) for k, v in parse_qsl(urlsplit(card['url']).query) if k.casefold() in selectors}
    if not requested.issubset({(k.casefold(), v) for k, v in selection[1]}):
        raise ValueError('Gallery selection differs from the card link')
    key = gallery_image_identity(card['thumbnail_url'], platform)
    originals = [gallery_image_identity(url, platform) for url in images]
    if not originals or (platform == 'mercado-libre-mx' and key not in originals):
        raise ValueError('Gallery lacks the selected card image')


def item_digest(item):
    from .contracts import canonical_hash
    return canonical_hash([item[k] for k in ('item_id','title','raw_url','image_url','query','position','sold_display')])


def ranking_value(score):
    return score['total'] if global_pool.text_sales(score) else score['visual']


def entry(item):
    from .contracts import canonical_hash
    proof = {k:item[k] for k in ('ranking','sort_code','query_index','query','screenshot_sha',
                                  'sold_display','sold_lower_bound','selection_reason','original_rank','first_seen')}
    if global_pool.text_sales(item['ranking']):
        proof['card'] = item_digest(item)
    else:
        proof['photo_sha256'] = item['photo_sha256']
    if 'admission' in item:
        proof['admission'] = item['admission']
    return [item['query_index'],item['original_rank'],item['first_seen'],item['sold_lower_bound'],
            ranking_value(item['ranking']),item['item_id'],canonical_hash(proof)]


def valid_ranked_item(item):
    try:
        value = item['ranking']
        if global_pool.text_sales(value):
            return (value['profile'] in global_pool.PROFILES and item['selection_reason']=='text_sales'
                    and item['sort_code'] in required_sorts(item['platform']) and item.get('is_ad') is False
                    and item.get('visual_features') is None
                    and not any(k in item for k in ('admission','photo_sha256','design_comparison'))
                    and value == global_pool.local_ranking(value['profile'],value['title_points'],
                                                         item['sold_lower_bound'],value['page_position']))
        source = {k:v['source'] for k,v in value['parts'].items()}
        candidate = {k:v['candidate'] for k,v in value['parts'].items()}
        allowed = (reservable(value) if item.get('admission') == 'reserve'
                   else 'admission' not in item and value['eligibility'] == 'qualified')
        return (allowed and item['sort_code'] in required_sorts(item['platform'])
                and value == score(value['profile'],source,candidate,item['selection_reason'],
                                   platform=item['platform'], weights_version=value.get('weights_version','legacy')))
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


def valid_manifest(manifest, company, task, snapshot, k):
    from .contracts import canonical_hash
    try:
        m = manifest
        if (not enabled(m) or (m['company'],m['task'],m['snapshot'],m['k']) != (company,task,snapshot,k)
                or m['digest'] != canonical_hash({a:b for a,b in m.items() if a!='digest'})
                or m['sorts'] != list(required_sorts(m['platform'])) or not 1 <= len(m['rounds']) <= (4 if m['platform']=='shein-us' else 9)):
            return False
        limited = shortlist.active(m)
        if limited and (m.get('proof_version') != 2 or type(m['term_count']) is not int
                        or not 1 <= len(m['rounds']) <= m['term_count'] <= 4):
            return False
        shared = global_pool.active(m)
        if shared and not valid_pool(m):
            return False
        sightings = global_pool.first_seen(m['rounds']) if shared else {}
        all_rows = {}
        seen, order, reserves = set(), [], {}
        reasons = {'duplicate','candidate','unknown_sales','below_threshold','missing_or_invalid_evidence','conflict'}
        if limited:
            reasons.update(('ad','quota_excluded'))
        quick = global_pool.text_sales(m)
        shein_set = m['platform'] == 'shein-us' and m.get('profile') in ('skirt_set.v1', 'pants_set.v1')
        if (quick or shein_set) and source_review_reasons(m, m['source']) is not None:
            return False
        if quick:
            if not shared:
                return False
            reasons.add('category_conflict')
        last_seen = 0
        for index, record in enumerate(m['rounds']):
            if (index != record['index'] or [p['sort'] for p in record['pages']] != m['sorts']
                    or not all(p['shots'] for p in record['pages'])):
                return False
            shots = {p['sort']:p['shots'] for p in record['pages']}
            if any(not re.fullmatch('[a-f0-9]{64}', sha) for batch in shots.values() for sha in batch):
                return False
            positions = {}
            for pid, code, batch, position, reason in record['audit']:
                if (not 0 <= batch < len(shots[code]) or position != positions.get((code,batch),0)
                        or reason not in reasons):
                    return False
                positions[code,batch] = position+1
            expected = [r[0] for r in record['audit'] if r[4]=='candidate']
            if limited and (len(expected) > (global_pool.LIMIT if shared else 20) or expected != [pick[0] for pick in record['picks']]):
                return False
            if record['expected'] != expected:
                return False
            rows = []
            for slot, pid in enumerate(expected):
                if pid in seen:
                    return False
                seen.add(pid)
                d = m['decisions'][pid]
                if quick:
                    pick = record['picks'][slot]
                    points, matches = shortlist.text_score(m['profile'],m['source'],d['title'])
                    pos = 1 + sum(a[1]==pick[1] and a[2:4]<pick[2:4] for a in record['audit'])
                    value = global_pool.local_ranking(m['profile'],points,d['sold'],pos)
                    if (set(d) != {'title','card','sold','page_position','first_seen'}
                            or not re.fullmatch('[a-f0-9]{64}',d['card']) or pos != d['page_position']
                            or pick[4:] != ['text',points,matches,pos,value['total']]
                            or shortlist.category_conflict(m['profile'],d['title'])):
                        return False
                else:
                    if d == {'unavailable':'thumbnail_failed_twice'}:
                        continue
                    value = score_for(m,m['source'],d['features'],d['level'])
                if (d['sold'] < m['min_sold'] or (not quick and not re.fullmatch('[a-f0-9]{64}', d['photo']))
                        or type(d['first_seen']) is not int
                        or (d['first_seen'] != sightings[pid] if shared else d['first_seen'] <= last_seen)):
                    return False
                last_seen = d['first_seen']
                rows.append(dict(identity=pid,score=value,first_seen=d['first_seen'],metrics={'sold_lower_bound':d['sold']}))
            if shared:
                all_rows.update((row['identity'],dict(row,index=index)) for row in rows)
                continue
            if record['order'] != ordered_ids(rows):
                return False
            by_id = {r['identity']:r for r in rows}
            if limited:
                for row in rows:
                    if reservable(row['score']):
                        reserves[row['identity']] = dict(row, index=index)
            for pid in record['order']:
                row = by_id[pid]
                order.append([index,len(order)+1,row['first_seen'],row['metrics']['sold_lower_bound'],ranking_value(row['score']),pid])
        if shared:
            ranked = global_pool.rank(list(all_rows.values()))
            if m['reserve_ids'] != ranked['reserve_ids']:
                return False
            for rank, pid in enumerate(ranked['order'], 1):
                row = all_rows[pid]
                order.append([row['index'],rank,row['first_seen'],row['metrics']['sold_lower_bound'],
                              ranking_value(row['score']),pid])
        elif limited:
            ids = final_reserve_ids(reserves.values()) if len(m['rounds']) == m['term_count'] else []
            if m['reserve_ids'] != ids:
                return False
            for pid in ids:
                row = reserves[pid]
                order.append([row['index'],len(order)+1,row['first_seen'],row['metrics']['sold_lower_bound'],
                              ranking_value(row['score']),pid])
        elif 'reserve_ids' in m:
            return False
        return set(m['decisions']) == seen and [entry[:6] for entry in m['order']] == order
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        return False


def bound_item(manifest, item):
    decision = manifest['decisions'].get(item['item_id'])
    try:
        record = manifest['rounds'][item['query_index']]
        code = item['sort_code']
        shots = next(p['shots'] for p in record['pages'] if p['sort']==code)
        if not any(pid==item['item_id'] and sort==code and reason=='candidate'
                   and shots[batch]==item['screenshot_sha']
                   for pid,sort,batch,_,reason in record['audit']):
            return False
    except (KeyError, StopIteration, IndexError, TypeError):
        return False
    if (item.get('admission') == 'reserve') != (item['item_id'] in manifest.get('reserve_ids', [])):
        return False
    if global_pool.text_sales(manifest):
        return bool(decision and valid_ranked_item(item) and global_pool.text_sales(item['ranking'])
                    and item['ranking']['profile']==manifest['profile'] and item['platform']==manifest['platform']
                    and decision['card']==item_digest(item) and decision['title']==item['title']
                    and decision['sold']==item['sold_lower_bound'] and decision['first_seen']==item['first_seen']
                    and item['ranking']['page_position']==decision['page_position']
                    and item['ranking']['title_points']==shortlist.text_score(manifest['profile'],manifest['source'],item['title'])[0])
    return (decision and decision.get('first_seen') == item['first_seen']
            and decision.get('sold') == item['sold_lower_bound'] and decision.get('photo') == item['photo_sha256']
            and item['platform']==manifest['platform'] and decision['level']==item['selection_reason']
            and item['ranking']==score_for(manifest,manifest['source'],decision['features'],decision['level']))


def reference(manifest):
    return dict({k:manifest[k] for k in ('version','digest','company','task','snapshot','k')},
                decision_count=len(manifest['decisions']))


def valid_pool(m):
    from .contracts import canonical_hash
    global_pool.validate(m)
    size = 0
    for idx, record in enumerate(m['rounds'], 1):
        if size >= m['shortlist']['limit'] or record['index'] != idx-1:
            return False
        size += len(record['expected'])
    stop = global_pool.pool_stop(size,len(m['rounds']),m['term_count'],limit=m['shortlist']['limit'])
    return bool(size and stop and stop == m['stop_reason']
                and m['pool_digest'] == global_pool.digest(m,m['rounds'],stop)
                and m['score_digest'] == canonical_hash([m['pool_digest'],m['decisions']]))


def can_finish(manifest, confirmed):
    if global_pool.active(manifest):
        return type(confirmed) is int and 0 < confirmed <= manifest['k'] and valid_pool(manifest)
    return 0 < confirmed <= manifest['k'] and (
        confirmed == manifest['k'] or len(manifest['rounds']) == manifest['term_count'])


def check_proof(manifest, proof, *, terms=None, candidates=()):
    from .contracts import canonical_hash
    try:
        if not proof or len(proof) != len(manifest['rounds']):
            return False
        limited = shortlist.active(manifest)
        if limited and terms is not None and (len(terms) != manifest['term_count']
                or [group[0]['query'] for group in proof] != terms[:len(proof)]):
            return False
        shared = global_pool.active(manifest)
        if shared and not valid_pool(manifest):
            return False
        prior_picks = []
        seen, picked = set(), {}
        for idx, (record, group) in enumerate(zip(manifest['rounds'],proof)):
            if (record['index'] != idx or [p['sort'] for p in group] != manifest['sorts']
                    or len(record['pages']) != len(group)):
                return False
            audit, expected, entries = [], [], []
            prior = set(seen)
            for page, read in zip(record['pages'],group):
                shots = [s for s, _ in read['batches']]
                if (not shots or page != dict(sort=read['sort'], shots=shots, end=shots[-1], empty=read['empty'])
                        or read['empty'] != (not any(cards for _,cards in read['batches']))
                        or not read['query'] or read['query'] != group[0]['query']):
                    return False
                for i, (_, cards) in enumerate(read['batches']):
                    for j, raw in enumerate(cards):
                        if limited:
                            pid, reason, verdict, title, ad, sales, base = raw
                            if (type(ad) is not bool or not isinstance(title,str) or not title.strip()
                                    or base not in (None, 'unknown_sales','below_threshold','conflict','missing_or_invalid_evidence')
                                    or (not base and not sales)):
                                return False
                            entries.append(dict(card=dict(product_id=pid,title=title,is_ad=ad,sales_text=sales),
                                                sort_code=read['sort'],batch_index=i,position=j,
                                                usable=base is None, excluded=base))
                        else:
                            pid, reason, verdict = raw
                        audit.append([pid,read['sort'],i,j,reason])
                        if not limited and reason == 'duplicate' and pid not in seen:
                            return False
                        if reason != 'candidate':
                            continue
                        if pid in seen or canonical_hash(manifest['decisions'][pid]) != verdict:
                            return False
                        expected.append(pid)
                        seen.add(pid)
            if limited:
                parse = homepage_sales.sales_parser(manifest['platform'])
                bounds = homepage_sales.bounds_for(manifest['platform'], entries)
                for exp, row in zip(entries, audit, strict=True):
                    pid = row[0]
                    lo, hi = bounds.get(pid, (0,0))
                    card = exp['card']
                    sold = parse(card['sales_text'])
                    reason = ('conflict' if lo > hi else 'unknown_sales' if sold is None
                              else 'below_threshold' if sold < manifest['min_sold']
                              else None if exp['usable'] else 'missing_or_invalid_evidence')
                    if exp['excluded'] != reason:
                        return False
                    if row[4] == 'candidate':
                        decision = manifest['decisions'][pid]
                        if 'unavailable' not in decision and decision['sold'] != sold:
                            return False
                        if global_pool.text_sales(manifest) and decision['title'] != card['title']:
                            return False
                        picked[pid] = (card['title'],card['sales_text'])
                if shared:
                    replay = global_pool.select_term(manifest,entries,prior_picks)
                    prior_picks.extend(replay['picks'])
                else:
                    replay = shortlist.select(manifest, entries, prior)
                if (replay['audit'] != audit or record['cards_digest'] != canonical_hash(group)
                        or canonical_hash([record['picks'], record['shortlist_counts']]) !=
                           canonical_hash([replay['picks'], replay['counts']])):
                    return False
            if record['audit'] != audit or record['expected'] != expected:
                return False
        if limited and any(picked[c['item_id']] != (c['title'],c['sold_display']) for c in candidates):
            return False
        return seen == set(manifest['decisions'])
    except (IndexError, KeyError, ValueError, TypeError, AttributeError):
        return False


def valid_slot(manifest, confirmed, skips, identity, *, registered=None):
    if not isinstance(skips,list) or any(not isinstance(s,dict) or s.get('reason') != 'retry_exhausted'
           or (registered or {}).get(s.get('identity')) != s.get('attempts') for s in skips):
        return False
    return vr.valid_slot(manifest, confirmed, skips, identity, platform=manifest['platform'])


def decision_page(result, page):
    manifest = result['ranking_manifest']
    if not enabled(manifest) or type(page) is not int or page < 0:
        raise ValueError('Invalid decision page')
    ranks = {row[5]:rank for rank,row in enumerate(manifest['order'],1)}
    selected = {item['item_id'] for item in result['candidates']}
    items = [(r['index'],pid) for r in manifest['rounds'] for pid in r['expected']]
    items.sort(key=lambda pair:ranks.get(pair[1],len(items)+1))
    rows = []
    for term,pid in items[page*20:page*20+20]:
        d = manifest['decisions'][pid]
        row = dict(term=term+1, item_id=pid, selected=pid in selected, rank=ranks.get(pid))
        if global_pool.text_sales(manifest):
            points = shortlist.text_score(manifest['profile'],manifest['source'],d['title'])[0]
            row.update(score=global_pool.local_score(points,d['sold'],d['page_position'])/10000,
                       selection_mode='text_sales', reason='快速采集', differences=[], missing=[])
        elif d.get('unavailable'):
            row.update(reason='图片不可用',score=None)
        else:
            v = score_for(manifest,manifest['source'],d['features'],d['level'])
            if uses_set_rules(manifest):
                raw = profiles.normalize_observation(manifest['profile'], d['features'])
                row.update(raw_category=raw['category']['value'],
                           effective_category=v['parts']['category']['candidate'],
                           top_type=raw['top_type']['value'], bottom_type=raw['bottom_type']['value'])
            reason = {'reject':'硬条件不符','review':'待复核','qualified':'已入选' if pid in selected else '未入选'}
            row.update(reason=reason.get(v['eligibility'],'相似度不足'),score=v['visual']/10000,
                       differences=[key for key,part in v['parts'].items() if part['status']=='difference'],
                       missing=[key for key,part in v['parts'].items() if part['status']=='unknown'])
        if 'shortlist' in manifest:
            record = manifest['rounds'][term]
            pick = next(p for p in record['picks'] if p[0] == pid)
            labels = dict(category='品类',structure='结构',length='长度',collar='领型',
                          sleeve_length='袖长',texture='材质',style='风格')
            row.update(channel='文字择优' if pick[4]=='text' else '排名补充',
                       text_score=pick[5], matches=[labels[key] for key in pick[6]],
                       sort={'popular':'Most Popular','rated':'Top Rated','default':'默认排序'}[pick[1]],
                       page_position=1+sum(a[1]==pick[1] and a[2:4]<pick[2:4] for a in record['audit']))
            if pid in manifest['reserve_ids']:
                row['reason'] = '择优递补入库' if pid in selected else '递补候选未入库'
            elif pid in selected:
                row['reason'] = '快速采集入库' if global_pool.text_sales(manifest) else '常规录取'
        rows.append(row)
    return dict(rows=rows,page=page,more=len(items)>(page+1)*20)


def valid_counts(data, policy):
    info = data['shortlist_counts']
    if not isinstance(info,dict) or set(info) != {'by_sort','eligible','zero','excluded'}:
        return False
    if any(type(info[k]) is not int or info[k]<0 for k in ('eligible','zero','excluded')):
        return False
    by_sort = info['by_sort']
    if global_pool.active(policy):
        n = data.get('expected')
        pages = 0 if global_pool.text_sales(policy) else n//5 if type(n) is int else 0
        return (type(n) is int and 0 <= n <= global_pool.LIMIT and info['zero'] <= n
                and info['eligible']-info['excluded'] == n and isinstance(by_sort,dict)
                and set(by_sort) == set(policy['sorts']) and data.get('sort') in by_sort
                and data.get('sort_total') == len(by_sort)
                and all(isinstance(c,dict) and set(c)=={'text','page'}
                        and all(type(v) is int and v>=0 for v in c.values()) for c in by_sort.values())
                and sum(c['page'] for c in by_sort.values()) == pages
                and sum(c['text'] for c in by_sort.values()) == n-pages)
    caps = policy['shortlist']['by_sort']
    if not isinstance(by_sort,dict) or set(by_sort)!=set(caps):
        return False
    total = 0
    for code, count in by_sort.items():
        if (not isinstance(count,dict) or set(count)!=set(caps[code])
                or any(type(v) is not int or not 0 <= v <= caps[code][k] for k,v in count.items())
                or (count['page'] and count['text'] != caps[code]['text'])):
            return False
        total += count['text'] + count['page']
    return (info['zero'] <= total == data.get('expected') == info['eligible']-info['excluded']
            and data.get('sort') in caps and data.get('sort_total') == len(caps)
            and data.get('term') in range(1,5))


def valid_progress(data, k, policy=None):
    info = data.get('shortlist_counts') or {}
    if 'shortlist_counts' in data:
        if not policy or not shortlist.active(policy) or not valid_counts(data,policy):
            return False
        data = dict(data)
        del data['shortlist_counts']
    elif policy and shortlist.active(policy) and data.get('phase') in ('visual','gallery'):
        return False
    if policy and global_pool.active(policy):
        fields = ('pool_limit','exposures','rejected','completed_terms','expected','processed','term',
                  'unavailable','review','round_passed','evaluated_count')
        if any(type(data.get(key)) is not int or data[key]<0 for key in fields):
            return False
        n, done, phase = data['expected'], data['completed_terms'], data.get('phase')
        if global_pool.text_sales(policy):
            if data.get('selection_mode') != 'text_sales' or phase=='visual':
                return False
            data = {key:v for key,v in data.items() if key!='selection_mode'}
        limit = policy['shortlist']['limit']
        if ('pool_stop' not in data or n>limit or data['pool_limit'] != limit or data['term'] > 4
                or data['pool_stop'] not in (None,'pool_full','terms_exhausted')
                or (data['pool_stop']=='pool_full') != (n==limit)
                or (phase in ('visual','gallery') and not data['pool_stop'])
                or done != data['term'] - int(not data['pool_stop'])
                or data['exposures'] < info.get('eligible',0)
                or n != data.get('unique_count') or data['processed'] != data['evaluated_count']+data['unavailable']
                or data['review']+data['rejected']+data['round_passed'] > data['evaluated_count']
                or (phase=='gallery' and n != data['processed'])):
            return False
        data = {k:v for k,v in data.items() if k not in ('pool_limit','exposures','rejected','completed_terms','pool_stop')}
    counts = {'term','sort_count','sort_total','expected','processed','unavailable','review','round_passed',
              'unique_count','evaluated_count','qualified_count','k'}
    return (enabled(data) and set(data)==counts|{'version','phase','sort','stop_reason'}
            and all(type(data[field]) is int and data[field]>=0 for field in counts)
            and data['phase'] in ('search','visual','gallery','paused') and data['k']==k
            and data['sort'] in ('popular','rated','default') and data['stop_reason'] is None
            and 1<=data['term']<=9 and data['sort_count']<=data['sort_total']<=2
            and data['processed']<=data['expected']<=data['unique_count']
            and data['qualified_count']<=data['evaluated_count']<=data['unique_count'])
