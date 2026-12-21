"""Task-scoped identity for collecting suggestions before sealing a plan."""
import re

from .domain import canonical_hash
from .visual_profile import CATEGORY_CODES
from .home_suggestions import _normalized, constrained_suggestions


def make_bootstrap(claim,request_id,source_sha,category,anchor,*,platform='mercado-libre-mx'):
    if (not isinstance(claim,dict) or claim.get('task_type')!='research.bestseller'
            or any(type(claim.get(k)) is not int or claim[k]<1 for k in ('id','company_id','snapshot_id','lease_epoch'))
            or not isinstance(claim.get('input_hash'),str) or not claim['input_hash']
            or not isinstance(request_id,str) or not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}',request_id)
            or not isinstance(source_sha,str) or not re.fullmatch(r'[0-9a-f]{64}',source_sha)
            or not isinstance(category,str) or category not in CATEGORY_CODES or platform not in ('mercado-libre-mx','shein-us')):
        raise ValueError('Invalid task-scoped suggestion bootstrap')
    _normalized(anchor)
    if platform=='mercado-libre-mx' and category=='womens_skirt_set' and ' '.join(anchor.casefold().split())!='conjunto mujer falda':
        raise ValueError('Invalid skirt set category anchor')
    fields={k:claim[k] for k in ('id','company_id','snapshot_id','lease_epoch','input_hash','task_type')}
    fields.update(request_id=request_id,source_sha256=source_sha,category=category,anchor=anchor,version='shein-home-v1' if platform=='shein-us' else 'card-home-v4')
    fields['digest']=canonical_hash(fields)
    return fields


def validate_bootstrap(draft,claim,request_id):
    if not isinstance(draft,dict):return False
    try:
        platform='shein-us' if draft.get('version')=='shein-home-v1' else 'mercado-libre-mx'
        return draft==make_bootstrap(claim,request_id,draft['source_sha256'],draft['category'],draft['anchor'],platform=platform)
    except (KeyError,TypeError,ValueError):return False


def bind_bootstrap(store,request_id,claim,source_id,source_sha,category,anchor,*,fence):
    from .collector_cli import validate_source
    if not callable(fence) or fence() is not True:raise ValueError('Active lease required')
    with store._db() as db:
        record=store._get(db,request_id)
        snapshot=record.get('context',{}).get('snapshot',{})
        config=snapshot.get('payload',{}).get('collection_config',{})
        platform='shein-us' if isinstance(config,dict) and config.get('strategy')=='shein-home-v1' else 'mercado-libre-mx'
        draft=make_bootstrap(claim,request_id,source_sha,category,anchor,platform=platform)
        if (record.get('retired') or record.get('state')!='prepared' or record.get('task_type')!='research.bestseller'
                or record.get('payload')!=claim.get('payload') or snapshot.get('snapshot_id')!=claim.get('snapshot_id')
                or record.get('collector_plan')):raise ValueError('Active unplanned research request required')
        validate_source(record,claim,{'source_artifact_id':source_id,'viewed_source_sha256':source_sha})
        existing=record.get('suggestion_bootstrap')
        if existing is not None and existing!=draft:raise ValueError('Suggestion bootstrap is immutable')
        if existing is None:
            if fence() is not True:raise ValueError('Active lease required')
            record['suggestion_bootstrap']=draft;store._put(db,record)
    return draft


def mark_suggestions_unavailable(store,request_id,claim,reason,*,fence):
    from datetime import datetime,timezone
    if reason not in ('browser_unavailable','page_unavailable','suggestions_unavailable') or not callable(fence) or fence() is not True:
        raise ValueError('Invalid suggestion unavailability report')
    with store._db() as db:
        record=store._get(db,request_id)
        if (record.get('retired') or record.get('state')!='prepared' or record.get('collector_plan')
                or not validate_bootstrap(record.get('suggestion_bootstrap'),claim,request_id)):
            raise ValueError('Current suggestion bootstrap required')
        prior=record.get('suggestion_unavailable')
        if prior:
            if prior.get('reason')!=reason or prior.get('source')!='host_report':raise ValueError('Unavailability report changed')
            return
        report={'reason':reason,'source':'host_report','observed_at':datetime.now(timezone.utc).isoformat()}
        if fence() is not True:raise ValueError('Active lease required')
        record['suggestion_unavailable']=report;store._put(db,record)


