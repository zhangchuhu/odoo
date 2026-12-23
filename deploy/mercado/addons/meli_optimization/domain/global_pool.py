"""Shared, deterministic selection rules for ordinary V5 snapshots."""
from .contracts import canonical_hash

VERSION = 'global-pool-v2'
ADMISSION = 'global-fill-v2'
WEIGHTS = 'structure-v2'
SET_RULES = 'shein-set-v1'
LIMIT = 50
STRUCTURE = {
    'dress.v1': dict(silhouette=16, fit=10, collar=15, length=15, sleeve_length=6, sleeve_shape=4,
                     closure=10, texture=5, cutout=3, belt=4, waist=6, pattern=2, decoration=1, style=3),
    'pants_set.v1': dict(top_shape=16, collar=10, sleeve_length=10, waist=11, pants_shape=20,
                         pants_length=15, texture=8, pattern=5, style=5),
    'skirt_set.v1': dict(top_shape=16, collar=10, sleeve_length=10, waist=11, skirt_shape=20,
                         skirt_length=15, texture=8, pattern=5, style=5),
}
PROFILES = ('dress.v1', 'pants_set.v1', 'skirt_set.v1')


def policy(platform, *, set_rules=None):
    from .homepage_selection import required_sorts
    result = dict(version=VERSION, limit=LIMIT, sorts=list(required_sorts(platform)),
                  text_share=80, weights_version=WEIGHTS)
    if set_rules is not None:
        if platform != 'shein-us' or set_rules != SET_RULES:
            raise ValueError('Invalid set rules')
        result['set_rules'] = SET_RULES
    return result


def text_sales(data):
    return isinstance(data, dict) and data.get('selection_mode') == 'text_sales'


def text_policy(platform, k):
    return dict(version=VERSION, limit=min(2*k, LIMIT), sorts=policy(platform)['sorts'],
                weights_version='text-sales-v1', weights=[60, 30, 10])


def configure_text_sales(data):
    data.update(selection_mode='text_sales', shortlist=text_policy(data['platform'], data['k']),
                admission='text-sales-v1', threshold=None)


def active(data):
    return (isinstance(data, dict) and isinstance(data.get('shortlist'), dict)
            and data['shortlist'].get('version') == VERSION)


def validate(data):
    quick = text_sales(data)
    if type(data.get('k')) is not int or not 1 <= data['k'] <= LIMIT:
        raise ValueError('Invalid target')
    expected = text_policy(data['platform'], data['k']) if quick else policy(
        data['platform'], set_rules=data['shortlist'].get('set_rules'))
    if (data.get('selection_mode', 'visual') not in ('visual','text_sales')
            or data.get('admission') != ('text-sales-v1' if quick else ADMISSION)
            or canonical_hash(data['shortlist']) != canonical_hash(expected)
            or data.get('sorts') != data['shortlist']['sorts'] or type(data.get('batch')) is not int
            or data['batch'] != 1
            or data.get('threshold') != (None if quick else 75) or not set(data.get('profiles', ())).issubset(PROFILES)
            or data.get('profile', PROFILES[0]) not in PROFILES):
        raise ValueError('Invalid frozen global pool')


def retired(payload, *, category=None):
    old = payload.get('homepage_selection') or {}
    if (payload.get('search_group_schema') != 5
            or payload.get('card_only_acceptance') or active(old)):
        return False
    # Before category rollout an ordinary V5 snapshot could have no policy.
    from .homepage_profiles import resolve_profile
    if category is not None:
        return resolve_profile(category) in PROFILES
    garment = str(payload.get('garment') or '').strip().lower()
    profile = resolve_profile(garment)
    if profile:
        return profile in PROFILES
    if old:
        return bool(set(old.get('profiles', ())).intersection(PROFILES))
    config = payload.get('collection_config') or {}
    return (payload.get('collection_mode') == 'card-only-v1' and config.get('homepage_rounds') is True
            and config.get('platform') in ('shein-us','mercado-libre-mx')
            and any(tag in garment for tag in ('连衣裙', '裤装套装', '裙装套装', '长裤套装', '短裤套装', '半身裙套装')))


