"""Fenced, per-candidate native-image upload with conservative lost-receipt recovery."""
import base64
import copy
import hashlib
import logging
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from PIL import Image
from .host_session import _raster
from .domain import canonical_hash
from .research_result_candidates import all_candidates, gallery_candidates, result_without_gallery_skips


def _active(record, claim, identity):
    binding = record.get('collector_plan') or {}
    if (record.get('retired') or record.get('state') != 'candidate_images_pending' or
        any(binding.get(k) != claim.get(k) for k in ('company_id', 'snapshot_id', 'input_hash'))):
        raise ValueError('Active original research request required')
    original=dict(binding); digest=original.pop('digest',None)
    if digest != canonical_hash(original) or binding.get('request_id') != record.get('request_id'):
        raise ValueError('Collector plan identity changed')
    result = record['collector_pending']['result']
    rows=all_candidates(result)
    if binding.get('ranked_policy'):
        from .domain import visual_ranking as vr
        policy=binding['ranked_policy']
        manifest=result.get('ranking_manifest')
        from .domain import homepage_selection as hp
        if hp.enabled(policy):
            vr = hp
        if hp.global_pool.active(policy) and (not manifest or any(manifest.get(k) != policy[k]
                for k in ('terms','term_count','shortlist','threshold','profile','source','sha','k','min_sold'))):
            raise ValueError('Global pool does not match original binding')
        if (not vr.valid_manifest(manifest,claim['company_id'],claim['id'],claim['snapshot_id'],policy['k'])
                or manifest['order']!=[vr.entry(i) for i in rows]):
            raise ValueError('Invalid ranked gallery manifest')
        rows=gallery_candidates(record['collector_pending'])
    matches = [c for c in rows if c['platform'] + ':' + c['item_id'] == identity]
    if len(matches) != 1: raise ValueError('Qualified candidate identity required')
    return binding, matches[0]


def prepare_candidate_import(store, request_id, claim, identity, fence_request):
    """Build an immutable, evidence-bound import payload for one complete gallery."""
    fence_request()
    with store._db() as db:
        record=store._get(db,request_id); binding,candidate=_active(record,claim,identity)
        pending=record['collector_pending'];manifest=pending.get('gallery_manifests',{}).get(identity) or {}
        images=candidate.get('images') or []; sources=manifest.get('images') or []
        if (pending.get('ledger_v1') is not True or not str(pending.get('artifact_id','')).isdigit()
                or manifest.get('detail_url')!=candidate.get('url') or not sources
                or candidate.get('gallery_image_urls')!=sources or len(images)!=len(sources)
                or [i.get('source') for i in images]!=sources or [i.get('order') for i in images]!=list(range(len(images)))):
            raise ValueError('Complete verified candidate gallery required')
        proof=manifest.get('gallery_evidence')
        if proof is not None:
            from .gallery_evidence_v2 import validate_gallery_evidence
            validate_gallery_evidence(proof,candidate['platform'],identity,sources)
            if canonical_hash(proof)!=manifest.get('evidence_sha256'):raise ValueError('Gallery evidence digest mismatch')
        else:
            screenshot=Path(manifest.get('screenshot_path',''))
            if not screenshot.is_file() or screenshot.parent!=store.files or hashlib.sha256(screenshot.read_bytes()).hexdigest()!=manifest.get('screenshot_sha256'):
                raise ValueError('Candidate screenshot proof invalid')
        uploads=pending.get('candidate_uploads',{});receipts=[]
        for order,image in enumerate(images):
            key=identity+':'+str(order);receipt=uploads.get(key) or {}
            if (receipt.get('state')!='confirmed' or receipt.get('ledger_v1') is not True
                    or receipt.get('artifact_id')!=str(image.get('artifact_id')) or receipt.get('digest')!=image.get('sha256')
                    or receipt.get('source')!=image.get('source') or receipt.get('order')!=order):
                raise ValueError('Candidate image receipt mismatch')
            receipts.append({'key':key,'artifact_id':receipt['artifact_id'],'digest':receipt['digest']})
        original=pending['result']; supplemental=candidate in original.get('supplemental_candidates',[])
        result={'schema_version':original['schema_version'],'evidence':copy.deepcopy(original['evidence']),
                'status':'empty' if supplemental else 'complete','candidates':[] if supplemental else [copy.deepcopy(candidate)],
                'supplemental_candidates':[copy.deepcopy(candidate)] if supplemental else []}
        if original.get('ranking_manifest'):
            result['ranked_skips'] = [
                dict(skip,attempts=[f['attempt_id'] for f in pending.get('gallery_failures',{}).get(skip['identity'],[])])
                for skip in pending.get('gallery_skips',[])]
        if supplemental:result['reason']='supplemental_candidate'
        payload={'identity':identity,'result':result,'evidence_artifact_id':str(pending['artifact_id']),
                 'evidence_digest':pending['digest'],'images':receipts}
        from .primary_candidate import enabled
        if enabled(claim,binding.get('plan',{})):
            from .domain import normalize_shein_variant
            primary=record['primary_imports'][identity]['evidence']
            if (not proof or normalize_shein_variant(proof['variant'],candidate['item_id'],archived_key=primary['variant_key'])!=(primary['variant_scope'],primary['variant_key'])
                    or images[0]['source']!=primary['source'] or images[0]['sha256']!=primary['sha256']):
                raise ValueError('Ordered gallery differs from the archived primary')
            payload['primary_evidence']=dict(primary,gallery_state='complete',observed_at=candidate['observed_at'])
        if proof is not None:payload['gallery_evidence']=copy.deepcopy(proof)
        else:payload.update(screenshot_sha256=manifest['screenshot_sha256'],screenshot=base64.b64encode(screenshot.read_bytes()).decode('ascii'))
        return payload


