"""Rebuild ranked v3 research results from durable observations and photo receipts."""
import hashlib
import json
import io
import re
from datetime import datetime
from PIL import Image
from .card_sales_v3_pipeline import selection
from .collector_import import _identity
from .domain import validate_result


def validate_shein_result_evidence(card,detail,observed,config):
    from .shein_home_sales import classify_candidate,parse_sales
    if (not all(isinstance(value,dict) for value in (card,detail,observed,config))
            or observed.get('identity')!='shein-us:'+str(card.get('product_id'))
            or detail.get('identity')!=card.get('product_id')
            or detail.get('sales_text')!=card.get('sales_text')
            or detail.get('sales_lower_bound')!=parse_sales(card.get('sales_text'))
            or detail.get('reviews_display')!=observed.get('reviews_display')
            or detail.get('min_reviews')!=config.get('min_reviews')):
        raise ValueError('SHEIN card or review evidence mismatch')
    if detail.get('metric_source')=='search_card':
        from .card_sales_v3_pipeline import shein_card_observation
        if observed != shein_card_observation(card,config['min_sold'],config['min_reviews'],config['min_rating']):
            raise ValueError('SHEIN card metric provenance mismatch')
    if isinstance(detail.get('metric_source'),dict):
        from .shein_home_sales import proven_card_fields
        fields=proven_card_fields(card,config['min_reviews'],config['min_rating'])
        if any(observed.get(k)!=v for k,v in fields.items()):
            raise ValueError('SHEIN card metric provenance mismatch')
    min_rating = detail.get('min_rating')
    if min_rating is not None and (min_rating!=config.get('min_rating') or detail.get('rating_display')!=observed.get('rating_display')):
        raise ValueError('SHEIN rating evidence mismatch')
    try:tier=classify_candidate(card,observed,min_sold=config['min_sold'],min_reviews=config['min_reviews'],min_rating=min_rating)
    except (KeyError,TypeError,ValueError) as exc:raise ValueError('Invalid SHEIN thresholds') from exc
    if tier not in ('threshold_met','supplemental') or detail.get('status')!=tier:
        raise ValueError('SHEIN card or review qualification mismatch')