def pilot_enabled(record: dict, claim: dict, profile: dict) -> bool:
    import os
    setting = os.environ.get('SHEIN_DRESS_V4_SNAPSHOTS', '')
    if setting != 'all' and (not re.fullmatch(r'[1-9][0-9]*(?:,[1-9][0-9]*)*', setting)
            or str(claim.get('snapshot_id')) not in setting.split(',')):
        return False
    payload = record['context']['snapshot']['payload']
    config = payload.get('collection_config') or {}
    return (payload.get('site_id') == 'SHEIN_US' and payload.get('collection_mode') == 'card-only-v1'
            and config.get('platform') == 'shein-us' and config.get('strategy') == 'shein-home-v1'
            and config.get('full_homepage') is True and config.get('homepage_rounds') is True
            and profile['category_code'] == 'dress')


def _research_meta(claim, inputs, tiers, profile, *, revision=3):
    from collections import Counter
    meta = dict(facts_artifact_id=claim['payload']['facts_artifact_id'],
                keywords_artifact_id=claim['payload']['keywords_artifact_id'],
                facts_digest=inputs['facts_digest'], keywords_digest=inputs['digest'],
                profile_digest=canonical_hash(profile), tiers_digest=canonical_hash(tiers),
                rejected=dict(Counter(r['reason'] for r in inputs['rejected'])))
    if revision != 1:
        meta['filter_revision'] = revision
    return meta


def validate_v4_selection(selection: dict, record: dict, claim: dict) -> None:
    """Validate the frozen order independently of today's pilot configuration."""
    from .shein_research_terms import research_inputs
    tiers = selection.get('search_tiers')
    profile = selection.get('profile')
    if (selection.get('search_term_version') != 4 or not isinstance(profile, dict)
            or not isinstance(tiers, list) or not 4 <= len(tiers) <= 9
            or tiers[:3] != selection.get('queries')
            or any(not isinstance(row, dict) or row.get('source') not in
                   ('image_fallback', 'platform_suggestion') for row in tiers)
            or len({_normalized(r.get('text')) for r in tiers}) != len(tiers)):
        raise ValueError('Invalid sealed SHEIN search order')
    meta = selection.get('research_meta')
    if not isinstance(meta, dict):
        raise ValueError('Missing SHEIN research metadata')
    # Previously sealed selections used the original rejection counts.
    revision = meta.get('filter_revision', 1)
    inputs = research_inputs(record, claim, profile, revision=revision)
    if meta != _research_meta(claim, inputs, tiers, profile, revision=revision):
        raise ValueError('Sealed SHEIN research changed')


def _verify_observed_terms(selection, observations):
    # Presence of a read alone does not prove a particular autocomplete phrase.
    proof = {(row['text'], row['position']) for row in observations}
    for row in selection['search_tiers']:
        if row['source'] == 'platform_suggestion' and (
                row.get('observed_text') != row['text'] or (row['text'], row.get('position')) not in proof):
            raise ValueError('Missing sealed suggestion observation')


def _v5_suggestions(profile, read_rows, rows):
    from .shein_four_groups import observed_texts
    if not any(r['state']=='observed' for r in read_rows):
        return None
    return observed_texts(profile,rows)


