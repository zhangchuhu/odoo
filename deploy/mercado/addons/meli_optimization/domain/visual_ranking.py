"""Versioned SHEIN dress rubric, shared by the host and server."""
import re
from decimal import Decimal, ROUND_HALF_UP

VERSION = 'shein-ranked-v1'
WEIGHTS = dict(silhouette=12, fit=8, collar=15, length=15, sleeve_length=6, sleeve_shape=4,
               closure=10, texture=6, cutout=4, belt=6, waist=4, pattern=3, decoration=2, style=5)
OPTIONS = dict(
    category='dress top skirt pants shorts set jumpsuit coat',
    garment_kind='single_dress set multiple',
    silhouette='a_line straight sheath fit_and_flare bodycon mermaid empire wrap shift trapeze',
    fit='regular fitted loose relaxed oversized slim',
    collar='shirt_collar v_neck round_neck square_neck sweetheart halter off_shoulder boat_neck high_neck strapless scoop',
    length='mini knee midi long', sleeve_length='sleeveless short half three_quarter long',
    sleeve_shape='none puff bell straight fitted flutter bishop balloon cap batwing',
    closure='button_front zip pullover wrap tie', texture='lace smooth ribbed pleated knitted satin textured denim mesh',
    cutout='yes no', belt='none tie buckle chain', waist='high natural low dropped elastic defined loose empire',
    pattern='solid floral striped polka_dot plaid animal geometric abstract printed',
    decoration='none ruffle bow embroidery sequin button lace fringe bead',
    style='romantic casual formal elegant boho vintage sporty sexy minimalist street preppy')
ALIASES = {
    'length':dict(maxi='long',ankle='long',floor='long',floor_length='long',ankle_length='long',
                  above_knee='mini',above_the_knee='mini',short='mini',knee_length='knee',at_knee='knee',
                  below_knee='midi',below_the_knee='midi',mid_calf='midi',calf_length='midi'),
    'sleeve_length':dict(no_sleeve='sleeveless',cap_sleeve='short',full_length='long',elbow='half',
                         three_quarters='three_quarter',**{'3_4':'three_quarter'})}


def normalize_features(raw, *, role):
    if role not in ('source','candidate') or not isinstance(raw,dict) or raw.keys()-OPTIONS.keys():
        raise ValueError('Invalid dress observations')
    result = {}
    for name, choices in OPTIONS.items():
        value = raw.get(name)
        if isinstance(value,dict):
            value = value.get('value') if value.get('status') == 'known' else None
        value = re.sub(r'[\s/-]+','_',value.strip().lower()) if isinstance(value,str) else ''
        value = ALIASES.get(name,{}).get(value,value)
        known = value in choices.split()
        result[name] = dict(status='known' if known else 'unknown', value=value if known else None)
    return result


def grade(matched, source):
    for threshold,label in [(95,'very_high'),(85,'high'),(75,'similar'),(65,'record')]:
        if source and matched*100 >= source*threshold:
            return label
    return 'exclude'


def metric_bounds(card):
    metrics = card.get('card_metrics') or card
    sold = display_number(card.get('sales_text',card.get('sold_display')))
    reviews = metrics.get('reviews_display')
    parsed = display_number(reviews) if isinstance(reviews,str) and re.fullmatch(r'\s*[\d,.]+\s*[kK]?\s*\+?\s*',reviews) else None
    rating = metrics.get('rating_display')
    stars = float(rating.replace(',','.')) if isinstance(rating,str) and re.fullmatch(r'[0-5](?:[.,]\d{1,2})?',rating) else None
    return dict(sold_lower_bound=sold[0] if sold else None,review_lower_bound=parsed[0] if parsed else None,
                review_count=parsed[0] if parsed and not parsed[1] else None,
                rating=stars if stars is not None and stars<=5 else None)


def market_score(metrics):
    def bound(key,cap):
        value = metrics.get(key)
        return Decimal(str(value)) if type(value) in (int,float) and 0<=value<=cap else Decimal(0)
    def contribution(key,cap):
        value = metrics.get(key)
        return (Decimal(min(value,cap))/cap).sqrt() if type(value) is int and value>0 else Decimal(0)
    return 10*contribution('sold_lower_bound',5000)+5*contribution('review_lower_bound',1000)+bound('rating',5)