def _record_import_problem(store, request_id, claim, identity, digest, reason, previous_attempts, fence_request):
    """Leave the original intent intact for reconciliation after two failed attempts."""
    fence_request()
    with store._db() as db:
        record = store._get(db, request_id)
        if record.get('retired') or record.get('state') != 'candidate_images_pending':
            raise ValueError('Active original research request required')
        intent = record['collector_pending']['candidate_imports'][identity]
        if intent.get('digest') != digest:
            raise ValueError('Candidate import intent changed')
        if intent['state'] == 'confirmed':
            return copy.deepcopy(intent['receipt'])
        if intent['state'] == 'unknown' and intent.get('attempts', 0) == previous_attempts:
            intent['attempts'] = intent.get('attempts', 0) + 1
            intent['reason'] = reason
            if record['collector_pending']['result'].get('ranking_manifest'):
                from .ranked_import import park, UNKNOWN
                park(record,UNKNOWN,identity)
            elif intent['attempts'] >= 2:
                intent['state'] = 'deferred'
            store._put(db, record)
            logging.getLogger(__name__).warning(
                'Gallery import task=%s epoch=%s identity=%s operation=candidate-import '
                'reason=%s http_status=%s attempt=%s next=%s',
                claim.get('id'), claim.get('lease_epoch'),
                identity, reason, 409 if reason == 'gallery_conflict' else 'unknown',
                intent['attempts'], 'advance' if intent['state'] == 'deferred' else 'reconcile')
    return None