def seal_suggestion_plan(store,request_id,claim,db,profile,*,fence):
    from .home_suggestion_checkpoint import observations,reads
    from .home_suggestions import rank_suggestions,initial_queries
    from .visual_profile import validate_profile
    if not callable(fence) or fence() is not True:raise ValueError('Active lease required')
    with store._db() as host_db:
        record=store._get(host_db,request_id);draft=record.get('suggestion_bootstrap')
        platform='shein-us' if isinstance(draft,dict) and draft.get('version')=='shein-home-v1' else 'mercado-libre-mx'
        checked=validate_profile(profile,platform)
        if checked!=profile:raise ValueError('Invalid source visual profile')
        if (record.get('retired') or record.get('state')!='prepared' or record.get('collector_plan')
                or not validate_bootstrap(draft,claim,request_id)):
            raise ValueError('Current suggestion bootstrap required')
        if checked['category_code']!=draft['category'] or checked['query_seeds'][0]!=draft['anchor']:
            raise ValueError('Suggestion profile anchor mismatch')
        scope=(request_id,draft['digest'],claim['lease_epoch'])
        read_rows=reads(db,scope);observed=observations(db,scope)
        if not read_rows and not isinstance(record.get('suggestion_unavailable'),dict):
            raise ValueError('Suggestion read required before using fallback')
        verified={(r['prefix'],r['evidence_sha256']) for r in read_rows if r['state']=='observed'}
        if any((r['prefix'],r['evidence_sha256']) not in verified for r in observed):
            raise ValueError('Suggestion observation lacks matching read evidence')
        previous = record.get('suggestion_selection')
        from .shein_four_groups import enabled, seal, validate_v5_selection
        if previous and previous.get('search_term_version') == 5:
            validate_v5_selection(previous,record,claim)
            if (previous['profile'] != checked or previous['suggestions'] != _v5_suggestions(checked,read_rows,observed)
                    or fence() is not True):
                raise ValueError('V5 profile, suggestions or lease changed')
            return previous['queries']
        if previous is None and enabled(record):
            selection = seal(record,claim,checked,_v5_suggestions(checked,read_rows,observed))
            if fence() is not True:
                raise ValueError('Active lease required')
            record['suggestion_selection']=selection
            store._put(host_db,record)
            return selection['queries']
        if previous and previous.get('search_term_version') == 4:
            validate_v4_selection(previous, record, claim)
            _verify_observed_terms(previous, observed)
            if previous['profile'] != checked or fence() is not True:
                raise ValueError('Sealed search profile or lease changed')
            return previous['queries']
        features=checked['construction']+checked['selling_points']+checked['style']+checked['use_scene']
        if platform=='shein-us':
            from .home_suggestions import rank_shein_suggestions
            ranked=rank_shein_suggestions(draft['category'],observed,features)
        else:ranked=rank_suggestions(draft['category'],observed,features)
        if previous and previous.get('search_term_version') == 3:
            if previous.get('profile') != checked or not fence():
                raise ValueError('Sealed search profile or lease changed')
            return previous['queries']
        constrained = previous is None or previous.get('constraint_version') == 1
        if constrained:
            ranked = constrained_suggestions(ranked, checked)
        from .direct_collection_mode import is_direct_collection
        specific_first = (previous.get('specific_first', False) if previous else
                          platform == 'shein-us' and draft['category'] == 'womens_skirt_set'
                          and not (ranked and is_direct_collection(record)))
        progressive = (platform == 'shein-us' and is_direct_collection(record)
                       and (record.get('context', {}).get('snapshot', {}).get('payload', {})
                            .get('collection_mode') == 'card-only-v1')
                       and (previous is None or previous.get('search_term_version') == 2))
        tiers = None
        mercado_skirt = (platform == 'mercado-libre-mx' and draft['category'] == 'womens_skirt_set'
                         and is_direct_collection(record)
                         and record.get('context', {}).get('snapshot', {}).get('payload', {}).get('collection_mode') == 'card-only-v1'
                         and (previous is None or previous.get('search_term_version') == 3))
        inputs = None
        if progressive and previous is None and pilot_enabled(record, claim, checked):
            from .shein_research_terms import dress_queries, research_inputs
            inputs = research_inputs(record, claim, checked)
            if set(inputs['attributes']) & {'shirt', 'button'}:
                if ((record.get('suggestion_unavailable') or {}).get('reason') in
                        ('browser_unavailable', 'page_unavailable')
                        or any(row['state'] == 'blocked' for row in read_rows)):
                    raise ValueError('Search page unavailable')
                # The generic ranker treats "short" as shorts and drops plural dresses.
                # The pilot has a stricter complete-phrase vocabulary of its own.
                candidates = [dict(text=r['text'], position=r['position'], source='platform_suggestion')
                              for r in observed]
                tiers = dress_queries(inputs, candidates, checked)
            else:
                inputs = None
        use_research = bool(tiers)
        if use_research:
            selected = tiers[:3]
            specific_first = False
        elif mercado_skirt:
            from .home_suggestions import mercado_skirt_queries
            artifacts = record['context'].get('artifacts', {})
            artifact_id = str(claim.get('payload', {}).get('keywords_artifact_id', ''))
            payload = artifacts.get(artifact_id, {}).get('payload') or {}
            keywords = [k['text'] for k in payload.get('keywords', []) if isinstance(k, dict) and isinstance(k.get('text'), str)]
            tiers = mercado_skirt_queries(ranked, checked, keywords)
            selected = tiers[:3]
            specific_first = False
        elif progressive:
            from .home_suggestions import progressive_shein_queries
            tiers = progressive_shein_queries(ranked, checked)
            selected = tiers[:3]
            specific_first = False
        else:
            selected = initial_queries(draft['anchor'], [] if specific_first else ranked, checked['query_seeds'][1:])
            if specific_first:
                selected = selected[1:] + selected[:1]
            if is_direct_collection(record):
                from .home_suggestions import tiered_shein_queries
                tiers = tiered_shein_queries(ranked, checked)
                if len(tiers) >= 3:
                    selected = tiers[:3]
                    specific_first = False
                else:
                    tiers = selected
        sealed={'profile':checked,'queries':selected}
        if mercado_skirt:
            sealed['search_term_version'] = 3
        if progressive:
            sealed['search_term_version'] = 2
        if inputs is not None:
            if use_research:
                sealed.update(search_term_version=4, research_meta=_research_meta(claim, inputs, tiers, checked))
            else:
                sealed['research_fallback'] = 'insufficient_supported_terms'
        if previous and previous.get('research_fallback'):
            sealed['research_fallback'] = previous['research_fallback']
        if tiers:
            sealed['search_tiers'] = tiers
        if specific_first:
            sealed['specific_first']=True
        if constrained:
            sealed['constraint_version'] = 1
        if record.get('suggestion_selection') is not None and record['suggestion_selection']!=sealed:
            raise ValueError('Suggestion selection is immutable')
        if fence() is not True:raise ValueError('Active lease required')
        record['suggestion_selection']=sealed;store._put(host_db,record)
    return selected