def score_dress(source, candidate, metrics, hard_level, *, weights_version='legacy'):
    from .global_pool import STRUCTURE, WEIGHTS as version
    weights = {'legacy': WEIGHTS, version: STRUCTURE['dress.v1']}[weights_version]
    a,b = [normalize_features(obj,role=role) for obj,role in ((source,'source'),(candidate,'candidate'))]
    parts, conflicts, unknown = {}, [], []
    denominator = comparable = matched = 0
    for key in OPTIONS:
        x,y = a[key]['value'],b[key]['value']
        status = 'unknown' if not x or not y else 'match' if x==y else 'difference'
        parts[key] = dict(source=x,candidate=y,status=status)
        if key in ('category','garment_kind','length','sleeve_length','collar'):
            required = {'category':'dress','garment_kind':'single_dress'}.get(key)
            if key!='collar' and (status=='difference' or required and any(v and v!=required for v in (x,y))):
                conflicts.append(key)
            elif status=='unknown':
                unknown.append(key)
        if x and key in weights:
            denominator += weights[key]
            if y:
                comparable += weights[key]
                if x==y:
                    matched += weights[key]
    if denominator<70:
        unknown.append('source_coverage')
    if comparable*5<denominator*4:
        unknown.append('candidate_coverage')
    if hard_level=='reject':
        conflicts.append('hard_reject')
    elif hard_level not in ('competitor','highly_similar','broad_competitor'):
        unknown.append('hard_review')
    tier = grade(matched,denominator)
    eligibility = ('reject' if conflicts else 'review' if unknown else 'qualified'
                   if tier in ('very_high','high','similar') else tier)
    visual = Decimal(100*matched)/(denominator or 1)
    market = market_score(metrics)
    def fixed(value):
        return int((value*10000).to_integral_value(rounding=ROUND_HALF_UP))
    return dict(version=VERSION,eligibility=eligibility,grade=tier,matched_weight=matched,
                comparable_weight=comparable,source_weight=denominator,visual=fixed(visual),
                market=fixed(market),total=fixed(visual*Decimal('0.8')+market),parts=parts,reasons=conflicts+unknown)


def rank_key(row):
    return (-row['total'],-row['visual'],-row['comparable_weight'],-(row.get('sold_lower_bound') or 0),
            row['first_seen'],row['identity'])


def verify_score(score, metrics, level):
    if not isinstance(score,dict) or not isinstance(score.get('parts'),dict):
        return False
    parts = score['parts']
    if parts.keys()!=OPTIONS.keys() or not all(isinstance(v,dict) for v in parts.values()):
        return False
    features = [{k:v.get(role) for k,v in parts.items()} for role in ('source','candidate')]
    return score.get('eligibility')=='qualified' and score==score_dress(*features,metrics,level)


def display_number(value):
    if not isinstance(value,str): return None
    m=re.fullmatch(r'\s*(\+)?\s*((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*(k|mil)?\s*(\+)?\s*(?:sold|vendidos?)?\s*',value,re.I)
    if not m:return None
    if '.' in m.group(2) and not m.group(3): return None
    total=Decimal(m.group(2).replace(',','')) * (1000 if m.group(3) else 1)
    if total!=total.to_integral_value(): return None
    return int(total), bool(m.group(1) or m.group(3) or m.group(4))


def entry(item):
    from .contracts import canonical_hash
    key=rank_key(dict(item['ranking'],identity=item['item_id'],first_seen=item['first_seen'],
                      sold_lower_bound=item['sold_lower_bound']))
    proof={k:item[k] for k in ('ranking','sort_code','query_index','query','photo_sha256','screenshot_sha',
                               'sold_display','reviews_display','rating','selection_reason','original_rank')}
    return [*key,canonical_hash(proof)]