def _quotas(groups, prior, n):
    if len(groups) == 1:
        return [n]
    popular, rated = groups.values()
    target = (len(prior) + n + 1) // 2 - sum(p[1] == 'popular' for p in prior)
    hot = max(0, n - len(rated), min(n, len(popular), target))
    return [hot, n - hot]


def local_score(points, sold, position):
    # Millionths. Fixed scales keep scores comparable across terms and sorts.
    if (any(type(v) is not int for v in (points, sold, position))
            or not 0 <= points <= 100 or sold < 0 or position < 1):
        raise ValueError('Invalid card metrics')
    return points * 6000 + 300000 * sold // (sold + 1000) + 1000000 // (position + 9)


def local_ranking(profile, points, sold, position):
    from .homepage_selection import VERSION as envelope
    return dict(version=envelope, selection_mode='text_sales', profile=profile, title_points=points,
                page_position=position, sold=sold, total=local_score(points, sold, position),
                eligibility='qualified')


def _local_term(policy, exposures, prior_picks):
    from .homepage_sales import sales_parser
    from .homepage_shortlist import category_conflict, text_score
    parse = sales_parser(policy['platform'])
    sorts = policy['sorts']
    by_sort = {code:dict(text=0, page=0) for code in sorts}
    offset = dict.fromkeys(sorts, 0)
    prior = {p[0] for p in prior_picks}
    remaining = policy['shortlist']['limit'] - len(prior)
    if len(prior) != len(prior_picks) or remaining <= 0:
        raise ValueError('Invalid pool prefix')
    audit, best = [], {}
    for exp in sorted(exposures, key=lambda e:(sorts.index(e['sort_code']),e['batch_index'],e['position'])):
        code, card = exp['sort_code'], exp['card']
        pid = card['product_id']
        offset[code] += 1
        row = [pid,code,exp['batch_index'],exp['position'],'quota_excluded']
        audit.append(row)
        if card.get('is_ad') is not False:
            row[4] = 'ad'
        elif not exp['usable']:
            row[4] = exp['excluded']
        elif pid in prior:
            row[4] = 'duplicate'
        elif category_conflict(policy['profile'], card['title']):
            row[4] = 'category_conflict'
        else:
            points, matches = text_score(policy['profile'], policy['source'], card['title'])
            sold = parse(card['sales_text'])
            if sold is None or sold < policy['min_sold']:
                raise ValueError('Unqualified sales')
            pos = offset[code]
            score = local_score(points, sold, pos)
            key = (-score, -points, -sold, len(audit), pid)
            if pid in best:
                if best[pid][0] <= key:
                    row[4] = 'duplicate'
                    continue
                best[pid][1][4] = 'duplicate'
            best[pid] = key, row, [points, matches, pos, score]
    chosen = sorted(best.values())[:remaining]
    picks = []
    # Commit in page order so the recorded audit can be replayed independently.
    for _, row, fields in sorted(chosen, key=lambda entry:entry[0][3]):
        row[4] = 'candidate'
        by_sort[row[1]]['text'] += 1
        picks.append(row[:4]+['text']+fields)
    return dict(selected=[tuple(p[1:4]) for p in picks], audit=audit, picks=picks,
                remaining=remaining-len(picks), counts=dict(eligible=len(best), excluded=len(best)-len(picks),
                by_sort=by_sort, zero=sum(p[5]==0 for p in picks)))


