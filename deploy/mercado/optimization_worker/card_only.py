"""Derive review candidates solely from the platform's saved search cards."""
import json
import re

from .collector_import import _number
from .gallery_download import supported_url

WHERE = ' WHERE request_id=? AND plan_digest=? AND lease_epoch=?'


def mercado_sales_label(text):
    # Mexican listings use both comma and period thousands grouping.
    if isinstance(text,str):
        return re.sub(r'(?<=\d),(?=\d{3}(?:,|\s))','.',text)
    return text


def sales_parser(platform):
    if platform == 'shein-us':
        from .shein_home_sales import parse_sales
    else:
        from .card_sales_v3 import parse_sales
        return lambda text: parse_sales(mercado_sales_label(text))
    return parse_sales


def card_price(text, platform):
    if not isinstance(text,str):
        return None
    currency, prefix = ('USD','US') if platform=='shein-us' else ('MXN','MX')
    pattern = rf'\s*(?:{currency}|{prefix})?\s*\$\s*(\d{{1,3}}(?:,\d{{3}})+|\d{{1,10}})(\.\d{{1,2}})?\s*'
    match = re.fullmatch(pattern,text,re.I)
    if not match or len(match[1].replace(',',''))>10:
        return None
    return dict(currency=currency,amount=match[1].replace(',','')+(match[2] or ''),source='search_card')


def qualifying_metrics(card, config):
    platform = config['platform']
    sold = sales_parser(platform)(card.get('sales_text'))
    metrics = card.get('card_metrics') or {}
    if not isinstance(metrics,dict):
        return None
    rating = metrics.get('rating_display')
    reviews = metrics.get('reviews_display')
    if not isinstance(rating, str) or not re.fullmatch(r'[0-5](?:[.,]\d{1,2})?', rating) or float(rating.replace(',', '.')) > 5:
        rating = None
    count = _number(reviews) if isinstance(reviews,str) and re.fullmatch(r'\s*[\d,.]+\s*[kK]?\s*\+?\s*', reviews) else None
    if not count:
        reviews = None
    if (sold is None or sold < config['min_sold']
            or (not config.get('homepage_rounds') and platform == 'shein-us' and (not count or count[0] < config['min_reviews']))
            or (not config.get('homepage_rounds') and platform == 'mercado-libre-mx' and (rating is None or float(rating.replace(',', '.')) < config['min_rating']))):
        return None
    return sold,reviews,rating


def evidence(card, config):
    platform = config['platform']
    metrics = qualifying_metrics(card,config)
    if not metrics or not supported_url(card.get('thumbnail_url'),platform):
        return None
    return _metric_evidence(card,config,metrics)


def _metric_evidence(card,config,metrics):
    platform = config['platform']
    sold,reviews,rating = metrics
    pid = card['product_id']
    price = card_price((card.get('card_metrics') or {}).get('price_display'),platform)
    observed = dict(identity=platform+':'+pid, detail_url=card['url'], product_id=pid, title=card['title'],
                    status='rejected', reason='metric_missing_or_ambiguous', category=None, visual_category_code=None,
                    sold_display=card['sales_text'], reviews_display=reviews, rating_display=rating, match_level=None,
                    visual_features=None, price_observation=price, listed_at=None)
    decision = dict(identity=pid, sales_text=card['sales_text'], sales_lower_bound=sold, status='threshold_met',
                    review_decision='threshold_met', metric_source='search_card', card_only=True,
                    reviews_display=reviews, rating_display=rating, min_reviews=config['min_reviews'])
    return observed, decision


def known_ids(db, scope, config, *, before=None, batch=0):
    if config.get('platform') != 'mercado-libre-mx':
        from .home_collection_policy import shein_known_ids
        return shein_known_ids(db,scope,before=before,batch=batch)
    from .card_sales_v3 import resolve_sales
    observed = {}
    for index,pos,raw in db.execute('SELECT query_index,batch_index,body FROM card_v3_batches'+WHERE,scope):
        if before is None or (index,pos)<(before,batch):
            for card in json.loads(raw):
                observed.setdefault(card['product_id'],[]).append(mercado_sales_label(card.get('sales_text')))
    return {pid for pid,labels in observed.items() if resolve_sales(labels)['status']=='known'}


def selected_count(db, scope):
    return db.execute("SELECT count(DISTINCT product_id) FROM card_v3_visual" + WHERE +
                      " AND json_extract(body,'$.level') IN ('highly_similar','competitor','broad_competitor')", scope).fetchone()[0]


def advance_homepage_round(db, scope, terms, config, index, known, fence):
    from .home_collection_policy import record_end_reason
    full = selected_count(db, scope) >= config['result_limit']
    if full or index+1 == len(terms):
        reason = 'result_limit_reached' if full else 'terms_exhausted'
        record_end_reason(db, scope, reason, fence=fence)
        return dict(stage='finished', known_products=known, end_reason=reason)
    db.execute('INSERT OR IGNORE INTO shein_search_rounds VALUES (?,?,?,?,?)', (*scope,index+1,known))
    return dict(stage='search', query_index=index+1)