def import_candidate(store, request_id, claim, identity, client, fence_request, *, budget_ok=None):
    """Persist the import intent, reconcile uncertain outcomes, and confirm its receipt."""
    from .gallery_recovery import ARCHIVE_CONFLICT, defer_archive_conflict, recover_candidate
    current = store.inspect(request_id)
    if current.get('retired') or current['state'] != 'candidate_images_pending':
        return None
    pending = current['collector_pending']
    ranked = bool(pending.get('result',{}).get('ranking_manifest'))
    prior = pending.get('candidate_imports',{}).get(identity,{})
    if ranked and prior.get('state') == 'confirmed':
        return prior['receipt']
    recovered = recover_candidate(store, request_id, claim, identity, client, fence_request)
    if recovered == ARCHIVE_CONFLICT:
        return None
    if recovered is not None:
        return recovered
    if claim.get('shein_collection_policy')=='primary-v1':
        from .primary_candidate import repair_from_gallery
        if not repair_from_gallery(store,request_id,claim,identity,client,fence_request):
            return None
    payload=prepare_candidate_import(store,request_id,claim,identity,fence_request)
    digest=canonical_hash({k:v for k,v in payload.items() if k!='screenshot'})
    fence_request()
    with store._db() as db:
        record=store._get(db,request_id);imports=record['collector_pending'].setdefault('candidate_imports',{})
        prior=imports.get(identity)
        if prior and prior.get('digest')!=digest:raise ValueError('Candidate import intent changed')
        if prior and prior.get('state')=='confirmed':return copy.deepcopy(prior['receipt'])
        if prior and prior.get('state')=='deferred':return None
        if not prior:
            imports[identity]={'state':'unknown','digest':digest}
            if ranked and 'primary_evidence' not in payload:
                # Legacy unknown intents without a counter may already have been sent.
                imports[identity]['attempts'] = 0
            store._put(db,record)
    if ranked and 'primary_evidence' not in payload:
        from .ranked_import import deliver
        return deliver(store,request_id,claim,identity,client,fence_request,payload,digest,budget_ok)
    previous_attempts = (prior or {}).get('attempts', 0)
    if 'primary_evidence' in payload:
        result=client.research_candidate_import_status(claim,request_id,identity,payload['primary_evidence']['variant_key'])
    else:
        result=client.research_candidate_import_status(claim,request_id,identity) if prior else None
    if result is None or ('primary_evidence' in payload and isinstance(result,dict) and result.get('gallery_state')!='complete'):
        from .client import APIError
        fence_request()
        try:
            result = client.import_research_candidate(claim,request_id,payload)
        except (APIError, OSError) as exc:
            status = exc.status if isinstance(exc, APIError) else 0
            if status not in (0, 408, 409, 504):
                raise
            # Status also verifies this request registration. A stale lease or
            # unavailable registration must stop the run, after a conflict or lost POST response.
            args = [claim,request_id,identity]
            if 'primary_evidence' in payload:
                args.append(payload['primary_evidence']['variant_key'])
            result = client.research_candidate_import_status(*args)
            if result is None or ('primary_evidence' in payload and isinstance(result,dict) and result.get('gallery_state')!='complete'):
                reason = 'gallery_conflict' if status == 409 else 'receipt_unknown'
                return _record_import_problem(store,request_id,claim,identity,digest,reason,previous_attempts,fence_request)
    if 'primary_evidence' in payload:
        primary=record['primary_imports'][identity]
        if (not isinstance(result,dict) or result.get('library_id')!=primary['receipt']['library_id']
                or result.get('variant_key')!=primary['evidence']['variant_key'] or result.get('primary_sha256')!=primary['evidence']['sha256']
                or result.get('gallery_state')!='complete'):
            return _record_import_problem(store,request_id,claim,identity,digest,'receipt_unknown',previous_attempts,fence_request)
    proof_ok=(result.get('gallery_evidence_sha256')==canonical_hash(payload['gallery_evidence']) if isinstance(result,dict) and 'gallery_evidence' in payload
              else isinstance(result,dict) and type(result.get('screenshot_artifact_id')) is int and result['screenshot_artifact_id']>0)
    if (not isinstance(result,dict) or result.get('identity')!=identity or result.get('payload_hash')!=digest
            or type(result.get('library_id')) is not int or result['library_id']<1 or not proof_ok):
        return _record_import_problem(store,request_id,claim,identity,digest,'receipt_unknown',previous_attempts,fence_request)
    if 'primary_evidence' in payload:
        # A business-key status or POST can return an already complete library row.
        # Verify its archived artifacts even when its digest equals this request.
        fence_request()
        archived = client.recover_research_candidate(claim, request_id, identity, payload['primary_evidence']['variant_key'])
        if archived == ARCHIVE_CONFLICT:
            fence_request()
            with store._db() as db:
                record = store._get(db, request_id)
                _active(record, claim, identity)
                pending = record['collector_pending']
                intent = pending['candidate_imports'][identity]
                if intent.get('digest') != digest or intent.get('state') != 'unknown':
                    raise ValueError('Candidate import intent changed')
                defer_archive_conflict(pending, identity)
                store._put(db, record)
            return None
        if not archived or archived.get('receipt') != result:
            return _record_import_problem(store,request_id,claim,identity,digest,'receipt_unknown',previous_attempts,fence_request)
        from .gallery_recovery import validate_recovery
        validate_recovery(archived, identity, primary)
    fence_request()
    with store._db() as db:
        record=store._get(db,request_id);intent=record['collector_pending']['candidate_imports'].get(identity)
        if not intent or intent.get('digest')!=digest:raise ValueError('Candidate import intent changed')
        intent.update(state='confirmed',receipt=copy.deepcopy(result),library_id=result['library_id']);store._put(db,record)
    return result