def select_term(policy, exposures, prior_picks):
    """Allocate the remaining places without using up scarce shared items."""
    from .homepage_shortlist import text_score
    validate(policy)
    if text_sales(policy):
        return _local_term(policy, exposures, prior_picks)
    from .homepage_selection import ignored_set_fields
    ignored = {'length' if k == 'skirt_length' else k for k in ignored_set_fields(policy)}
    sorts = policy['sorts']
    groups = {code: {} for code in sorts}
    prior = {p[0] for p in prior_picks}
    if len(prior) != len(prior_picks) or len(prior) >= LIMIT:
        raise ValueError('Invalid pool prefix')
    audit, picks, counts = [], [], {}
    for exp in sorted(exposures, key=lambda e: (sorts.index(e['sort_code']), e['batch_index'], e['position'])):
        code, card = exp['sort_code'], exp['card']
        pid = card['product_id']
        row = [pid, code, exp['batch_index'], exp['position'], 'quota_excluded']
        audit.append(row)
        if card.get('is_ad') is not False:
            row[4] = 'ad'
        elif not exp['usable']:
            row[4] = exp['excluded']
        elif pid in prior or pid in groups[code]:
            row[4] = 'duplicate'
        else:
            groups[code][pid] = row, *text_score(
                policy['profile'], policy['source'], card['title'], ignored_axes=ignored)

    eligible = len(set().union(*groups.values()))
    n = min(LIMIT - len(prior), eligible)
    quotas = _quotas(groups, prior_picks, n)
    pages = (len(prior) + n) // 5 - len(prior) // 5
    # For two sorts, rounding the first half up implements largest remainder.
    first = (2 * pages * quotas[0] + n) // (2 * n) if n else 0
    overlap = len(groups.get('rated', {})) - quotas[-1]
    selected = set()
    for code, quota, page in zip(sorts, quotas, (first, pages - first)):
        group = groups[code]
        chosen = {}
        for pid in selected & group.keys():
            group[pid][0][4] = 'duplicate'
        for source, ids, cap in (('text', sorted(group, key=lambda p: -group[p][1]), quota-page),
                                 ('page', group, quota)):
            for pid in ids:
                if len(chosen) == cap:
                    break
                if pid in selected:
                    continue
                if code == 'popular' and pid in groups['rated']:
                    if not overlap:
                        continue
                    overlap -= 1
                selected.add(pid)
                chosen[pid] = source
        if len(chosen) != quota:
            raise ValueError('Infeasible quota')
        counts[code] = dict(text=quota-page, page=page)
        for pid, (row, points, matches) in group.items():
            if pid in chosen:
                row[4] = 'candidate'
                picks.append(row[:4] + [chosen[pid], points, matches])
    return dict(selected=[tuple(p[1:4]) for p in picks], audit=audit, picks=picks,
                remaining=LIMIT-len(prior)-n,
                counts=dict(eligible=eligible, excluded=eligible-n, by_sort=counts,
                            zero=sum(p[5] == 0 for p in picks)))


def pool_stop(size, completed, total, *, limit=LIMIT):
    if not 0 <= size <= limit <= LIMIT or not 1 <= completed <= total <= 4:
        raise ValueError('Invalid pool boundary')
    return 'pool_full' if size == limit else 'terms_exhausted' if completed == total else None


def digest(policy, rounds, reason):
    scope = {k:policy[k] for k in ('company','task','snapshot','platform','sorts','shortlist','admission',
                                   'threshold','batch','terms','term_count','k','profile','source','sha','min_sold')}
    evidence = [{k:r[k] for k in ('index','pages','audit','expected','picks','shortlist_counts')} for r in rounds]
    # Bind the scoring implementation, so pre-version Workers cannot sign
    # observations for a sealed set pool with their old scoring algorithm.
    from .homepage_selection import uses_set_rules
    if uses_set_rules(policy):
        scope['scoring'] = SET_RULES
    return canonical_hash([scope, evidence, reason])


def first_seen(rounds):
    # The credited sort can differ from the first valid sighting of the same item.
    seen = {}
    for i, exposure in enumerate((a for r in rounds for a in r['audit']), 1):
        if exposure[4] in ('candidate','duplicate','quota_excluded'):
            seen.setdefault(exposure[0], i)
    return seen


def rank(rows):
    from .homepage_selection import ordered_ids, final_reserve_ids
    regular = ordered_ids(rows)
    reserve = final_reserve_ids(rows)
    return dict(regular_ids=regular, reserve_ids=reserve, order=regular + reserve)