def snapshot_evidence(db,key,photo_scope,plan,result,task_id,*,direct=False,homepage_rounds=False):
    where=' WHERE request_id=? AND plan_digest=? AND lease_epoch=?'
    queries=[dict(index=i,query=q) for i,q in db.execute('SELECT query_index,query FROM card_v3_queries'+where+' ORDER BY query_index',key)]
    pages=[dict(query_index=i,page=p,status=s) for i,p,s in db.execute('SELECT query_index,page,status FROM card_v3_pages'+where+' ORDER BY query_index,page',key)]
    batches=[dict(query_index=i,page=p,batch_index=b,cards=json.loads(body)) for i,p,b,body in db.execute('SELECT query_index,page,batch_index,body FROM card_v3_batches'+where+' ORDER BY rowid',key)]
    batch_evidence=[dict(query_index=i,page=p,batch_index=b,screenshot_sha=sha,width=w,height=h) for i,p,b,sha,w,h in db.execute('SELECT query_index,page,batch_index,screenshot_sha,width,height FROM card_v3_batch_evidence'+where+' ORDER BY rowid',key)]
    details=[json.loads(body) for body, in db.execute('SELECT body FROM card_v3_details'+where+' ORDER BY ordinal',key)]
    originals={i:json.loads(body) for i,body in db.execute('SELECT ordinal,body FROM card_v3_detail_observations'+where,key)}
    visual=[json.loads(body) for body, in db.execute('SELECT body FROM card_v3_visual_evidence'+where+' ORDER BY ordinal',key)]
    photos=[json.loads(body) for body, in db.execute('SELECT receipt FROM visual_verdicts WHERE scope=? ORDER BY ordinal',(photo_scope,))]
    if direct:
        for verdict in photos:
            first = verdict['images'][0]
            metadata = db.execute('SELECT metadata FROM visual_photos WHERE scope=? AND ordinal=? AND id=? AND sha=?',
                (photo_scope,verdict['ordinal'],first['receipt'],first['sha256'])).fetchone()
            if not metadata:
                raise ValueError('Missing reviewed primary image')
            meta = json.loads(metadata[0])
            verdict['selected_variant'] = meta['variant']
            if meta.get('image_kind'):
                verdict['primary_image_kind'] = meta['image_kind']
    by_identity={row['identity']:originals[i] for i,row in enumerate(details) if i in originals}
    selected=result['candidates']+result['supplemental_candidates']
    selected_details=[]
    for item in selected:
        detail=dict(by_identity[item['item_id']],status='qualified',reason=None)
        selected_details.append(detail)
    observations = dict(queries=queries,pages=pages,batches=batches,batch_evidence=batch_evidence,details=details,
                        originals={str(k):v for k,v in originals.items()},visual=visual,photos=photos)
    if homepage_rounds:
        observations['homepage_category'] = plan.get('category')
    if result.get('ranking_manifest'):
        from .ranked_rounds import export_evidence
        export_evidence(db,key,result,observations)
    if homepage_rounds:
        # All cards, decisions and viewport proofs remain in the local ledger. Bind
        # their digest and archive the exact batch supporting each selected product.
        from .domain import canonical_hash
        digest = canonical_hash(observations)
        selected_ids = {r['item_id'] for r in selected}
        queue = {pid:json.loads(raw) for pid,raw in db.execute('SELECT product_id,body FROM card_v3_queue'+where,key)
                 if pid in selected_ids}
        found = set()
        kept = []
        for batch in batches:
            matched = []
            for card in batch['cards']:
                pid = card['product_id']
                if pid not in found and card == queue.get(pid):
                    matched.append(card)
                    found.add(pid)
            if matched:
                kept.append(dict(batch,cards=matched))
        if found != selected_ids:
            raise ValueError('Selected product lacks its original search batch')
        batch_keys = {(r['query_index'],r['page'],r['batch_index']) for r in kept}
        observations.update(
            checkpoint_sha256=digest, batches=kept,
            batch_evidence=[r for r in batch_evidence if (r['query_index'],r['page'],r['batch_index']) in batch_keys],
            details=[r for r in details if r['identity'] in selected_ids],
            originals={str(k):r for k,r in originals.items() if r['product_id'] in selected_ids},
            visual=[r for r in visual if r['identity'] in selected_ids],
            photos=[r for r in photos if r['identity'] in {plan['platform']+':'+pid for pid in selected_ids}])
    return dict(task_record_id=task_id,platform=plan['platform'],details=selected_details,v3_observations=observations)


def prepare_stage(db,key,photo_scope,plan,config,task_id,observed_at,verify_photo,*,direct=False):
    result=build_result(db,key,photo_scope,plan,config,observed_at,verify_photo)
    evidence=snapshot_evidence(db,key,photo_scope,plan,result,task_id,direct=direct,homepage_rounds=config.get('homepage_rounds') is True)
    if len(json.dumps(evidence,ensure_ascii=False,allow_nan=False).encode())>5*1024*1024:raise ValueError('Evidence exceeds bound')
    return evidence