def available_expansion(store,request_id,claim,db,used,*,fence):
    """Return only task-scoped, evidenced suggestions not already searched."""
    from .home_suggestion_checkpoint import observations,reads
    from .home_suggestions import rank_suggestions
    if not callable(fence) or fence() is not True:raise ValueError('Active lease required')
    if not isinstance(used,list) or any(not isinstance(q,str) for q in used):raise ValueError('Current search terms required')
    record=store.inspect(request_id);draft=record.get('suggestion_bootstrap');selection=record.get('suggestion_selection')
    if (record.get('retired') or not validate_bootstrap(draft,claim,request_id) or not isinstance(selection,dict)
            or not isinstance(selection.get('profile'),dict)):
        raise ValueError('Current suggestion selection required')
    from .shein_four_groups import SOURCE_ONLY
    if selection.get('generation_mode') != SOURCE_ONLY or selection.get('search_term_version') != 5:
        scope=(request_id,draft['digest'],claim['lease_epoch'])
        verified={(r['prefix'],r['evidence_sha256']) for r in reads(db,scope) if r['state']=='observed'}
        rows=observations(db,scope)
        if any((r['prefix'],r['evidence_sha256']) not in verified for r in rows):raise ValueError('Suggestion observation lacks matching read evidence')
    if selection.get('search_term_version') == 5:
        from .shein_four_groups import verified_queries
        if tuple(used)!=verified_queries(record,claim) or fence() is not True:
            raise ValueError('V5 expansion forbidden')
        return []
    seen = {_normalized(q) for q in used}
    if selection.get('search_term_version') == 4:
        validate_v4_selection(selection, record, claim)
        _verify_observed_terms(selection, rows)
        result = [r for r in selection['search_tiers'][3:] if _normalized(r['text']) not in seen]
        if fence() is not True:
            raise ValueError('Active lease required')
        return result
    profile=selection['profile']
    features=profile['construction']+profile['selling_points']+profile['style']+profile['use_scene']
    if draft.get('version')=='shein-home-v1':
        from .home_suggestions import rank_shein_suggestions
        ranked=rank_shein_suggestions(draft['category'],rows,features)
    else:ranked=rank_suggestions(draft['category'],rows,features)
    if selection.get('constraint_version') == 1:
        ranked = constrained_suggestions(ranked, profile)
    candidates = selection['search_tiers'][3:] if selection.get('search_term_version') == 3 else ranked
    result = [row for row in candidates if _normalized(row['text']) not in seen]
    if fence() is not True:raise ValueError('Active lease required')
    return result


