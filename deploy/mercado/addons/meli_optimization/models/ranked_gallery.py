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
