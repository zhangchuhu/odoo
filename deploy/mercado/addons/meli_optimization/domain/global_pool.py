"""Shared, deterministic selection rules for ordinary V5 snapshots."""
from .contracts import canonical_hash

VERSION = 'global-pool-v2'
ADMISSION = 'global-fill-v2'
WEIGHTS = 'structure-v2'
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


def policy(platform):
    from .homepage_selection import required_sorts
    return dict(version=VERSION, limit=LIMIT, sorts=list(required_sorts(platform)),
                text_share=80, weights_version=WEIGHTS)


def active(data):
    return (data.get('shortlist') or {}).get('version') == VERSION


def validate(data):
    if (data.get('admission') != ADMISSION or canonical_hash(data['shortlist']) != canonical_hash(policy(data['platform']))
            or data.get('sorts') != data['shortlist']['sorts'] or type(data.get('batch')) is not int
            or data['batch'] != 1 or type(data.get('k')) is not int or not 1 <= data['k'] <= LIMIT
            or data.get('threshold') != 75 or not set(data.get('profiles', ())).issubset(PROFILES)
            or data.get('profile', PROFILES[0]) not in PROFILES):
        raise ValueError('Invalid frozen global pool')


def retired(payload, current):
    old = payload.get('homepage_selection') or {}
    return (current == VERSION and payload.get('search_group_schema') == 5
            and not payload.get('card_only_acceptance') and not active(old)
            and bool(set(old.get('profiles', ())).intersection(PROFILES)))


def _quotas(groups, prior, n):
    if len(groups) == 1:
        return [n]
    popular, rated = groups.values()
    target = (len(prior) + n + 1) // 2 - sum(p[1] == 'popular' for p in prior)
    hot = max(0, n - len(rated), min(n, len(popular), target))
    return [hot, n - hot]


def select_term(policy, exposures, prior_picks):
    """Allocate the remaining places without using up scarce shared items."""
    from .homepage_shortlist import text_score
    validate(policy)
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
            groups[code][pid] = row, *text_score(policy['profile'], policy['source'], card['title'])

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


def pool_stop(size, completed, total):
    if not 0 <= size <= LIMIT or not 1 <= completed <= total <= 4:
        raise ValueError('Invalid pool boundary')
    return 'pool_full' if size == LIMIT else 'terms_exhausted' if completed == total else None


def digest(policy, rounds, reason):
    scope = {k:policy[k] for k in ('company','task','snapshot','platform','sorts','shortlist','admission',
                                   'threshold','batch','terms','term_count','k','profile','source','sha','min_sold')}
    evidence = [{k:r[k] for k in ('index','pages','audit','expected','picks','shortlist_counts')} for r in rounds]
    return canonical_hash([scope, evidence, reason])


def rank(rows):
    from .homepage_selection import ordered_ids, final_reserve_ids
    regular = ordered_ids(rows)
    reserve = final_reserve_ids(rows)
    return dict(regular_ids=regular, reserve_ids=reserve, order=regular + reserve)