def restore_home_suggestions(store,old_request,new_request,old_claim,new_claim,db,plan,*,authorize,fence):
    """Copy evidenced suggestion observations to an authorized new lease."""
    import hashlib
    from datetime import datetime,timezone
    from pathlib import Path
    from .home_suggestion_checkpoint import initialize,observations,reads,save_observation,save_read
    if (not callable(authorize) or authorize() is not True or not callable(fence) or fence() is not True
            or old_request==new_request or type(old_claim.get('lease_epoch')) is not int
            or type(new_claim.get('lease_epoch')) is not int or not 0<old_claim['lease_epoch']<new_claim['lease_epoch']
            or any(old_claim.get(k)!=new_claim.get(k) for k in ('id','company_id','snapshot_id','input_hash','task_type','payload'))):
        raise ValueError('Suggestion recovery authorization mismatch')
    original=store.inspect(old_request);draft=original.get('suggestion_bootstrap');selection=original.get('suggestion_selection')
    if plan is None:
        if (original.get('collector_plan') or not validate_bootstrap(draft,old_claim,old_request)
                or not isinstance(selection,dict) or selection.get('search_term_version')!=5):
            raise ValueError('Missing unbound V5 selection')
        image_id=original['context']['snapshot']['payload']['source_image_artifact_ids'][0]
        plan=dict(source_artifact_id=str(image_id),viewed_source_sha256=draft['source_sha256'])
    elif (not validate_bootstrap(draft,old_claim,old_request) or not isinstance(selection,dict)
            or selection.get('profile')!=plan.get('visual_profile')
            or [r.get('text') for r in selection.get('queries',[]) if isinstance(r,dict)]!=plan.get('queries')
            or (original.get('collector_plan') or {}).get('plan')!=plan):
        raise ValueError('Original suggestion selection mismatch')
    initialize(db);source=(old_request,draft['digest'],old_claim['lease_epoch'])
    read_rows=reads(db,source);rows=observations(db,source)
    unavailable=original.get('suggestion_unavailable')
    from .shein_four_groups import SOURCE_ONLY, validate_v5_selection, verify_binding
    if selection.get('generation_mode') == SOURCE_ONLY:
        from .collector_cli import validate_source
        profile = selection['profile']
        if (read_rows or rows or unavailable is not None
                or draft['source_sha256'] != plan['viewed_source_sha256']
                or draft['category'] != profile['category_code'] or draft['anchor'] != profile['query_seeds'][0]):
            raise ValueError('Inconsistent source-only preparation')
        validate_source(original, old_claim, plan)
        if original.get('collector_plan'):
            verify_binding(original, old_claim)
        else:
            validate_v5_selection(selection, original, old_claim)
        # Bind both records in one transaction even if the rollout has been rolled back.
        _bind_source_terms(store, new_request, new_claim, dict(plan, profile=profile),
                           fence=fence, expected=selection)
        return
    if not read_rows and (not isinstance(unavailable,dict) or unavailable.get('source')!='host_report'
                          or unavailable.get('reason') not in ('browser_unavailable','page_unavailable','suggestions_unavailable')):
        raise ValueError('Original suggestion evidence missing')
    verified={(r['prefix'],r['evidence_sha256']) for r in read_rows if r['state']=='observed'}
    if any((r['prefix'],r['evidence_sha256']) not in verified for r in rows):raise ValueError('Suggestion observation lacks matching evidence')
    def verify(sha):
        for suffix in ('.png','.jpg','.webp'):
            path=Path(store.files)/(sha+suffix)
            if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest()==sha:return True
        return False
    now=datetime.now(timezone.utc)
    for row in read_rows:
        stamp=datetime.fromisoformat(row['observed_at'].replace('Z','+00:00'))
        if stamp.utcoffset() is None or not 0<=(now-stamp).total_seconds()<86400 or not verify(row['evidence_sha256']):
            raise ValueError('Original suggestion evidence expired or missing')
    if not read_rows:
        try:stamp=datetime.fromisoformat(unavailable['observed_at'].replace('Z','+00:00'))
        except (KeyError,TypeError,ValueError) as exc:raise ValueError('Invalid unavailability report') from exc
        if stamp.utcoffset() is None or not 0<=(now-stamp).total_seconds()<86400:raise ValueError('Original suggestion report expired')
    target_record=store.inspect(new_request);target_draft=target_record.get('suggestion_bootstrap')
    if selection.get('search_term_version') == 4:
        _verify_observed_terms(selection, rows)
        validate_v4_selection(selection, original, old_claim)
        validate_v4_selection(selection, target_record, new_claim)
    if selection.get('search_term_version') == 5:
        if selection['suggestions'] != _v5_suggestions(selection['profile'],read_rows,rows):
            raise ValueError('Missing V5 suggestion evidence')
        validate_v5_selection(selection,original,old_claim)
        validate_v5_selection(selection,target_record,new_claim)
    if not validate_bootstrap(target_draft,new_claim,new_request):
        target_draft=bind_bootstrap(store,new_request,new_claim,plan['source_artifact_id'],plan['viewed_source_sha256'],draft['category'],draft['anchor'],fence=fence)
    target=(new_request,target_draft['digest'],new_claim['lease_epoch'])
    db.execute('SAVEPOINT home_suggestion_recovery')
    try:
        for row in read_rows:save_read(db,target,row,fence=fence,verify_evidence=verify)
        for row in rows:save_observation(db,target,row,fence=fence,verify_evidence=verify)
        with store._db() as host_db:
            record=store._get(host_db,new_request)
            if record.get('suggestion_selection') not in (None,selection) or fence() is not True:raise ValueError('Suggestion recovery conflict')
            if unavailable:
                if record.get('suggestion_unavailable') not in (None,unavailable):raise ValueError('Suggestion recovery conflict')
                record['suggestion_unavailable']=unavailable
            record['suggestion_selection']=selection;store._put(host_db,record)
        if fence() is not True:raise ValueError('Active lease required')
        db.execute('RELEASE home_suggestion_recovery')
    except Exception:
        db.execute('ROLLBACK TO home_suggestion_recovery');db.execute('RELEASE home_suggestion_recovery');raise