def _native_manifest(candidate, platform, page_url, manifest):
    from .collector_import import _identity
    from .collector_progress import CollectorProgressError
    if (not isinstance(manifest, dict) or set(manifest) != {'detail_url', 'images'}
            or platform not in ('mercado-libre-mx', 'shein-us')):
        raise CollectorProgressError('gallery_capture_invalid', '需要当前商品详情网址和完整的有序图库')
    allowed_detail = {'us.shein.com'} if platform == 'shein-us' else {
        'www.mercadolibre.com.mx', 'articulo.mercadolibre.com.mx'}
    for actual in (page_url, manifest['detail_url'], candidate['url']):
        try:
            pid, _ = _identity(actual, platform)
            if pid != candidate['item_id'] or urlsplit(actual).hostname not in allowed_detail:
                raise ValueError()
        except (TypeError, ValueError):
            raise CollectorProgressError('gallery_candidate_invalid', '详情页与已核验的候选商品不一致') from None
    urls = manifest['images']
    if not isinstance(urls, list) or not 1 <= len(urls) <= 100:
        raise CollectorProgressError('gallery_image_invalid', '图库须包含 1 到 100 张有序图片')
    cdns = ('mlstatic.com',) if platform == 'mercado-libre-mx' else ('ltwebstatic.com', 'sheincdn.com')
    for url in urls:
        try:
            if not isinstance(url, str) or not url or len(url) > 2048 or re.search(r'[\x00-\x20\x7f\\]', url):
                raise ValueError()
            parsed = urlsplit(url)
            if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None
                    or parsed.password is not None or parsed.port not in (None, 443) or parsed.fragment
                    or not parsed.path.strip('/') or not any(parsed.hostname == host or parsed.hostname.endswith('.' + host) for host in cdns)):
                raise ValueError()
        except ValueError:
            raise CollectorProgressError('gallery_image_invalid', '图片网址不属于当前平台的图片服务') from None
    if len(set(urls)) != len(urls):
        raise CollectorProgressError('gallery_image_invalid', '图库含有重复的图片网址')
    return {'detail_url': candidate['url'], 'images': urls}


def capture_native_gallery(store, request_id, claim, event, ensure_current):
    from .collector_progress import CollectorProgressError
    if not isinstance(event.get('detail_url'), str) or not event['detail_url']:
        raise CollectorProgressError('gallery_candidate_invalid', '需提供已打开的商品详情网址')
    variant = event.get('variant')
    if 'variant' in event and (not isinstance(variant,str) or not 1 <= len(variant) <= 3500):
        raise CollectorProgressError('gallery_candidate_invalid','规格凭证无效')
    if 'gallery_evidence' in event:
        return bind_gallery_v2(store,request_id,claim,event,ensure_current)
    encoded = event.get('screenshot')
    try:
        if not isinstance(encoded, str) or not 0 < len(encoded) < 900000:
            raise ValueError()
        raw = base64.b64decode(encoded, validate=True)
        if not raw.startswith(b'\xff\xd8\xff'):
            raise ValueError()
    except ValueError:
        raise CollectorProgressError('gallery_screenshot_invalid', '需提供该详情页的 JPEG 截图') from None
    with tempfile.TemporaryDirectory(prefix='collector-gallery-') as directory:
        path = Path(directory) / 'page.jpg'
        path.write_bytes(raw)
        result = bind_gallery(store, request_id, claim, event['identity'], event['manifest'], path,
                              ensure_current, observed_detail_url=event['detail_url'], variant=variant)
    return {'ok': True, 'identity': event['identity'], **result}


def bind_gallery_v2(store,request_id,claim,event,fence_request):
    from .collector_progress import CollectorProgressError
    from .gallery_evidence_v2 import validate_gallery_evidence
    from .research_return_bridge import next_gallery_step
    fence_request()
    with store._db() as db:
        record=store._get(db,request_id)
        try:
            binding,candidate=_active(record,claim,event['identity'])
            platform=binding.get('plan',{}).get('platform')
            if (platform!=candidate['platform'] or not str(record.get('collector_artifact_id','')).isdigit()
                    or record['collector_pending'].get('artifact_id')!=str(record['collector_artifact_id'])
                    or not isinstance(record.get('collector_evidence'),dict)):
                raise ValueError('Original evidence required')
            manifest=_native_manifest(candidate,platform,event['detail_url'],event['manifest'])
            proof=validate_gallery_evidence(event['gallery_evidence'],platform,event['identity'],manifest['images'])
            if record.get('context', {}).get('snapshot', {}).get('payload', {}).get('collection_mode') == 'card-only-v1':
                from .direct_gallery import verify_reviewed_gallery
                verify_reviewed_gallery(record, event)
            from .primary_candidate import enabled
            if enabled(claim,binding.get('plan',{})) and record['primary_imports'][event['identity']]['state']=='confirmed':
                from .domain import normalize_shein_variant
                primary=record['primary_imports'][event['identity']]['evidence']
                if (normalize_shein_variant(proof['variant'],candidate['item_id'],archived_key=primary['variant_key'])!=(primary['variant_scope'],primary['variant_key'])
                        or manifest['images'][0]!=primary['source']):
                    raise ValueError('Ordered gallery differs from the archived primary')
            if event.get('variant') is not None and event['variant']!=proof['variant']:raise ValueError('Variant differs')
        except (ValueError,KeyError,TypeError) as exc:
            raise CollectorProgressError('gallery_evidence_invalid','图库身份、规格或图片顺序无法核验') from exc
        value={'detail_url':candidate['url'],'images':copy.deepcopy(manifest['images']),
               'variant':proof['variant'],'gallery_evidence':proof,'evidence_sha256':canonical_hash(proof)}
        manifests=record['collector_pending'].setdefault('gallery_manifests',{})
        prior=manifests.get(event['identity'])
        if prior is not None:
            if prior!=value:raise CollectorProgressError('gallery_manifest_conflict','已保存的图库证据不同')
        else:
            step=next_gallery_step(record)
            if not step or step.get('stage')!='manifest' or step.get('identity')!=event['identity']:
                raise CollectorProgressError('gallery_phase_invalid','当前步骤尚未要求采集该候选的图库')
            manifests[event['identity']]=value;store._put(db,record)
        return {'ok':True,'identity':event['identity'],'image_count':len(manifest['images']),
                'evidence_version':'gallery_evidence_v2','evidence_sha256':value['evidence_sha256']}