def next_round(db, scope, terms, config, index, known, fence, *, page=False, pending=None):
    from .home_collection_policy import record_end_reason
    rounds = config.get("homepage_rounds")
    db.execute('INSERT OR IGNORE INTO card_v3_meta VALUES (?,?,?,?)', (*scope,config['min_sold']))
    if config.get('ranked_policy'):
        from .ranked_pool import next_ranked
        return next_ranked(db,scope,terms,config,index,known,fence,page=page,pending=pending)
    queued = {pid for pid, in db.execute('SELECT product_id FROM card_v3_queue'+WHERE,scope)}
    done, = db.execute('SELECT count(*) FROM card_v3_visual_evidence'+WHERE,scope).fetchone()
    eligible = [pid for pid, in db.execute("SELECT product_id FROM card_v3_details"+WHERE+
                " AND json_extract(body,'$.status')!='exclude' ORDER BY ordinal",scope)]
    if config.get("full_homepage") and not page:
        if pending:
            return dict(stage="awaiting_term", term_id=pending[0], confirmed=pending[1])
        return dict(stage="search", query_index=index)
    if rounds:
        if selected_count(db,scope) >= config['result_limit']:
            return dict(stage='round_end',query_index=index,known_products=known,end_reason='result_limit_reached')
        if done < len(eligible):
            return dict(stage='visual',product_id=eligible[done],known_products=known)
    proven_ids = known_ids(db,scope,config)
    cards = []
    missing_photos = {}
    for raw, in db.execute('SELECT body FROM card_v3_batches'+WHERE+' AND query_index=? ORDER BY batch_index',(*scope,index)):
        for card in json.loads(raw):
            proof = evidence(card,config)
            if proof and card['product_id'] in proven_ids:
                cards.append((card,*proof))
            elif rounds and card['product_id'] in proven_ids and qualifying_metrics(card,config):
                missing_photos.setdefault(card['product_id'],card)
    # Use any usable observation in this round before recording a missing thumbnail.
    for pid in sorted(missing_photos.keys() - queued - {row[0]['product_id'] for row in cards}):
        card = missing_photos[pid]
        ordinal = len(queued)
        queued.add(pid)
        observed,decision = _metric_evidence(card,config,qualifying_metrics(card,config))
        decision.update(status='exclude',review_decision='card_thumbnail_unavailable')
        db.execute('INSERT INTO card_v3_detail_observations VALUES (?,?,?,?,?)',(*scope,ordinal,json.dumps(observed)))
        for table,body in (('card_v3_queue',card),('card_v3_details',decision)):
            db.execute('INSERT INTO '+table+' VALUES (?,?,?,?,?,?)',(*scope,ordinal,pid,json.dumps(body)))
    for card,observed,decision in sorted(cards,key=lambda row:(-row[2]['sales_lower_bound'],row[0]['rank'])):
        pid = card['product_id']
        if pid in queued or not rounds and len(eligible) >= config['visual_limit']:
            continue
        ordinal = len(queued)
        queued.add(pid)
        eligible.append(pid)
        for table,body in (('card_v3_queue',card),('card_v3_details',decision)):
            db.execute('INSERT INTO '+table+' VALUES (?,?,?,?,?,?)',(*scope,ordinal,pid,json.dumps(body)))
        db.execute('INSERT INTO card_v3_detail_observations VALUES (?,?,?,?,?)',(*scope,ordinal,json.dumps(observed)))
        if rounds:
            break
    if done < len(eligible):
        pid = eligible[done]
        return dict(stage='visual',product_id=pid,known_products=known)
    if rounds:
        if page:
            return dict(stage='round_end',query_index=index,known_products=known,end_reason='homepage_partial' if page == 'mercado_partial' else 'homepage_exhausted')
        if pending:
            return dict(stage='awaiting_term',term_id=pending[0],confirmed=pending[1])
        return dict(stage='search',query_index=index)
    if done >= config['visual_limit'] or index+1 == len(terms):
        reason = 'visual_limit_reached' if done >= config['visual_limit'] else 'terms_exhausted'
        record_end_reason(db,scope,reason,fence=fence)
        return dict(stage='finished',known_products=known,end_reason=reason)
    db.execute('INSERT INTO shein_search_rounds VALUES (?,?,?,?,?)',(*scope,index+1,known))
    return dict(stage='search',query_index=index+1)

def progress(db, scope, config):
    """Count products at each filter, including numeric passes outside the review budget."""
    seen, passed = set(), set()
    for raw, in db.execute('SELECT body FROM card_v3_batches'+WHERE,scope):
        for card in json.loads(raw):
            pid = card['product_id']
            seen.add(pid)
            if qualifying_metrics(card,config):
                passed.add(pid)
    reviewed = [json.loads(raw)['level'] for raw, in db.execute('SELECT body FROM card_v3_visual'+WHERE,scope)]
    return dict(seen=len(seen),numeric_passed=len(passed),visual_reviewed=len(reviewed),
                visual_passed=sum(level in ('highly_similar','competitor','broad_competitor') for level in reviewed))