def valid_manifest(manifest,company,task,snapshot,k):
    from .contracts import canonical_hash
    if not isinstance(manifest,dict) or set(manifest)!={
            'version','company','task','snapshot','k','reason','source_sha','terms','order','digest'}:
        return False
    order=manifest['order']
    return (manifest['version']==VERSION and manifest['company']==company and manifest['task']==task
            and manifest['snapshot']==snapshot and manifest['k']==k
            and manifest['reason'] in ('terms_exhausted','ranked_high','ranked_stable','ranked_budget','visual_limit_reached')
            and all(re.fullmatch('[0-9a-f]{64}',str(manifest[field])) for field in ('terms','source_sha'))
            and isinstance(order,list) and len(order)<=100
            and all(isinstance(row,list) and len(row)==7 and all(type(n) is int for n in row[:5])
                    and isinstance(row[5],str) and row[5].isdigit() and re.fullmatch('[0-9a-f]{64}',str(row[6])) for row in order)
            and len({r[5] for r in order})==len(order) and order==sorted(order)
            and canonical_hash({key:value for key,value in manifest.items() if key!='digest'})==manifest['digest'])


def valid_ranked_item(item):
    expected=metric_bounds(dict(sold_display=item.get('sold_display'),reviews_display=item.get('reviews_display')))
    return (item.get('platform')=='shein-us' and item.get('selection_reason') in ('highly_similar','competitor','broad_competitor')
            and item.get('sort_code') in ('default','popular','rated','recommend')
            and type(item.get('query_index')) is int and 0<=item['query_index']<9
            and type(item.get('first_seen')) is int and item['first_seen']>0
            and type(item.get('original_rank')) is int and 1<=item['original_rank']<=100
            and all(re.fullmatch('[0-9a-f]{64}',str(item.get(k))) for k in ('photo_sha256','screenshot_sha'))
            and all(item.get(k)==expected[k] for k in ('sold_lower_bound','review_lower_bound','review_count'))
            and (item.get('rating') is None or type(item['rating']) in (int,float) and 0<=item['rating']<=5)
            and verify_score(item['ranking'],item,item.get('selection_reason')))


def valid_progress(data, k):
    numbers = {'term','unique_count','evaluated_count','qualified_count','unreviewed_count','k','budget_seconds_left'}
    scores = {'kth_visual','min_selected_visual'}
    if (not isinstance(data, dict) or set(data) != numbers | scores | {'sort','phase','stop_reason'}
            or any(type(data[key]) is not int or data[key] < 0 for key in numbers)
            or any(data[key] is not None and (type(data[key]) is not int or not 0 <= data[key] <= 1000000)
                   for key in scores)):
        return False
    return (data['k']==k and 1<=data['term']<=9 and data['budget_seconds_left']<=1800
            and data['qualified_count']<=data['evaluated_count']<=100
            and data['unique_count']==data['unreviewed_count']+data['evaluated_count']
            and (data['kth_visual'] is not None)==(data['qualified_count']>=k)
            and (data['min_selected_visual'] is not None)==(data['qualified_count']>0)
            and data['sort'] in ('default','rated','popular','recommend')
            and data['phase'] in ('search','visual','gallery')
            and data['stop_reason'] in (None,'ranked_high','ranked_stable','ranked_budget','terms_exhausted','visual_limit_reached'))


def valid_slot(manifest, confirmed, skips, identity, *, platform='shein-us'):
    """Caller has locked the task and checked any idempotent request receipt."""
    ordered = [platform+':'+entry[5] for entry in manifest['order']]
    if not isinstance(skips,list) or len(skips)>len(ordered) or len(confirmed)>=manifest['k']:
        return False
    excluded = set()
    for skip in skips:
        if (not isinstance(skip,dict) or set(skip)!={'identity','reason','attempts'}
                or skip['identity'] not in ordered or skip['identity'] in excluded
                or skip['identity'] in confirmed or skip['reason'] not in ('retry_exhausted','operator_requested')):
            return False
        attempts = skip['attempts']
        if (not isinstance(attempts,list) or len(attempts)>2
                or any(not isinstance(a,str) or not 1<=len(a)<=80 for a in attempts)
                or skip['reason']=='retry_exhausted' and len(set(attempts))!=2):
            return False
        excluded.add(skip['identity'])
    expected = [pid for pid in ordered if pid not in excluded]
    return expected[:len(confirmed)+1] == [*confirmed,identity] and all(
        ordered.index(pid)<ordered.index(identity) for pid in excluded)