def bind_gallery(store, request_id, claim, identity, manifest, screenshot, fence_request, *, observed_detail_url=None, variant=None):
    from .collector_progress import CollectorProgressError
    from .research_return_bridge import next_gallery_step
    native = observed_detail_url is not None
    try:
        raw, mime, _, _ = _raster(screenshot)
        if native and mime != 'image/jpeg':
            raise ValueError()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        if native:
            raise CollectorProgressError('gallery_screenshot_invalid', '详情页截图不是可读取的 JPEG 图片') from exc
        raise
    fence_request()
    with store._db() as db:
        record = store._get(db, request_id)
        try:
            binding, candidate = _active(record, claim, identity)
        except ValueError as exc:
            if native:
                raise CollectorProgressError('gallery_candidate_invalid', '该候选或请求状态与当前任务不匹配') from exc
            raise
        if native:
            platform = binding.get('plan', {}).get('platform')
            evidence_id = record.get('collector_artifact_id')
            if (not str(evidence_id).isdigit() or record['collector_pending'].get('artifact_id') != str(evidence_id)
                    or not isinstance(record.get('collector_evidence'), dict) or platform != candidate['platform']):
                raise CollectorProgressError('gallery_phase_invalid', '须先确认本次候选证据的入库回执')
            manifest = _native_manifest(candidate, platform, observed_detail_url, manifest)
            existing = record['collector_pending'].get('gallery_manifests', {}).get(identity)
            if existing:
                if existing.get('detail_url') != manifest['detail_url'] or existing.get('images') != manifest['images']:
                    raise CollectorProgressError('gallery_manifest_conflict', '已保存的图库顺序或图片网址不同')
                if existing.get('gallery_evidence'):
                    raise CollectorProgressError('gallery_manifest_conflict', '该图库已使用无截图证据确认')
                saved = Path(existing['screenshot_path'])
                digest = existing['screenshot_sha256']
                if (not saved.is_file() or saved.parent != store.files or saved.stem != digest
                        or hashlib.sha256(saved.read_bytes()).hexdigest() != digest):
                    raise CollectorProgressError('gallery_screenshot_invalid', '已保存的原截图与回执不一致')
                return {'image_count': len(manifest['images']), 'screenshot_sha256': digest}
            step = next_gallery_step(record)
            if not step or step.get('stage') != 'manifest' or step.get('identity') != identity:
                raise CollectorProgressError('gallery_phase_invalid', '当前步骤尚未要求采集该候选的图库')

        if not isinstance(manifest,dict) or set(manifest)!={'detail_url','images'} or manifest['detail_url'] != candidate['url']:
            raise ValueError('Manifest must identify the verified candidate detail')
        urls=manifest['images']
        if not isinstance(urls,list) or not urls or len(set(urls)) != len(urls):
            raise ValueError('Ordered unique gallery image URLs required')
        for url in urls:
            if not isinstance(url,str) or len(url)>2048: raise ValueError('Invalid gallery image URL')
            parsed=urlsplit(url)
            if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError('HTTPS gallery image URLs required')
        manifests=record['collector_pending'].setdefault('gallery_manifests',{})
        value={'detail_url':candidate['url'],'images':copy.deepcopy(urls),'screenshot_path':store._file(raw),'screenshot_sha256':hashlib.sha256(raw).hexdigest()}
        existing = manifests.get(identity)
        if variant is not None and (existing is None or 'variant' in existing):
            value['variant'] = variant
        if existing is not None and existing != value:
            raise ValueError('Gallery manifest is immutable')
        if identity in record['collector_pending'].get('candidate_uploads',{}): raise ValueError('Legacy upload already started')
        manifests[identity]=value; store._put(db,record)
    if native:
        return {'image_count': len(urls), 'screenshot_sha256': value['screenshot_sha256']}
    return len(urls)