def build_result(db,key,photo_scope,plan,config,observed_at,verify_photo,*,primary_ordinal=None):
    stamp=datetime.fromisoformat(observed_at.replace('Z','+00:00'))
    if stamp.utcoffset() is None or not callable(verify_photo):raise ValueError('Verified observation time and photos required')
    batches=db.execute('''SELECT b.body,e.screenshot_sha,e.screenshot_file,e.width,e.height FROM card_v3_batches b
        LEFT JOIN card_v3_batch_evidence e USING (request_id,plan_digest,lease_epoch,query_index,page,batch_index)
        WHERE b.request_id=? AND b.plan_digest=? AND b.lease_epoch=? ORDER BY b.rowid''',key).fetchall()
    for body,sha,filename,width,height in batches:
        if not sha or not filename:raise ValueError('Search card screenshot missing')
        raw=verify_photo(filename,sha)
        try:
            with Image.open(io.BytesIO(raw)) as image:
                if image.format!='JPEG' or image.size!=(width,height):raise ValueError('Search screenshot mismatch')
                image.verify()
        except (OSError,TypeError) as exc:raise ValueError('Invalid search screenshot') from exc
        for card in json.loads(body):
            box=card.get('bbox')
            if (not isinstance(box,list) or len(box)!=4 or any(type(v) is not int for v in box) or box[0]<0 or box[1]<0
                    or box[2]<=0 or box[3]<=0 or box[0]+box[2]>width or box[1]+box[3]>height):raise ValueError('Search card screenshot bounds invalid')
    if config.get('ranked_policy',{}).get('sorts') not in (None,['default']):
        from .ranked_rounds import child
        from .card_sales_v3_recovery import validate_direct_reads
        from .domain import homepage_selection as hp
        from .ranked_pool import state
        first = state(db,key)['term'] if hp.enabled(config['ranked_policy']) and not hp.global_pool.active(config['ranked_policy']) else 0
        for sort in config['ranked_policy']['sorts']:
            validate_direct_reads(db,child(key,sort),verify_photo,fresh_from=first)
    from .card_sales_v3_pipeline import visual_budget
    limit = visual_budget(db, key, plan, config)
    details=[json.loads(row[0]) for row in db.execute('SELECT body FROM card_v3_details WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY ordinal',key)]
    save_all=plan.get('strategy')=='shein-home-v1' or any(row.get('card_only') for row in details)
    from .domain import global_pool
    quick = global_pool.text_sales(config.get('ranked_policy'))
    if quick:
        if primary_ordinal is not None or not config.get('homepage_rounds'):
            raise ValueError('Quick selection requires a complete homepage')
        selected = dict(threshold_met=[], supplemental=[], review=[])
    else:
        selected=selection(db,key,config['result_limit'],save_all=save_all,
                       primary_ordinal=primary_ordinal,visual_limit=limit,homepage_rounds=config.get('homepage_rounds',False),rules_version=plan.get('visual_rules_version'))
    eligible=[row for row in details if row['status']!='exclude']
    source=db.execute('SELECT body FROM card_v3_visual_source WHERE request_id=? AND plan_digest=? AND lease_epoch=?',key).fetchone()
    design=plan['design_profile']
    if config.get('ranked_policy') and not quick:
        from .visual_batch import design as ranked_design
        design=ranked_design(config['ranked_policy'])
    if eligible and not quick:
        expected={'source':design['primary'],'secondary':design['secondary'],
                  'style':list(dict.fromkeys((design['styles'] or [])+(design['occasions'] or [])))}
        if not source or json.loads(source[0])!=expected:raise ValueError('Source design evidence changed')
    queue={row[0]:json.loads(row[1]) for row in db.execute('SELECT product_id,body FROM card_v3_queue WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY ordinal',key)}
    observations={row[0]:json.loads(row[1]) for row in db.execute('SELECT ordinal,body FROM card_v3_detail_observations WHERE request_id=? AND plan_digest=? AND lease_epoch=?',key)}
    qualified={}
    for ordinal,detail in enumerate(eligible):
        if primary_ordinal is not None and ordinal!=primary_ordinal:continue
        pid=detail['identity'];identity=plan['platform']+':'+pid
        index=next(i for i,row in enumerate(details) if row['identity']==pid)
        observed=observations.get(index)
        if not observed or observed.get('identity')!=identity or observed.get('product_id')!=pid:
            raise ValueError('Detail evidence mismatch')
        if detail.get('final_sales_status')=='exclude':continue
        if detail.get('card_only'):
            from .card_only import evidence
            proof=evidence(queue[pid],config)
            if not proof or proof[0]!=observed or proof[1]!=detail:
                raise ValueError('Search card qualification changed')
        elif plan['platform']=='shein-us':validate_shein_result_evidence(queue[pid],detail,observed,config)
        elif observed.get('sold_display')!=detail['sales_text']:raise ValueError('Detail evidence mismatch')
        if _identity(observed['detail_url'],plan['platform'])[0]!=pid:raise ValueError('Detail identity mismatch')
        if quick:
            if not detail.get('card_only') or detail['status'] != 'threshold_met':
                raise ValueError('Invalid local selection')
            selected['threshold_met'].append(dict(identity=pid,level='text_sales'))
            qualified[pid]=(observed,queue[pid],detail)
            continue
        verdict=db.execute('SELECT receipt FROM visual_verdicts WHERE scope=? AND ordinal=?',(photo_scope,ordinal)).fetchone()
        visual=db.execute('SELECT body FROM card_v3_visual WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND ordinal=?',(*key,ordinal)).fetchone()
        if not verdict or not visual:raise ValueError('Visual photo receipt missing')
        receipt=json.loads(verdict[0]);decision=json.loads(visual[0])
        if receipt.get('identity')!=identity or receipt.get('classification')!=decision['level'] or not receipt.get('images'):
            raise ValueError('Visual photo receipt mismatch')
        for image in receipt['images']:
            row=db.execute('SELECT metadata,sha,file FROM visual_photos WHERE id=? AND scope=? AND ordinal=?',(image['receipt'],photo_scope,ordinal)).fetchone()
            if not row or row[1]!=image['sha256']:raise ValueError('Visual image evidence mismatch')
            metadata=json.loads(row[0])
            if metadata.get('detail')!=observed or metadata.get('source')!=image['source']:raise ValueError('Visual image evidence mismatch')
            if detail.get('card_only') and (metadata.get('image_kind')!='card_thumbnail' or metadata.get('source')!=queue[pid]['thumbnail_url']):
                raise ValueError('Search card photo changed')
            verify_photo(row[2],row[1])
        qualified[pid]=(observed,queue[pid],detail)
    def candidate(row):
        observed,card,detail=qualified[row['identity']];pid=row['identity'];sold=detail['sales_lower_bound']
        canonical=_identity(observed['detail_url'],plan['platform'])[1]
        rating_text = observed.get('rating_display')
        rating = float(rating_text.replace(',', '.')) if isinstance(rating_text, str) and re.fullmatch(r'[0-5](?:[.,]\d{1,2})?', rating_text.strip()) else None
        if rating is not None and rating > 5: rating = None
        if plan['platform']!='shein-us' and 'price_observation' not in observed: rating = None  # Preserve older checkpoints.
        price = observed.get('price_observation') or {}
        result = {'platform':plan['platform'],'item_id':pid,'title':observed['title'],'url':canonical,
          'raw_url':observed['detail_url'],'query':card['query'],'position':card['rank'],'is_ad':card.get('is_ad'),
          'sold_display':detail['sales_text'],'sold_lower_bound':sold,'sold_upper_bound':None,'review_count':None,
          'reviews_display':observed.get('reviews_display'),'rating':rating,'image_url':card.get('thumbnail_url'),
          'visual_category':plan['category'],'visual_features':None if quick else '；'.join(row['visual_comparison']['matches']),
          'observed_at':observed_at,'observation_time_scope':'batch','selection_reason':row['level'],
          'evidence_ids':['collector'],'search_sources':card.get('search_sources',[]),
          'sales_tier':detail['status']}
        if not quick:
            result['design_comparison']=row['visual_comparison']
        if plan['platform']=='shein-us' or detail.get('card_only'):
            from .collector_import import _number
            reviews=_number(observed.get('reviews_display'))
            result['review_count']=reviews[0] if reviews and not reviews[1] else None
        if 'price_observation' in observed:
            currency='USD' if plan['platform']=='shein-us' else 'MXN'
            if price and (price.get('currency')!=currency or price.get('source')!=('search_card' if detail.get('card_only') else 'product_detail')
                          or not isinstance(price.get('amount'),str) or not re.fullmatch(r'\d{1,10}(?:\.\d{1,2})?',price['amount'])):
                raise ValueError('Invalid price observation')
            result.update(price_display=currency+' ' + price['amount'] if price else None,
                price=price.get('amount'), currency=price.get('currency'), price_source=price.get('source'),
                price_observed_at=(observed.get('observed_at') or observed_at) if price else None,
                rating_source=(detail['metric_source'].get('rating_display') if isinstance(detail.get('metric_source'),dict) else detail.get('metric_source') or 'product_detail') if rating is not None else None, listed_at=None)
        return result
    candidates=[candidate(row) for row in selected['threshold_met']]
    supplemental=[candidate(row) for row in selected['supplemental']]
    digest=hashlib.sha256(json.dumps({'details':details,'selected':selected},sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    reached=len(candidates)>=config['result_limit']
    result={'schema_version':'1','status':'complete' if reached else 'partial' if candidates else 'empty',
            'candidates':candidates,'supplemental_candidates':supplemental,
            'visual_pending':[{'item_id':row['identity'],'comparison':row['visual_comparison']} for row in selected['review']],
            'evidence':[{'id':'collector','source':'collector:sha256:'+digest,'observed_at':observed_at}]}
    if not reached:result['reason']='visual_candidate_limit_reached' if len(eligible)>=limit and len(details)<len(queue) else 'search_plan_exhausted'
    if config.get('ranked_policy'):
        from .ranked_gallery import decorate
        decorate(db,key,config,result)
    validate_result('research.bestseller',result)
    return result
