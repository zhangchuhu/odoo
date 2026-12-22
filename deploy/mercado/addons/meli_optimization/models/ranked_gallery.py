"""Task-scoped final ranking and constrained transfer of original receipts."""
import base64
import hashlib
import re
from datetime import timedelta

from odoo import fields, models
from odoo.exceptions import AccessError, ValidationError
from .optimization import PREFIX
from ..domain import canonical_hash, homepage_selection as hp, ranked_history


class RankedGallery(models.Model):
    _inherit = PREFIX+'task'

    def _ranked_events(self, kinds):
        return self.env[PREFIX+'event'].sudo().search([
            ('task_id','=',self.id),('company_id','=',self.company_id.id),('kind','in',kinds)],order='id')

    def _ranked_scope(self, token, epoch, request_id):
        self.ensure_one()
        self.case_id._lock()
        self._lock()
        self._fence(token,epoch)
        case = self.case_id.sudo()
        if (self.env.su or self.env.user.has_group('base.group_system')
                or not self.env.user.has_group('meli_optimization.group_research_worker')
                or self.task_type!='research.bestseller' or not self.scoped_research
                or self.shein_collection_policy=='primary-v1' or not case.collection or case.collection_archived
                or case._wb_snapshot(case)!=self.snapshot_id or self.research_archived
                or self.snapshot_id.payload.get('collection_mode')!='card-only-v1'):
            raise AccessError('Active scoped gallery required')
        registrations = self._ranked_events(['scoped_request_registration'])
        if (not any(e.payload==dict(request_id=request_id,initial_epoch=epoch)
                    and e.worker_uid==self.env.user for e in registrations)
                or not self.request_ids.filtered(lambda r:r.request_id==request_id and not r.retry_superseded
                                                  and r.state in ('unknown','dispatched'))):
            raise AccessError('Current registration required')

    def _ranked_checkpoint(self, request_id=None, proposal=None):
        policy = self.snapshot_id.payload.get('homepage_selection') or {}
        if not hp.enabled(policy) or policy.get('proof_version')!=2:
            return {'state':'absent'}
        seals = self._ranked_events(['ranked_gallery_seal'])
        effects = self._ranked_events(['candidate_import','homepage_failure'])
        if not seals and not effects and not proposal:
            return {'state':'absent'}
        final_key = 'evidence:'+hashlib.sha256(b'').hexdigest()
        artifacts = self._ranked_events(['research_artifact'])
        sources = {}
        for event in artifacts:
            if event.payload.get('intent_id')==final_key:
                sources.setdefault('odoo-artifact:%s:sha256:%s' % (
                    event.receipt['artifact_id'],event.receipt['digest']),event)
        observed, history = [], []
        for event in effects:
            data = event.payload
            ref = data['source'] if event.kind=='homepage_failure' else data['result']['evidence'][0]['source']
            if ref in sources:
                observed.append(ref)
            elif hp.global_pool.active(policy):
                raise ValidationError('rank_order_conflict')
            history.append((event.kind,data))
        try:
            source = ranked_history.history_source(seals.payload['source'] if seals else None,observed,
                                                   (proposal or {}).get('source'))
        except ValueError as exc:
            raise ValidationError('rank_order_conflict') from exc
        if not source:
            return {'state':'absent'}
        event = sources.get(source)
        if not event or event.create_date < fields.Datetime.now()-timedelta(hours=24):
            raise ValidationError('首页证据缺失或已过期')
        original = self._homepage_observations(source)
        m = original['ranking_manifest']
        self._check_ranked_manifest(m,[])
        if (not m.get('order') or m.get('proof_version')!=2 or not self._verified_homepage_proof(m,original)
                or (not hp.global_pool.active(m) and m.get('shortlist') and len(m['rounds'])!=m['term_count'])):
            raise ValidationError('未确认最终评分')
        try:
            status = ranked_history.replay(m,history)
        except ValueError as exc:
            raise ValidationError('rank_order_conflict') from exc
        rid = event.payload['request_id']
        reg = self._ranked_events(['scoped_request_registration']).filtered(lambda r:r.payload['request_id']==rid)
        if (len(reg)!=1 or reg.worker_uid!=event.worker_uid or any(e.worker_uid!=reg.worker_uid for e in effects)
                or request_id and reg.worker_uid!=self.env.user):
            raise AccessError('Original ranking owner required')
        receipt = dict(state='frozen',source=source,source_request=rid,source_epoch=reg.payload['initial_epoch'],
                       snapshot=self.snapshot_id.id,task=self.id,company=self.company_id.id,
                       input_hash=canonical_hash(self.payload),ranking=canonical_hash(m),k=m['k'],
                       plan=seals.payload['plan'] if seals else (proposal or {}).get('plan'))
        if seals and (seals.payload!=receipt or seals.digest!=canonical_hash(receipt)):
            raise ValidationError('rank_order_conflict')
        if proposal:
            if (not re.fullmatch('[0-9a-f]{64}',receipt['plan'] or '')
                    or proposal!={key:receipt[key] for key in ('source','ranking','plan')}
                    or not seals and not observed and request_id!=rid):
                raise ValidationError('rank_order_conflict')
            if not seals:
                self.env[PREFIX+'event'].sudo()._append(dict(task_id=self.id,company_id=self.company_id.id,
                    kind='ranked_gallery_seal',submission_key=f'ranked-gallery:{self.company_id.id}:{self.id}:{self.snapshot_id.id}',
                    worker_uid=reg.worker_uid.id,payload=receipt,digest=canonical_hash(receipt),receipt=receipt))
                self._set({'research_heartbeat_at':fields.Datetime.now()})
        grants = self._ranked_events(['ranked_reconciliation'])
        if grants:
            last = grants[-1].payload
            status.update(reconciled_request=last['request'],reconciled_digest=last['intent']['digest'])
            if self.lease_epoch==last['epoch']+1:
                status['grant']=last['grant']
        return dict(receipt,**status)

    def _require_ranked_source(self, source):
        cp = self._ranked_checkpoint()
        if cp['state']=='frozen' and cp['source']!=source:
            raise ValidationError('rank_order_conflict')

    def ranked_gallery_checkpoint(self, token, epoch, request_id, proposal=None):
        self._ranked_scope(token,epoch,request_id)
        try:
            return self._ranked_checkpoint(request_id,proposal)
        except ValidationError:
            return {'state':'conflict'}

    def ranked_gallery_handoff(self,token,epoch,request_id,data):
        from ..domain import validate_gallery_evidence, gallery_image_identity
        self._ranked_scope(token,epoch,request_id)
        key = canonical_hash([request_id,epoch,data])
        past = self._ranked_events(['ranked_gallery_handoff']).filtered(lambda e:e.receipt['request_id']==request_id)
        if past:
            if len(past)!=1 or past.digest!=key or past.worker_uid!=self.env.user:
                raise ValidationError('Conflicting gallery handoff')
            return past.receipt
        cp = self._ranked_checkpoint(request_id,data['proposal'])
        if (cp['state']!='frozen' or any(data[k]!=cp[k] for k in ('input_hash','next','confirmed','failures'))
                or data['sources'].get(cp['source_request'])!=cp['source_epoch']):
            raise ValidationError('rank_order_conflict')
        for rid, old_epoch in data['sources'].items():
            if not self.authorize_search_checkpoint(token,epoch,request_id,rid,old_epoch).get('allowed'):
                raise AccessError('Unverified source request')
        approvals = self._ranked_events(['ranked_reconciliation'])
        if approvals and approvals[-1].payload['epoch']+1==epoch and approvals[-1].payload['proofs']!=data['proofs']:
            raise ValidationError('Approved image set changed')
        artifacts = self._ranked_events(['research_artifact'])
        if any(e.payload['request_id']==request_id for e in artifacts):
            raise ValidationError('Target request already has artifacts')
        expected = {}
        for identity in cp['confirmed']:
            saved = self.research_candidate_recovery(token,epoch,request_id,identity,None)
            if not saved or not saved.get('candidate'):
                raise ValidationError('Confirmed gallery missing')
            for i,photo in enumerate(saved['candidate']['images']):
                intent = 'image:'+hashlib.sha256(f'{identity}:{i}'.encode()).hexdigest()
                expected[intent] = (str(photo['artifact_id']),photo['sha256'])
        gallery = data['gallery']
        if gallery:
            identity = cp['next']
            if not identity or self.research_candidate_recovery(token,epoch,request_id,identity,None):
                raise ValidationError('Next gallery already exists')
            platform = identity.split(':')[0]
            proof = gallery['gallery_evidence']
            validate_gallery_evidence(proof,platform,identity,gallery['images'])
            original = self._homepage_observations(cp['source'])
            if gallery.get('variant')!=proof['variant'] or gallery.get('evidence_sha256')!=canonical_hash(proof):
                raise ValidationError('Gallery proof changed')
            if hp.global_pool.text_sales(original['ranking_manifest']):
                try:
                    hp.verify_card_gallery(original, identity, proof['variant'], gallery['images'])
                except (ValueError, TypeError, KeyError, AttributeError) as exc:
                    raise ValidationError('Gallery card changed') from exc
            else:
                photos = [r for r in original['photos'] if r['identity']==identity and r['status']=='qualified']
                if (len(photos)!=1 or photos[0].get('selected_variant') not in (None,'',proof['variant'])
                        or ((platform == 'mercado-libre-mx' or photos[0].get('primary_image_kind') == 'original')
                            and gallery_image_identity(photos[0]['images'][0]['source'],platform) not in [gallery_image_identity(url,platform) for url in gallery['images']])):
                    raise ValidationError('Gallery variant changed')
            missing = False
            for i in range(len(gallery['images'])):
                intent = 'image:'+hashlib.sha256(f'{identity}:{i}'.encode()).hexdigest()
                if intent not in data['proofs']:
                    missing = True
                elif missing:
                    raise ValidationError('Out of order image')
                else:
                    expected[intent]=None
        final_key = 'evidence:'+hashlib.sha256(b'').hexdigest()
        expected[final_key] = (cp['source'].split(':')[1],cp['source'].split(':')[-1])
        for event in artifacts:
            if event.payload['request_id']==cp['source_request'] and event.payload['intent_id'] in self._round_evidence_keys():
                expected[event.payload['intent_id']]=(str(event.receipt['artifact_id']),event.receipt['digest'])
        if set(expected)!=set(data['proofs']):
            raise ValidationError('Gallery receipts incomplete')
        events = self.env[PREFIX+'event'].sudo()
        for intent, proof in data['proofs'].items():
            rid = proof['owner']
            original = artifacts.filtered(lambda e:e.submission_key==self._research_intent_key(rid,intent))
            pair = (proof['artifact_id'],proof['digest'])
            if (rid not in data['sources'] or len(original)!=1 or original.worker_uid!=self.env.user
                    or original.payload['request_id']!=rid or original.payload['intent_id']!=intent
                    or pair!=(str(original.receipt['artifact_id']),original.receipt['digest'])
                    or expected[intent] and pair!=expected[intent]
                    or intent.startswith('evidence:') and rid!=cp['source_request']):
                raise ValidationError('Unverified artifact reference')
            art = self.env[PREFIX+'artifact'].sudo().browse(int(pair[0])).exists()
            if (not art or art.case_id!=self.case_id or art.company_id!=self.company_id or art.digest!=pair[1]
                    or hashlib.sha256(base64.b64decode(art.data,validate=True)).hexdigest()!=pair[1]):
                raise ValidationError('Invalid gallery bytes')
            events._append(dict(task_id=self.id,company_id=self.company_id.id,worker_uid=self.env.uid,
                submission_key=self._research_intent_key(request_id,intent),kind='research_artifact',
                payload=dict(original.payload,request_id=request_id),digest=original.digest,receipt=original.receipt))
        receipt = dict(key=key,request_id=request_id,grant=cp.get('grant',0))
        events._append(dict(task_id=self.id,company_id=self.company_id.id,worker_uid=self.env.uid,
            submission_key='ranked-handoff:'+key,kind='ranked_gallery_handoff',
            payload=data,digest=key,receipt=receipt))
        self._set({'research_heartbeat_at':fields.Datetime.now()})
        return receipt

    def _ranked_transfer_resume_key(self, *, require_approval=True):
        # Only replay a server-committed handoff. No new epoch, grant or import.
        if self.state!='waiting' or (self.status_detail or {}).get('code')!='ranked_transfer_blocked':
            return None
        current=self.request_ids.filtered(lambda r:not r.retry_superseded and r.state in ('unknown','dispatched'))
        if len(current)!=1 or current.state!='unknown':
            return None
        waits=self._ranked_events(['wait'])
        if not waits or waits[-1].payload!=self.status_detail:
            return None
        wait=waits[-1]
        if require_approval and not self._ranked_events(['ranked_resume']).filtered(
                lambda e:e.submission_key==f'ranked-resume:{wait.id}'):
            return None
        receipts=self._ranked_events(['ranked_gallery_handoff']).filtered(
            lambda e:e.worker_uid==wait.worker_uid and e.receipt.get('request_id')==current.request_id)
        if len(receipts)!=1:
            return None
        key=canonical_hash([current.request_id,self.lease_epoch,receipts.payload])
        if receipts.digest==key and receipts.receipt.get('key')==key:
            return key
        return None

    def _authorize_ranked_reconciliation(self,data,digest):
        """Local operator only. Commit supersession and one recovery grant together."""
        self.ensure_one()
        if not self.env.su or digest!=canonical_hash(data):
            raise AccessError('Local operator and fresh preview required')
        self.case_id._lock()
        self.case_id._collection_case_fence()
        self._lock()
        prior = self._ranked_events(['ranked_reconciliation']).filtered(lambda e:e.digest==digest)
        if prior:
            return prior.receipt
        case = self.case_id.sudo()
        if (self.id!=data['task'] or self.company_id.id!=data['company'] or self.snapshot_id.id!=data['snapshot']
                or case._wb_snapshot(case)!=self.snapshot_id or self.research_archived or case.collection_archived
                or self.state!='waiting' or data['state']!='waiting' or self.lease_epoch!=data['epoch']
                or self.worker_uid or self.lease_token or self.lease_expires_at or not self.scoped_research
                or self.task_type!='research.bestseller' or self.shein_collection_policy=='primary-v1'
                or (self.status_detail or {}).get('code')!='ranked_import_conflict'
                or data['intent'].get('reason')!='gallery_conflict' or data['intent']['state']!='unknown'
                or data['grant'] not in (0,300) or canonical_hash(self.payload)!=data['input_hash']):
            raise ValidationError('Stale reconciliation preview')
        current = self.request_ids.filtered(lambda r:not r.retry_superseded and r.state in ('unknown','dispatched'))
        events = self.env[PREFIX+'event'].sudo().search([('task_id','=',self.id)],order='id')
        if (len(current)!=1 or current.request_id!=data['request'] or current.state!='unknown'
                or [[e.id,e.kind,e.digest] for e in events]!=data['events']):
            raise ValidationError('Original request or receipts changed')
        cp = self._ranked_checkpoint(proposal=data['proposal'])
        if cp['state']!='frozen' or cp['next']!=data['next'] or cp['source']==data['prior']['source']:
            raise ValidationError('Different next gallery')
        old = self._homepage_observations(data['prior']['source'])
        if (canonical_hash(old['ranking_manifest'])!=data['prior']['ranking'] or hp.valid_slot(
                old['ranking_manifest'],cp['confirmed'],[],cp['next'],registered=cp['failures'])):
            raise ValidationError('Unexplained conflict')
        imported = self._ranked_events(['candidate_import'])
        entries = self.env[PREFIX+'library'].sudo().search([('task_id','=',self.id)],order='id')
        if [e.receipt['library_id'] for e in imported]!=entries.ids:
            raise ValidationError('Another import found')
        for entry,event in zip(entries,imported):
            if (entry.gallery_state!='complete' or entry.snapshot_id!=self.snapshot_id
                    or entry.case_id!=self.case_id or entry.company_id!=self.company_id
                    or not self._verified_candidate_recovery(entry,event,cp['source_request'],event.receipt['identity'],None)):
                raise ValidationError('Incomplete original gallery')
        # The conflict wait is discharged by this locked operation only. The
        # original wait event and all old request receipts remain immutable.
        self._set({'status_detail':dict(code='ranked_reconciled',message='原始排名和入库回执已核验')})
        receipt = self._retry_unknown_research(automatic=False)
        if receipt['state']!='queued':
            raise ValidationError('Unable to supersede original request')
        events._append(dict(task_id=self.id,company_id=self.company_id.id,
            submission_key=f'ranked-reconciliation:{self.lease_epoch}',worker_uid=self.env.uid,
            kind='ranked_reconciliation',payload=data,digest=digest,receipt=receipt))
        return receipt