def send(store, request_id, claim, identity, path, screenshot, client, fence_request, *, source=None, order=None):
    fence_request()
    raw, mime, dimensions, _ = _raster(path)
    digest = hashlib.sha256(raw).hexdigest()
    with store._db() as db:
        r = store._get(db, request_id); binding, candidate = _active(r, claim, identity)
        manifest=r['collector_pending'].get('gallery_manifests',{}).get(identity)
        screenshot_free=bool(manifest and manifest.get('gallery_evidence'))
        if screenshot_free:
            from .gallery_evidence_v2 import validate_gallery_evidence
            proof=manifest['gallery_evidence'];validate_gallery_evidence(proof,candidate['platform'],identity,manifest['images'])
            if canonical_hash(proof)!=manifest.get('evidence_sha256'):raise ValueError('Gallery evidence digest mismatch')
        else:screen_raw, _, _, _ = _raster(screenshot)
        if manifest:
            if type(order) is not int or not 0 <= order < len(manifest['images']) or source != manifest['images'][order]: raise ValueError('Image must match ordered gallery manifest')
            key=identity+':'+str(order)
        else:
            if order not in (None,0): raise ValueError('Legacy image order must be zero')
            key=identity
        parsed = urlsplit(source or '')
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or (not manifest and source != candidate.get('image_url')):
            raise ValueError('Candidate observed thumbnail URL required')
        uploads = r['collector_pending'].setdefault('candidate_uploads', {})
        if key in uploads: raise ValueError('Image upload already claimed; reconcile original')
        uploads[key] = {'order':order if manifest else 0, 'state':'unknown', 'digest':digest, 'mime_type':mime,
            'width':dimensions[0], 'height':dimensions[1], 'source':source,
            'image_path':store._file(raw), 'detail_url':candidate['url'], 'ledger_v1':getattr(client,'research_ledger_enabled',False) is True}
        if not screenshot_free:uploads[key].update(screenshot_path=store._file(screen_raw),screenshot_sha256=hashlib.sha256(screen_raw).hexdigest())
        store._put(db,r)
    from .research_upload import upload
    receipt = upload(client, claim, request_id, 'image', key, binding['case_id'], raw, mime)
    if receipt.get('digest') != digest or not str(receipt.get('artifact_id','')).isdigit():
        raise ValueError('Unverifiable image receipt; reconcile original')
    with store._db() as db:
        current = store._get(db, request_id)
        pending = current.get('collector_pending', {}).get('candidate_uploads', {}).get(key)
        if not pending or pending['state'] != 'unknown' or pending['digest'] != digest:
            raise ValueError('Image upload intent changed')
        pending['artifact_id'] = str(receipt['artifact_id'])
        store._put(db,current)
    return reconcile(store, request_id, claim, identity, str(receipt['artifact_id']), client, fence_request, order=order)


