"""Carry verified per-product gallery receipts across homepage rounds."""
from copy import deepcopy

from .research_result_candidates import all_candidates

def checkpoint(db, key, terms, config, fence):
    from .card_only import advance_homepage_round, known_ids
    from .tiered_search import next_stage
    if config.get('ranked_policy'):
        from .ranked_pool import state,guard
        guard(fence)
        data=state(db,key)
        if not data.get('frozen') or data['policy']!=config['ranked_policy']:
            raise ValueError('Ranked selection not frozen')
        return dict(index=data['term'],final=True,reason=data['reason'],evidence_key='')
    known = len(known_ids(db,key,config))
    step = next_stage(db,key,terms,dict(config,card_only=True),known,fence,require_manifest=True)
    if step['stage'] != 'round_end':
        raise ValueError('Homepage screening is unfinished')
    index = step['query_index']
    final = step['end_reason'] == 'result_limit_reached' or index + 1 == len(terms)
    if final:
        advance_homepage_round(db,key,terms,config,index,known,fence)
    return dict(index=index,final=final,reason=step['end_reason'],
                evidence_key='' if final else 'homepage-round-'+str(index))

def carry_forward(pending, prior):
    if not prior:
        return
    if pending['homepage_round']['index'] != prior['homepage_round']['index'] + 1:
        raise ValueError('Unexpected homepage gallery sequence')
    current = { (r['platform'],r['item_id']):r for r in all_candidates(pending['result']) }
    for row in all_candidates(prior['result']):
        target = current.get((row['platform'],row['item_id']))
        if target is None or row['raw_url'] != target['raw_url']:
            raise ValueError('Previous gallery candidate changed')
        for name in ('images','image','gallery_image_urls'):
            if name in row:
                target[name] = deepcopy(row[name])
    for field in ('candidate_uploads','gallery_manifests','candidate_imports','gallery_recoveries',
                  'gallery_failures','gallery_skips','gallery_lookup_misses'):
        if field in prior:
            pending[field] = deepcopy(prior[field])
    receipts = dict(prior.get('previous_round_receipts',{}))
    receipts[prior['homepage_round']['evidence_key']] = dict(artifact_id=prior['artifact_id'],digest=prior['digest'])
    pending['previous_round_receipts'] = receipts