def generate_search_terms(store, request_id, claim, data, *, fence):
    """Atomically bind a verified source and its V5 terms without browser evidence."""
    return _bind_source_terms(store, request_id, claim, data, fence=fence, expected=None)


def _bind_source_terms(store, request_id, claim, data, *, fence, expected):
    from .collector_cli import validate_source
    from .shein_four_groups import SOURCE_ONLY, seal, source_only
    from .visual_profile import validate_profile

    if fence() is not True:
        raise ValueError('Active lease required')
    with store._db() as db:
        record = store._get(db, request_id)
        snapshot = record['context']['snapshot']
        if ((expected is None and not source_only(record)) or record.get('retired')
                or (record.get('collector_plan') and expected is None)
                or record.get('state') != 'prepared' or record.get('task_type') != 'research.bestseller'
                or record.get('payload') != claim.get('payload') or record.get('suggestion_unavailable')
                or snapshot.get('snapshot_id') != claim.get('snapshot_id')):
            raise ValueError('Active source-only request required')
        validate_source(record, claim, data)
        platform = snapshot['payload']['collection_config']['platform']
        profile = validate_profile(data['profile'], platform)
        if profile != data['profile']:
            raise ValueError('Invalid source visual profile')
        draft = make_bootstrap(claim, request_id, data['viewed_source_sha256'],
                               profile['category_code'], profile['query_seeds'][0], platform=platform)
        selection = seal(record, claim, profile, None, generation_mode=SOURCE_ONLY)
        if expected is not None and selection != expected:
            raise ValueError('Source-only recovery mismatch')
        if record.get('suggestion_selection') is not None:
            if record.get('suggestion_bootstrap') != draft or record['suggestion_selection'] != selection:
                raise ValueError('Source-only plan already sealed')
        else:
            if fence() is not True:
                raise ValueError('Active lease required')
            if record.get('suggestion_bootstrap') or record.get('collector_plan'):
                raise ValueError('Conflicting preparation already started')
            record.update(suggestion_bootstrap=draft, suggestion_selection=selection)
            store._put(db, record)
        return selection['queries']