def reconcile(store, request_id, claim, identity, artifact_id, client, fence_request, *, order=None):
    fence_request()
    if not artifact_id:
        from .research_upload import lookup_receipt
        with store._db() as db:
            record=store._get(db,request_id); _active(record,claim,identity)
            manifest=record['collector_pending'].get('gallery_manifests',{}).get(identity)
            if manifest and (type(order) is not int or not 0 <= order < len(manifest['images'])): raise ValueError('Gallery order required')
            if not manifest and order not in (None,0): raise ValueError('Invalid legacy order')
            key=identity+':'+str(order) if manifest else identity
            pending=record['collector_pending'].get('candidate_uploads',{}).get(key) or {}
            if pending.get('ledger_v1') is not True: raise ValueError('Legacy upload outcome remains unknown')
            digest=pending.get('digest')
        artifact_id=lookup_receipt(client,claim,request_id,'image',key,digest)
    artifact = client.artifact(artifact_id)
    with store._db() as db:
        r = store._get(db,request_id); binding,candidate = _active(r,claim,identity)
        manifest=r['collector_pending'].get('gallery_manifests',{}).get(identity)
        if manifest and (type(order) is not int or not 0 <= order < len(manifest['images'])): raise ValueError('Gallery order required')
        if not manifest and order not in (None,0): raise ValueError('Invalid legacy order')
        key=identity+':'+str(order) if manifest else identity
        pending = r['collector_pending'].get('candidate_uploads',{}).get(key)
        if manifest and pending and pending['source'] != manifest['images'][order]: raise ValueError('Manifest source changed')
        if not pending or pending['state'] not in ('unknown','confirmed'): raise ValueError('No original upload intent')
        if pending.get('artifact_id') and pending['artifact_id'] != str(artifact_id): raise ValueError('Artifact receipt differs from original')
        raw = base64.b64decode(artifact.get('data',''),validate=True)
        if (artifact.get('case_id') != binding['case_id'] or artifact.get('company_id') != binding['company_id'] or
            artifact.get('digest') != pending['digest'] or artifact.get('mime_type') != pending['mime_type'] or
            hashlib.sha256(raw).hexdigest() != pending['digest']):
            raise ValueError('Image artifact does not match original intent')
        image = {'artifact_id':str(artifact_id),'sha256':pending['digest'],'mime_type':pending['mime_type'],
            'width':pending['width'],'height':pending['height'],'source':pending['source'],
            'image_id':f"{candidate['item_id']}:{order}" if manifest else candidate['item_id'],'order':order if manifest else 0,'role':'main' if not manifest or order==0 else 'gallery','evidence_ids':['collector']}
        if manifest:
            images=candidate.setdefault('images',[])
            if pending['state']=='confirmed' and not any(x==image for x in images): raise ValueError('Confirmed image is immutable')
            images[:]=sorted([x for x in images if x['order'] != order]+[copy.deepcopy(image)],key=lambda x:x['order'])
            candidate['gallery_image_urls']=copy.deepcopy(manifest['images'])
        else:
            if pending['state'] == 'confirmed' and candidate.get('image') != image: raise ValueError('Confirmed image is immutable')
            candidate['image']=copy.deepcopy(image)
        pending['state']='confirmed'; pending['artifact_id']=str(artifact_id)
        store._put(db,r)
    if r.get('primary_imports',{}).get(identity,{}).get('state')=='needs_detail':
        from .primary_candidate import repair_from_gallery,UncertainReceipt
        from .client import APIError
        try:
            repair_from_gallery(store,request_id,claim,identity,client,fence_request,partial=True)
        except (APIError,OSError,UncertainReceipt):
            pass
        r=store.inspect(request_id)
    if r['collector_pending'].get('candidate_import_v1') is True:
        from .research_return_bridge import next_gallery_step
        step=next_gallery_step(r)
        if step and step.get('identity')==identity and step.get('stage') in ('import','reconcile_import'):
            from .client import APIError
            try:import_candidate(store,request_id,claim,identity,client,fence_request)
            except (APIError,OSError,TimeoutError):pass  # Keep the image receipt; the worker retries the import intent.
    return image


def finish(store, request_id, claim, fence_request, *, require_manifest=False, client=None):
    fence_request()
    with store._db() as db:
        r=store._get(db,request_id)
        binding=r.get('collector_plan') or {}
        if r.get('retired') or r.get('state') != 'candidate_images_pending' or any(binding.get(k) != claim.get(k) for k in ('company_id','snapshot_id','input_hash')):
            raise ValueError('Active original research request required')
        original=dict(binding); digest=original.pop('digest',None)
        if digest != canonical_hash(original) or binding.get('request_id') != request_id:
            raise ValueError('Collector plan identity changed')
        result=r['collector_pending']['result']; uploads=r['collector_pending'].get('candidate_uploads',{})
        manifests=r['collector_pending'].get('gallery_manifests',{})
        for c in gallery_candidates(r['collector_pending']):
            identity=c['platform']+':'+c['item_id']; manifest=manifests.get(identity)
            if r['collector_pending'].get('candidate_import_v1') is True:
                imported=r['collector_pending'].get('candidate_imports',{}).get(identity) or {}
                if imported.get('state')!='confirmed' or type(imported.get('library_id')) is not int or imported['library_id']<1:
                    raise ValueError('Candidate library import requires a confirmed receipt')
            recovery = r['collector_pending'].get('gallery_recoveries', {}).get(identity)
            if recovery:
                from .gallery_recovery import validate_recovery
                validate_recovery(recovery['original'], identity, r.get('primary_imports', {}).get(identity))
                if r.get('context', {}).get('snapshot', {}).get('payload', {}).get('collection_mode') == 'card-only-v1':
                    proof = (manifest or {}).get('gallery_evidence')
                    if not proof or recovery['original']['receipt'].get('gallery_evidence_sha256') != canonical_hash(proof):
                        raise ValueError('Recovered gallery differs from the current variant')
                    recovery['keep_current_card'] = True
                if imported.get('receipt') != recovery['original']['receipt']:
                    raise ValueError('Recovered import receipt changed')
                continue
            if require_manifest:
                if not manifest or manifest.get('detail_url') != c.get('url') or not manifest.get('images'):
                    raise ValueError('Complete candidate gallery manifest required')
                if manifest.get('gallery_evidence'):
                    from .gallery_evidence_v2 import validate_gallery_evidence
                    proof=manifest['gallery_evidence'];validate_gallery_evidence(proof,c['platform'],identity,manifest['images'])
                    if canonical_hash(proof)!=manifest.get('evidence_sha256'):raise ValueError('Gallery evidence digest mismatch')
                else:
                    screenshot_raw, _, _, _ = _raster(manifest.get('screenshot_path'))
                    if hashlib.sha256(screenshot_raw).hexdigest() != manifest.get('screenshot_sha256'):
                        raise ValueError('Gallery screenshot digest mismatch')
                for i, image in enumerate(c.get('images', [])):
                    receipt = uploads.get(identity+':'+str(i), {})
                    if (receipt.get('state') != 'confirmed' or not receipt.get('artifact_id') or
                        str(image.get('artifact_id')) != str(receipt.get('artifact_id')) or
                        image.get('sha256') != receipt.get('digest') or image.get('source') != receipt.get('source') or
                        image.get('order') != receipt.get('order')):
                        raise ValueError('Gallery image receipt mismatch')
            if manifest:
                images=c.get('images',[])
                if len(images)!=len(manifest['images']) or [x.get('source') for x in images]!=manifest['images'] or [x.get('order') for x in images]!=list(range(len(images))) or any(uploads.get(identity+':'+str(i),{}).get('state')!='confirmed' for i in range(len(images))): raise ValueError('Every gallery image must be confirmed in order')
            elif uploads.get(identity,{}).get('state')!='confirmed' or not c.get('image'): raise ValueError('Every candidate image must be confirmed')
        if r['collector_pending'].get('ledger_v1') is True and (client is None or getattr(client,'research_ledger_enabled',False) is not True):
            raise ValueError('Scoped research client required to seal original intents')
        pending = r['collector_pending']
        from .domain import homepage_selection as hp
        if hp.enabled(binding.get('ranked_policy')):
            if not pending.get('candidate_import_v1'):
                raise ValueError('Scoped gallery receipts required')
            if len(gallery_candidates(pending)) == binding['ranked_policy']['k']:
                pending['homepage_round']['final'] = True
        if pending.get('homepage_round') and not pending['homepage_round']['final']:
            fence_request()
            r['completed_homepage_gallery'] = r.pop('collector_pending')
            r['state'] = 'prepared'
            r.pop('collector_artifact_id',None)
            r.pop('collector_evidence',None)
            store._put(db,r)
            return len(all_candidates(result))
        if hp.enabled(binding.get('ranked_policy')) and hp.shortlist.active(binding['ranked_policy']):
            imports = pending.get('candidate_imports', {})
            if any(i['state'] not in ('failed', 'confirmed') for i in imports.values()):
                raise ValueError('Unresolved homepage imports require reconciliation')
            if not gallery_candidates(pending):
                reason = 'homepage_gallery_failed' if pending.get('gallery_skips') else 'homepage_no_eligible'
                r.update(state='waiting', reason=reason, resume_state='candidate_images_pending')
                store._put(db,r)
                return 0
        if client is not None and getattr(client,'research_ledger_enabled',False) is True:
            from .research_upload import seal_manifest
            fence_request()
            seal_manifest(client,claim,request_id,r['collector_pending'],uploads)
        skips=copy.deepcopy(r['collector_pending'].get('gallery_skips',[]))
        for skip in skips:
            primary=r.get('primary_imports',{}).get(skip['identity'],{})
            if primary.get('state')=='needs_detail':
                r['primary_imports'][skip['identity']]=dict(state='skipped',reason='Variant recheck '+skip['reason'])
        resolved=result_without_gallery_skips(r['collector_pending'],r.get('primary_imports'))
        if r['collector_pending'].get('gallery_recoveries'):
            from .gallery_recovery import apply_recoveries
            apply_recoveries(resolved, r['collector_pending'])
            r['gallery_recoveries'] = copy.deepcopy(r['collector_pending']['gallery_recoveries'])
        if pending.get('homepage_round'):
            selected = len(skips)+len(gallery_candidates(pending)) if result.get('ranking_manifest') else len(all_candidates(result))
            saved = sum(v.get('state')=='confirmed' for v in pending.get('candidate_imports',{}).values())
            deferred = sum(v.get('state')=='deferred' for v in pending.get('candidate_imports',{}).values())
            r['homepage_gallery_counts'] = dict(selected=selected, imported=saved, failed=len(skips), pending=deferred)
            resolved['homepage_gallery_counts'] = dict(r['homepage_gallery_counts'])
        r.update(state='resolved',result=resolved,candidate_image_receipts=copy.deepcopy(uploads),gallery_skips=skips)
        if resolved.get('gallery_deferred'):
            r['deferred_gallery_evidence'] = r['collector_pending']
        del r['collector_pending']
        store._put(db,r)
        return len(all_candidates(resolved))
