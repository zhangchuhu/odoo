"""Disposable, explicitly synthetic archived image fixtures; no external traffic."""
import base64
import hashlib
import json
import uuid
from types import SimpleNamespace
from unittest.mock import patch
import odoo
from psycopg2.errors import DeadlockDetected, SerializationFailure, UniqueViolation
from odoo.tests import TransactionCase, tagged
from odoo.exceptions import AccessError, ValidationError
from ..domain import canonical_hash


@tagged('post_install', '-at_install')
class LibraryCase(TransactionCase):
    def setUp(self):
        super().setUp()
        self.ui = self.env['meli.optimization.case']

    def test_library_style_aliases(self):
        from ..domain import library_categories as lc
        for key, aliases in {
            'skirt_set': 'womens_skirt_set skirt_set',
            'pants_set': 'womens_pants_set pants_set shorts_set womens_shorts_set',
            'top': 'top blouse vest shirt', 'skirt': 'skirt', 'pants': 'pants shorts',
            'outerwear': 'coat jacket', 'jumpsuit': 'jumpsuit', 'dress': 'dress',
        }.items():
            for alias in aliases.split():
                self.assertEqual(lc.classify_style({'visual_category': alias.upper()}), (key, 'collection'))
        for alias in ['MLM', 'Mercado Libre México', 'mercado-libre-mx', 'Mercado Libre Mexico']:
            self.assertEqual(lc.platform_key(alias), 'mercado-libre-mx')
        self.assertEqual(lc.platform_key(' SHEIN US '), 'shein-us')
        self.assertEqual(lc.platform_key('Temu'), 'temu')
        self.assertEqual(lc.platform_key('unsupported'), 'unknown')

    def test_library_title_fallback(self):
        from ..domain.library_categories import classify_style
        for style, examples in {
            'skirt_set': ['Skirt Suit', 'Skirt Set', 'Conjunto Falda Y Sudadera',
                          'Top And Skirt 2-Piece Set Wedding Guest Dress'],
            'pants_set': ['Vest + Suit Pants', 'Vest And Wide Leg Pants', 'Conjunto de pantalón y blusa'],
            'dress': ['Mini Dress, A-Line Skirt', 'Vestido De Manga Linterna'],
            'top': ['Blusa elegante'], 'pants': ['Suit Pants'], 'skirt': ['Falda larga'],
        }.items():
            for title in examples:
                self.assertEqual(classify_style({'title':title}), (style, 'title'), title)
        for title in [None, 'Traje De Encaje', '2 Piezas Elegante Conjunto', 'dressing room', 'skirt pants set']:
            self.assertEqual(classify_style({'title':title,'visual_features':'dress'}), ('unknown','unknown'))

    def test_library_style_conflict(self):
        from ..domain.library_categories import classify_style
        candidate = {'visual_category':'womens_skirt_set'}
        self.assertEqual(classify_style(dict(candidate, title='Vest And Pants Set')), ('unknown','unknown'))
        self.assertEqual(classify_style(dict(candidate, title='Dress Set')), ('skirt_set','collection'))


    def test_reuse_requires_identical_ordered_verified_gallery(self):
        from ..models.library import _same_verified_gallery
        image={'source':'https://img.sheincdn.com/a.jpg','sha256':'a'*64,'artifact_id':'1'}
        old={'platform':'shein-us','item_id':'123','images':[image],'rating':4.49}
        fresh={'platform':'shein-us','item_id':'123','images':[dict(image,artifact_id='2')],'rating':4.5}
        self.assertTrue(_same_verified_gallery(old,fresh))
        self.assertFalse(_same_verified_gallery(old,dict(fresh,item_id='456')))
        self.assertFalse(_same_verified_gallery(old,dict(fresh,images=[dict(image,sha256='b'*64)])))
        self.assertFalse(_same_verified_gallery(old,dict(fresh,images=[dict(image,source='https://img.sheincdn.com/b.jpg')])))
        self.assertFalse(_same_verified_gallery(dict(old,images=[]),dict(fresh,images=[])))

    def test_running_research_candidate_import_is_scoped_and_idempotent(self):
        self._check_running_research_candidate_import(False)

    def test_running_research_candidate_import_without_screenshot(self):
        self._check_running_research_candidate_import(True)

    def test_primary_only_replay_and_single_photo_upgrade(self):
        self._check_running_research_candidate_import(True,primary=True)

    def test_thumbnail_review_upgrades_using_original_bytes(self):
        self._check_running_research_candidate_import(True,primary=True,thumbnail=True)

    def test_card_only_import_requires_full_gallery_under_primary_rollout(self):
        self.env['ir.config_parameter'].sudo().set_param('meli_optimization.shein_primary_import', '1')
        self._check_running_research_candidate_import(True, card_only=True)

    def _check_running_research_candidate_import(self,no_screenshot,primary=False,thumbnail=False,card_only=False):
        image='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        values={'source_sku':'SKU','image_data':image,'image_mime':'image/png','platform':'shein-us','min_sold':500,'min_reviews':20,'min_rating':4.1,'result_limit':5,'strategy':'shein-home-v1'}
        if card_only:
            values.update(card_only_acceptance=True)
        d=self.ui.workbench_collection_create(values);self.start_collection(d)
        tasks=self.env['meli.optimization.task']; evidence=[{'id':'e','source':'snapshot','observed_at':'2026-11-15T00:00:00Z'}]
        facts=tasks.search([('case_id','=',d['id']),('task_type','=','product.facts')]);claim=facts.claim(['product.facts'])
        facts.complete(claim['lease_token'],claim['lease_epoch'],'facts',{'schema_version':'1','evidence':evidence,'facts':[{'name':'garment','value':'dress','evidence_ids':['e']}],'uncertainties':[]})
        keywords=tasks.search([('case_id','=',d['id']),('task_type','=','research.keywords')]);claim=keywords.claim(['research.keywords'])
        keywords.complete(claim['lease_token'],claim['lease_epoch'],'keywords',{'schema_version':'1','evidence':evidence,'status':'complete','keywords':[{'text':'dress','evidence_ids':['e']}]})
        task=tasks.search([('case_id','=',d['id']),('task_type','=','research.bestseller')]); task.prepare_scoped_research()
        worker=self.env['res.users'].create({'name':'Candidate import worker','login':'candidate-import-worker','company_id':task.company_id.id,'company_ids':[(6,0,task.company_id.ids)],'group_ids':[(6,0,[self.env.ref('meli_optimization.group_research_worker').id])]})
        task=task.with_user(worker);claim=task.claim(['research.bestseller']);token,epoch=claim['lease_token'],claim['lease_epoch'];request='candidate-import-request'
        task.checkpoint(token,epoch,'registered',{'request_id':request,'state':'unknown'})
        def upload(intent,raw,mime):
            return task.research_artifact(token,epoch,request,intent,{'data':base64.b64encode(raw).decode(),'digest':hashlib.sha256(raw).hexdigest(),'mime_type':mime})
        identity='shein-us:123';data={'platform':'shein-us','details':[{'identity':identity,'product_id':'123','status':'qualified','title':'Dress','detail_url':'https://us.shein.com/a-p-123.html'}],'v3_observations':{'details':[{'identity':'123','sales_lower_bound':500,'sales_text':'500+ sold','reviews_display':'20','review_decision':'threshold_met','status':'threshold_met'}],'visual':[{'identity':'123','result':{'level':'highly_similar'}}]}}
        if card_only:
            self.assertFalse(task.sudo().shein_collection_policy)
            data['details'][0]['detail_url'] += '?src=card'
            data['v3_observations']['details'][0].update(metric_source='search_card', card_only=True)
        if primary:data['v3_observations']['details'][0]['rating_display']='4.5'
        evidence_key = 'evidence:' + hashlib.sha256(b'homepage-round-0' if card_only else b'').hexdigest()
        raw=json.dumps(data,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()
        ev=upload(evidence_key,raw,'application/json')
        img=upload('image:'+hashlib.sha256((identity+':0').encode()).hexdigest(),base64.b64decode(image),'image/png')
        candidate={'platform':'shein-us','item_id':'123','title':'Dress','url':'https://us.shein.com/a-p-123.html','raw_url':'https://us.shein.com/a-p-123.html','query':'dress','selection_reason':'highly_similar','observed_at':'2026-11-15T00:00:00Z','sold_lower_bound':500,'sold_upper_bound':None,'review_count':20,'reviews_display':'20','position':1,'sold_display':'500+ sold','sales_tier':'threshold_met','image_url':'https://cdn.sheincdn.com/1.png','gallery_image_urls':['https://cdn.sheincdn.com/1.png'],'visual_category':'dress','is_ad':False,'rating':None,'evidence_ids':['e']}
        if card_only:
            receipts = {evidence_key: dict(artifact_id=str(ev['artifact_id']), digest=ev['digest']),
                        'image:'+hashlib.sha256((identity+':0').encode()).hexdigest():
                            dict(artifact_id=str(img['artifact_id']), digest=img['digest'])}
            task._verify_gallery_receipts(request, str(ev['artifact_id']), ev['digest'], receipts)
            with self.assertRaises(ValidationError):
                task._verify_gallery_receipts(request, str(ev['artifact_id']), ev['digest'], {})
        if primary:candidate['rating']=4.5
        candidate['images']=[{'artifact_id':str(img['artifact_id']),'image_id':'123:0','order':0,'role':'reference','source':candidate['image_url'],'mime_type':'image/png','sha256':img['digest'],'width':1,'height':1,'evidence_ids':['e']}]
        result={'schema_version':'1','evidence':[{'id':'e','source':'odoo-artifact:%s:sha256:%s' % (ev['artifact_id'],ev['digest']),'observed_at':'2026-11-15T00:00:00Z'}],'status':'complete','candidates':[candidate],'supplemental_candidates':[]}
        payload={'identity':identity,'result':result,'evidence_artifact_id':str(ev['artifact_id']),'evidence_digest':ev['digest'],'images':[{'key':identity+':0','artifact_id':str(img['artifact_id']),'digest':img['digest']}],'screenshot_sha256':hashlib.sha256(base64.b64decode(image)).hexdigest(),'screenshot':image}
        if card_only:
            candidate.pop('rating')
            candidate['raw_url'] = data['details'][0]['detail_url']
            with self.assertRaisesRegex(ValidationError, '完整图库证据'):
                task.research_candidate_import(token,epoch,request,payload)
        if no_screenshot:
            payload.pop('screenshot');payload.pop('screenshot_sha256')
            payload['gallery_evidence']={'version':'gallery_evidence_v2','platform':'shein-us','identity':identity,'variant':'grey',
                'photos':[{'order':0,'thumbnail':candidate['image_url'],'source':candidate['image_url']}]}
        if primary:
            task.sudo()._set({'shein_collection_policy':'primary-v1'})
            variant='[[],["grey"]]'
            raw_variant=json.dumps([candidate['url'],[],['grey']])
            scope=dict(gallery_state='primary_only',task_id=task.id,snapshot_id=task.snapshot_id.id,
                identity=identity,variant_scope='variant',variant_key=variant,source=candidate['image_url'],
                sha256=img['digest'],observed_at=candidate['observed_at'])
            data['primary_photo']=dict(photo=1,detail=data['details'][0],variant=raw_variant,source=scope['source'],sha256=scope['sha256'])
            data['primary_evidence']=scope
            data['v3_observations']['photos']=[dict(identity=identity,status='qualified',classification='highly_similar',images=[data['primary_photo']])]
            if thumbnail:
                thumb=scope['source'].replace('1.png','1_thumbnail_120x.webp')
                data['primary_photo'].update(image_kind='thumbnail',source=thumb,sha256='b'*64)
                gallery=dict(payload['gallery_evidence'],variant=raw_variant)
                gallery['photos']=[dict(order=0,thumbnail=thumb,source=scope['source'])]
                data['variant_recheck']=dict(original_variant=raw_variant,gallery=gallery)
            raw=json.dumps(data).encode()
            primary_key=identity+':'+hashlib.sha256(variant.encode()).hexdigest()+':0'
            image_receipt=upload('primary-image:'+hashlib.sha256(primary_key.encode()).hexdigest(),base64.b64decode(image),'image/png')
            ev=upload('primary-evidence:'+hashlib.sha256(('\0'.join([identity,variant,'primary_only'])).encode()).hexdigest(),raw,'application/json')
            primary_payload=json.loads(json.dumps(payload))
            primary_payload.pop('gallery_evidence')
            primary_payload.update(primary_evidence=scope,evidence_artifact_id=str(ev['artifact_id']),evidence_digest=ev['digest'])
            primary_payload['result']['evidence'][0]['source']='odoo-artifact:%s:sha256:%s'%(ev['artifact_id'],ev['digest'])
            primary_payload['images'][0].update(key=primary_key,artifact_id=str(image_receipt['artifact_id']))
            primary_payload['result']['candidates'][0]['images'][0]['artifact_id']=str(image_receipt['artifact_id'])
            first=task.research_candidate_import(token,epoch,request,primary_payload)
            self.assertEqual(first['gallery_state'],'primary_only')
            self.assertEqual(first['primary_source'], first['primary_image']['source'])
            self.assertEqual(first['primary_sha256'], first['primary_image']['sha256'])
            self.assertEqual(task.research_candidate_import(token,epoch,request,primary_payload),first)
            self.assertEqual(task.research_candidate_import_status(token,epoch,request,identity,variant),first)
            self.assertIsNone(task.research_candidate_recovery(token,epoch,request,identity,variant))
            self.assertIsNone(task.research_candidate_import_status(token,epoch,request,identity,'[[],["blue"]]'))
            for change in ({'variant_key':'[[],["blue"]]'}, {'snapshot_id':scope['snapshot_id']+1}, {'sha256':'0'*64}):
                with self.assertRaises(ValidationError):
                    task.research_candidate_import(token,epoch,request,dict(primary_payload,primary_evidence=dict(scope,**change)))
            payload['primary_evidence']=dict(scope,gallery_state='complete')
            with self.assertRaises(ValidationError):
                task.research_candidate_import(token,epoch,request,payload)
            payload['gallery_evidence']['variant']=raw_variant
            upgraded=task.research_candidate_import(token,epoch,request,payload)
            self.assertEqual((upgraded['gallery_state'],upgraded['library_id']),('complete',first['library_id']))
            self.assertEqual(task.research_candidate_import(token,epoch,request,primary_payload),upgraded)
            self.assertEqual(task.research_candidate_import_status(token,epoch,request,identity,variant),upgraded)
            task.checkpoint(token, epoch, 'original-succeeded', {'request_id': request, 'state': 'succeeded'})
            new_token=str(uuid.uuid4())
            task.sudo()._set({'lease_epoch':epoch+1,'lease_token':new_token})
            with self.assertRaises(ValidationError):
                task.research_candidate_import(token,epoch,request,primary_payload)
            task.checkpoint(new_token,epoch+1,'registered-2',{'request_id':'new-request','state':'unknown'})
            self.assertEqual(task.research_candidate_import_status(new_token,epoch+1,'new-request',identity,variant),upgraded)
            recovered = task.research_candidate_recovery(new_token, epoch+1, 'new-request', identity, variant)
            self.assertEqual(recovered, {'candidate': candidate, 'source_request_id': request,
                                         'receipt': upgraded, 'evidence': result['evidence']})
            self.assertIsNone(task.research_candidate_recovery(new_token, epoch+1, 'new-request', identity, '[[],["blue"]]'))
            with self.assertRaises(ValidationError):
                task.research_candidate_recovery(token, epoch, request, identity, variant)
            with self.assertRaises(AccessError):
                task.research_candidate_recovery(new_token, epoch+1, 'unregistered', identity, variant)
            # Damage only the original binary, retaining its claimed digest and import receipt.
            artifact = self.env['meli.optimization.artifact'].browse(img['artifact_id'])
            with self.assertRaisesRegex(RuntimeError, 'restore fixture'), self.env.cr.savepoint():
                artifact._set({'data': base64.b64encode(b'damaged').decode()})
                self.assertEqual(task.research_candidate_recovery(new_token, epoch+1, 'new-request', identity, variant),
                                 {'state': 'conflict', 'reason': 'archive_unverified'})
                raise RuntimeError('restore fixture')
            intent = 'evidence:' + hashlib.sha256(b'').hexdigest()
            task.research_artifact(new_token, epoch+1, 'new-request', intent, {
                'data': base64.b64encode(raw).decode(), 'digest': hashlib.sha256(raw).hexdigest(),
                'mime_type': 'application/json'})
            task.seal_scoped_manifest(new_token, epoch+1, 'new-request', [intent])
            task.checkpoint(new_token, epoch+1, 'resolved', {'request_id': 'new-request', 'state': 'succeeded'})
            task.complete(new_token, epoch+1, 'completed', result)
            self.assertEqual(task.state, 'succeeded')
            self.assertFalse(task.status_detail)
            # A stale reconciliation snapshot can arrive after the last import.
            task._set({'research_gallery_progress': dict(
                total=1, completed=0, skipped=0, current=identity, stage='reconcile_import', retry=1,
                items=[dict(identity=identity, state='reconciling', library_id=None, reason='')])})
            viewed = next(row for row in self.ui.workbench_detail(d['id'])['tasks'] if row['id']==task.id)
            gallery = viewed['research_gallery_progress']
            self.assertEqual((gallery['completed'], gallery['stage'], gallery['current']), (1, 'finish', ''))
            self.assertEqual(gallery['items'][0]['library_id'], upgraded['library_id'])

            self.assertEqual(self.env['meli.optimization.library'].search_count([('task_id','=',task.id)]),1)
            return
        task._set({'research_gallery_progress':{'total':2,'completed':0,'skipped':0,'current':identity,'stage':'import','retry':0,'items':[{'identity':identity,'state':'processing','library_id':None,'reason':''},{'identity':'shein-us:124','state':'pending','library_id':None,'reason':''}]}})
        first=task.research_candidate_import(token,epoch,request,payload)
        self.assertEqual(task.state,'running');self.assertEqual(first,task.research_candidate_import(token,epoch,request,payload))
        self.assertEqual(task.research_gallery_progress['items'][0]['library_id'],first['library_id'])
        self.assertEqual(task.research_gallery_progress['current'],'shein-us:124')
        viewed = next(row for row in self.ui.workbench_detail(d['id'])['tasks'] if row['id']==task.id)
        operator = viewed['research_operator_progress']
        self.assertEqual(operator['counts']['imported'],1)
        self.assertEqual(operator['latest']['identity'],identity)
        self.assertTrue(operator['latest']['at'])
        self.assertNotIn('items',operator)
        self.assertEqual(task.research_candidate_import_status(token,epoch,request,identity),first)
        recovered = task.research_candidate_recovery(token, epoch, request, identity, None)
        self.assertEqual(recovered['candidate'], candidate)
        self.assertEqual(recovered['source_request_id'], request)
        self.assertIsNone(task.research_candidate_import_status(token,epoch,request,'shein-us:999'))
        self.assertEqual(self.env['meli.optimization.library'].sudo().search_count([('task_id','=',task.id)]),1)
        changed=json.loads(json.dumps(payload['result']))
        changed['candidates'][0]['observed_at']='2026-11-16T00:00:00Z'
        case=task.case_id.sudo()
        with self.assertRaises(ValidationError):case._library_research_import_result(case,task,changed,{})
        reused=case._library_research_import_result(case,task,changed,{},allow_same_gallery=True)
        self.assertEqual(reused['library_ids'],[first['library_id']])
        changed['candidates'][0]['images'][0]['sha256']='a'*64
        with self.assertRaises(ValidationError):case._library_research_import_result(case,task,changed,{},allow_same_gallery=True)
        with self.assertRaises(ValidationError):task.research_candidate_import(token,epoch,request,dict(payload,evidence_digest='0'*64))
        with self.assertRaises(ValidationError):task.research_candidate_import(token,epoch,request,dict(payload,screenshot='AAAA'))
        if no_screenshot:
            altered=json.loads(json.dumps(payload));altered['gallery_evidence']['photos'][0]['thumbnail']='https://cdn.sheincdn.com/wrong.png'
            with self.assertRaises(ValidationError):task.research_candidate_import(token,epoch,request,altered)
        altered=json.loads(json.dumps(payload));altered['result']['candidates'][0]['sold_lower_bound']=900
        with self.assertRaises(ValidationError):task.research_candidate_import(token,epoch,request,altered)
        altered=json.loads(json.dumps(payload));altered['images'][0]['artifact_id']='999'
        with self.assertRaises(ValidationError):task.research_candidate_import(token,epoch,request,altered)
        with self.assertRaises(ValidationError):task.research_candidate_import('wrong',epoch,request,payload)
        # Legacy imports can have a second request-specific success for the same entry.
        # Recovery cannot attribute those successes to a unique original request.
        events = self.env['meli.optimization.event'].sudo()
        original = events.search([('task_id', '=', task.id), ('kind', '=', 'candidate_import')])
        task.checkpoint(token, epoch, 'second', {'request_id': 'second', 'state': 'unknown'})
        key = 'candidate-import:' + hashlib.sha256(('second\0' + identity).encode()).hexdigest()
        events._append(dict(task_id=task.id, company_id=task.company_id.id, submission_key=key,
                            digest=original.digest, kind=original.kind, payload=original.payload,
                            receipt=original.receipt, worker_uid=task.env.uid))
        self.assertEqual(task.research_candidate_recovery(token, epoch, 'second', identity, None),
                         {'state': 'conflict', 'reason': 'archive_unverified'})

    def test_shein_home_task_config_is_versioned_without_changing_legacy(self):
        image='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        values={'source_sku':'SKU','image_data':image,'image_mime':'image/png','platform':'shein-us','min_sold':500,'min_reviews':20,'min_rating':4.1,'result_limit':5}
        old=self.ui.workbench_collection_create(values)['snapshot']['payload']['collection_config']
        self.assertNotIn('strategy',old)
        detail=self.ui.workbench_collection_create(dict(values,strategy='shein-home-v1'))
        new=detail['snapshot']['payload']['collection_config']
        self.assertEqual(new['strategy'],'shein-home-v1')
        self.assertEqual(new['min_reviews'],20)
        self.assertEqual(new['max_pages_per_query'],1)
        self.assertFalse(self.env['meli.optimization.case'].browse(detail['id'])._collection_start_missing(self.env['meli.optimization.snapshot'].browse(detail['snapshot']['id'])))

    def test_shein_home_import_requires_reviews_and_not_rating(self):
        image='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        values={'source_sku':'SKU','image_data':image,'image_mime':'image/png','platform':'shein-us','min_sold':500,'min_reviews':20,'min_rating':4.1,'result_limit':5,'strategy':'shein-home-v1'}
        d=self.ui.workbench_collection_create(values);self.start_collection(d)
        tasks=self.env['meli.optimization.task'];evidence=[{'id':'e','source':'snapshot','observed_at':'2026-11-15T00:00:00Z'}]
        facts=tasks.search([('case_id','=',d['id']),('task_type','=','product.facts')]);c=facts.claim(['product.facts'])
        facts.complete(c['lease_token'],c['lease_epoch'],'facts',{'schema_version':'1','evidence':evidence,'facts':[{'name':'garment','value':'dress','evidence_ids':['e']}],'uncertainties':[]})
        keywords=tasks.search([('case_id','=',d['id']),('task_type','=','research.keywords')]);c=keywords.claim(['research.keywords'])
        keywords.complete(c['lease_token'],c['lease_epoch'],'keywords',{'schema_version':'1','evidence':evidence,'status':'complete','keywords':[{'text':'dress','evidence_ids':['e']}]})
        task=tasks.search([('case_id','=',d['id']),('task_type','=','research.bestseller')]);aid=self.ui.workbench_upload_garment(d['id'],image,'image/png');art=self.env['meli.optimization.artifact'].browse(aid)
        candidate={'platform':'shein-us','item_id':'123','url':'https://us.shein.com/a-p-123.html','raw_url':'https://us.shein.com/a-p-123.html','query':'dress','selection_reason':'similar','observed_at':'2026-11-15T00:00:00Z','sold_lower_bound':500,'sold_upper_bound':None,'review_count':20,'reviews_display':'20','position':1,'sold_display':'500+ sold','sales_tier':'threshold_met','image_url':'https://example.test/image.png','visual_category':'dress','is_ad':False,'rating':None,'evidence_ids':['e']}
        img={'artifact_id':str(aid),'image_id':'candidate','order':0,'role':'reference','source':'https://example.test/image.png','mime_type':'image/png','sha256':art.digest,'width':1,'height':1,'evidence_ids':['e']}
        low=dict(candidate,item_id='124',review_count=19,reviews_display='19')
        extra=dict(candidate,item_id='125',sold_display='100+ sold',sold_lower_bound=100,sales_tier='supplemental')
        result={'schema_version':'1','evidence':evidence,'status':'complete','candidates':[candidate,low],'supplemental_candidates':[extra]};c=task.claim(['research.bestseller']);task.complete(c['lease_token'],c['lease_epoch'],'research',result)
        imported=self.ui.workbench_library_research_import(d['id'],task.id,{'shein-us:123':img,'shein-us:124':img,'shein-us:125':img})
        self.assertEqual(imported['pending'],['shein-us:124']);self.assertEqual(len(imported['library_ids']),2)

    def test_category_attribute_response_is_read_as_an_array(self):
        import io
        from odoo.addons.meli_platform_adapter.transport import PlatformResponse
        response=PlatformResponse(200, {}, io.BytesIO(b'[{"id":"COLOR"}]'))
        shop=SimpleNamespace(_token=lambda:'fixture')
        with patch('odoo.addons.meli_optimization.models.image_publish.transport.send',return_value=response):
            self.assertEqual(self.ui._image_publish_read(shop,'/categories/CBT321/attributes'), [{'id':'COLOR'}])
        response=PlatformResponse(206, {}, io.BytesIO(b'{}'))
        with patch('odoo.addons.meli_optimization.models.image_publish.transport.send',return_value=response):
            with self.assertRaises(ValidationError): self.ui._image_publish_read(shop,'/items/CBT321')

    def test_reconcile_rate_limited_group_update(self):
        from ..domain.image_publish import reserve_step, mark_dispatched, finish_step

        detail = self.ui.workbench_create({'shop': 'test', 'item_id': 'MLM123', 'title': 'test'})
        proposal = self.env['meli.optimization.proposal'].create({
            'case_id': detail['id'], 'payload': {'action': 'fixture'}})
        uploaded = ['n1', 'n2', 'n3', 'n4', 'n5', 'n6']
        target = {'picture_ids': ['old', 'other'], 'picture_limit': 10, 'variant_picture_limit': 10,
                  'selected_group_variant_ids': ['1'],
                  'variants': [{'id': '1', 'picture_ids': ['old']}, {'id': '2', 'picture_ids': ['other']}]}
        progress = dict(phase='ready', model='traditional_group', total=6, uploaded=uploaded, target=target)
        for i, nonce in enumerate(('a' * 32, 'b' * 32, 'c' * 32)):
            progress = mark_dispatched(reserve_step(progress, nonce), nonce)
            if i < 2:
                observed = {k: progress['batch']['plan'][i][k] for k in ('root', 'variants')}
                progress = finish_step(progress, nonce, 'success', observed_ids=observed)
        progress = finish_step(progress, nonce, 'unknown')
        receipt = dict(nonce=nonce, step=2, operation='update', outcome='unknown', stage='response',
                       http_status=400, code='validation_error', message='Cannot update item CBT123 | local_rate_limited')
        progress['diagnostics'] = [receipt]
        row = self.env['meli.optimization.image.publication']._append({
            'case_id': detail['id'], 'company_id': self.env.company.id, 'proposal_id': proposal.id,
            'actor_id': self.env.uid, 'preview_digest': 'partial', 'preview': {'shop_id': 1},
            'state': 'reconciliation_required', 'progress': progress})
        shop = SimpleNamespace(id=1, company_id=self.env.company)
        before = {'root': ['old', 'other', 'n1', 'n2'], 'variants': {'1': ['old', 'n1', 'n2'], '2': ['other']}}

        def reconcile(current):
            with patch.object(type(self.ui), '_gallery_shop', return_value=shop), \
                    patch.object(type(self.ui), '_image_publish_group_current', return_value=current):
                return self.ui.workbench_image_publish_reconcile(detail['id'], row.id)

        job = self.ui.workbench_detail(detail['id'])['image_publications'][0]
        self.assertIn('限流', job['message'])
        self.assertTrue(job['can_reconcile'])
        self.assertFalse(job['can_resume'])
        for invalid in (dict(receipt, nonce='d' * 32), dict(receipt, step=1),
                        dict(receipt, message='invalid pictures'), dict(receipt, stage='request', http_status=None)):
            row._set({'progress': dict(progress, diagnostics=[invalid])})
            self.assertEqual(reconcile(before)['state'], 'reconciliation_required')
        row._set({'progress': progress})
        for drift in (dict(before, root=before['root'][::-1]),
                      dict(before, variants={'1': before['variants']['1'], '2': ['old']})):
            result = reconcile(drift)
            self.assertEqual(result['state'], 'reconciliation_required')
            self.assertEqual(row.progress['batch']['index'], 2)
            self.assertEqual(result['code'], 'update_readback_conflict')
        result = reconcile(before)
        self.assertEqual(result['state'], 'updating')
        self.assertEqual(result['code'], 'update_retry_ready')
        self.assertEqual(row.progress['uploaded'], uploaded)
        self.assertEqual(row.progress['diagnostics'], [receipt])
        job = self.ui.workbench_detail(detail['id'])['image_publications'][0]
        self.assertIn('第 3 步', job['message'])
        self.assertTrue(job['can_resume'])
        self.assertFalse(job['can_reconcile'])
        self.assertFalse(row.progress.get('dispatched'))
        self.assertFalse(row.progress.get('nonce'))
        with self.assertRaises(ValidationError):
            reconcile(before)
        resumed = reserve_step(row.progress, 'e' * 32)
        self.assertEqual((resumed['operation'], resumed['index']), ('update', 2))
        self.assertEqual(resumed['batch']['plan'][2]['variants']['1'], ['old', 'n1', 'n2', 'n3'])

        row._set({'state': 'reconciliation_required', 'progress': dict(progress, diagnostics=[dict(receipt, http_status=429, code='too_many_requests', message='')])})
        self.assertEqual(reconcile(before)['code'], 'update_retry_ready')

        # A late readback matching the requested update must advance, never replay it.
        row._set({'state': 'reconciliation_required', 'progress': dict(progress, diagnostics=[dict(receipt, http_status=429)])})
        applied = {'root': before['root'] + ['n3'], 'variants': {'1': ['old', 'n1', 'n2', 'n3'], '2': ['other']}}
        self.assertEqual(reconcile(applied)['state'], 'updating')
        self.assertEqual(row.progress['batch']['index'], 3)

    def test_retry_unknown_link_requires_operator_and_unchanged_readback(self):
        from datetime import timedelta
        from odoo import fields
        from ..domain.image_batch_plan import plan_batches, start_plan, reserve_batch_step, dispatch_batch_step, finish_batch_step
        detail=self.ui.workbench_create({'shop':'test','item_id':'MLM123','title':'test'})
        proposal=self.env['meli.optimization.proposal'].create({'case_id':detail['id'],'payload':{'action':'fixture'}})
        original={'root':['a','b'],'variants':{'1':['a','b']}}
        plan=plan_batches(['a','b'],[{'id':'1','picture_ids':['a','b']}],['1'],['n'],3,3)
        batch=finish_batch_step(dispatch_batch_step(reserve_batch_step(start_plan(plan,original),'a'*32),'a'*32),'a'*32,'unknown')
        progress={'phase':'reconciliation_required','operation':'link','model':'traditional_group','batch':batch,'nonce':'a'*32,
                  'dispatched_at':fields.Datetime.to_string(fields.Datetime.now()-timedelta(minutes=5))}
        row=self.env['meli.optimization.image.publication']._append({'case_id':detail['id'],'company_id':self.env.company.id,
            'proposal_id':proposal.id,'actor_id':self.env.uid,'preview_digest':'retry','preview':{'shop_id':1},'state':'reconciliation_required','progress':progress})
        shop=SimpleNamespace(id=1,company_id=self.env.company)
        with patch.object(type(self.ui),'_gallery_shop',return_value=shop),patch.object(type(self.ui),'_image_publish_group_current',return_value=original):
            with self.assertRaises(ValidationError): self.ui.workbench_image_publish_retry_link(detail['id'],row.id,False)
            self.assertEqual(self.ui.workbench_image_publish_retry_link(detail['id'],row.id,True)['state'],'linking')
            self.assertEqual(row.progress['batch']['phase'],'ready')

    def test_migrate_to_global_requires_explicit_rejection_and_unchanged_product(self):
        from datetime import timedelta
        from odoo import fields
        from ..domain.image_batch_plan import plan_batches, start_plan, reserve_batch_step, dispatch_batch_step, finish_batch_step
        detail=self.ui.workbench_create({'shop':'test','item_id':'MLM123','title':'test'})
        proposal=self.env['meli.optimization.proposal'].create({'case_id':detail['id'],'payload':{'action':'fixture'}})
        target={'picture_ids':['a','b'],'variants':[{'id':'1','picture_ids':['a','b']}],'selected_group_variant_ids':['1'], 'picture_limit':3,'variant_picture_limit':3}
        original={'root':['a','b'],'variants':{'1':['a','b']}}
        batch=finish_batch_step(dispatch_batch_step(reserve_batch_step(start_plan(plan_batches(['a','b'],target['variants'],['1'],['n'],3,3),original),'a'*32),'a'*32),'a'*32,'unknown')
        progress={'phase':'reconciliation_required','operation':'link','model':'traditional_group','batch':batch,'nonce':'a'*32,'target':target,'uploaded':['n'],'total':1,
                  'dispatched_at':fields.Datetime.to_string(fields.Datetime.now()-timedelta(minutes=5)),
                  'diagnostics':[{'nonce':'a'*32,'operation':'link','http_status':400,'code':'validation_error','message':'item.action.invalid: Cannot modify CBT item from this resource'}]}
        row=self.env['meli.optimization.image.publication']._append({'case_id':detail['id'],'company_id':self.env.company.id,
            'proposal_id':proposal.id,'actor_id':self.env.uid,'preview_digest':'migrate','preview':{'shop_id':1},'state':'reconciliation_required','progress':progress})
        shop=SimpleNamespace(id=1,company_id=self.env.company)
        with patch.object(type(self.ui),'_gallery_shop',return_value=shop),patch.object(type(self.ui),'_image_publish_group_current',return_value=original):
            with self.assertRaises(ValidationError): self.ui.workbench_image_publish_migrate_global(detail['id'],row.id,False)
            changed=dict(progress, batch=dict(batch,index=1))
            row._set({'progress':changed})
            with self.assertRaisesRegex(ValidationError,'已经绑定'): self.ui.workbench_image_publish_migrate_global(detail['id'],row.id,True)
            row._set({'progress':progress})
            self.assertEqual(self.ui.workbench_image_publish_migrate_global(detail['id'],row.id,True)['state'],'updating')
            self.assertEqual(row.progress['batch']['plan'][0]['kind'],'update')

    def test_abandon_unknown_upload_never_abandons_an_unknown_update(self):
        detail=self.ui.workbench_create({'shop':'test','item_id':'MLM123','title':'test'})
        proposal=self.env['meli.optimization.proposal'].create({'case_id':detail['id'],'payload':{'action':'fixture'}})
        progress={'phase':'reconciliation_required','operation':'upload','nonce':'a'*32,'dispatched':True,'uploaded':[],'total':1}
        row=self.env['meli.optimization.image.publication']._append({'case_id':detail['id'],'company_id':self.env.company.id,
            'proposal_id':proposal.id,'actor_id':self.env.uid,'preview_digest':'abandon-test','preview':{'fixture':True},'state':'reconciliation_required','progress':progress})
        self.assertEqual(self.ui.workbench_image_publish_abandon(detail['id'],row.id)['state'],'failed')
        preview={'digest':'abandon-test','execution_available':True,'seller_id':'11','target':{'model':'user_product','parent_id':'CBT456'},'desired_value':[{}]}
        with patch.object(type(self.ui),'_image_publish_preview',return_value=preview):
            retry=self.ui.workbench_image_publish_start(detail['id'],proposal.id,proposal.digest,'abandon-test')
            self.assertNotEqual(retry['id'],row.id)
            self.assertEqual(self.env['meli.optimization.image.publication'].browse(retry['id']).attempt,2)
        row._set({'state':'reconciliation_required','progress':dict(progress,operation='update')})
        with self.assertRaises(ValidationError):self.ui.workbench_image_publish_abandon(detail['id'],row.id)

    def test_publication_blocks_other_cases_for_same_platform_parent(self):
        first=self.ui.workbench_create({'shop':'test','item_id':'MLM123','title':'first'})
        second=self.ui.workbench_create({'shop':'test','item_id':'MLM456','title':'second'})
        p1=self.env['meli.optimization.proposal'].create({'case_id':first['id'],'payload':{'action':'fixture'}})
        p2=self.env['meli.optimization.proposal'].create({'case_id':second['id'],'payload':{'action':'fixture'}})
        preview={'digest':'fixture','execution_available':True,'seller_id':'11','shop_id':1,
                 'target':{'model':'user_product','parent_id':'CBT456'},'desired_value':[{}]}
        with patch.object(type(self.ui),'_image_publish_preview',return_value=preview):
            self.ui.workbench_image_publish_start(first['id'],p1.id,p1.digest,'fixture')
            with self.assertRaises(ValidationError):self.ui.workbench_image_publish_start(second['id'],p2.id,p2.digest,'fixture')

    def test_publication_fence_and_receipt_are_committed_across_cursors(self):
        from odoo import api, SUPERUSER_ID, sql_db
        db=sql_db.db_connect(self.env.cr.dbname)
        nonce='a'*32
        with db.cursor() as setup:
            env=api.Environment(setup,SUPERUSER_ID,{})
            batch=env['meli.optimization.batch'].create({'name':'publish fencing fixture'})
            case=env['meli.optimization.case'].create({'name':'publish fencing fixture','batch_id':batch.id})
            proposal=env['meli.optimization.proposal'].create({'case_id':case.id,'payload':{'action':'fixture'}})
            row=env['meli.optimization.image.publication']._append({'case_id':case.id,'company_id':case.company_id.id,
                'proposal_id':proposal.id,'actor_id':SUPERUSER_ID,'preview_digest':'fixture','preview':{'fixture':True},
                'state':'uploading','progress':{'phase':'in_flight','uploaded':[],'total':1,'nonce':nonce,'operation':'upload','index':0}})
            publication_id=row.id
            setup.commit()
        with db.cursor() as call:
            ui=api.Environment(call,SUPERUSER_ID,{})['meli.optimization.case']
            ui._image_publish_fence(publication_id,nonce)
            with self.assertRaises(ValidationError): ui._image_publish_fence(publication_id,nonce)
            diagnostic={'operation':'upload','stage':'response','http_status':200,'code':'ok','message':''}
            completed=ui._image_publish_complete(publication_id,nonce,'success',diagnostic=diagnostic,picture_id='111-CBT123_012026')
            self.assertEqual(completed['progress']['uploaded'],['111-CBT123_012026'])
            entry=completed['progress']['diagnostics'][-1]
            self.assertEqual((entry['operation'],entry['http_status'],entry['outcome']),('upload',200,'success'))
            self.assertTrue(entry['started_at'] and entry['finished_at'])
        with db.cursor() as verify:
            row=api.Environment(verify,SUPERUSER_ID,{})['meli.optimization.image.publication'].browse(publication_id)
            self.assertEqual(row.progress['phase'],'ready')
            self.assertEqual(row.progress['uploaded'],['111-CBT123_012026'])

    def test_user_product_publication_end_to_end_with_simulated_platform(self):
        from odoo import api, SUPERUSER_ID, sql_db
        db=sql_db.db_connect(self.env.cr.dbname)
        png=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC')
        digest=hashlib.sha256(png).hexdigest()
        with db.cursor() as setup:
            env=api.Environment(setup,SUPERUSER_ID,{})
            ui=env['meli.optimization.case']
            detail=ui.workbench_create({'shop':'Test','item_id':'MLM123','title':'Test'})
            case=ui.browse(detail['id'])
            artifact=env['meli.optimization.artifact'].create({'case_id':case.id,'data':base64.b64encode(png),'digest':digest,'mime_type':'image/png'})
            plan_payload={'operation':'garment_swap','case_id':case.id,'snapshot_id':detail['snapshot']['id'],
                          'source_artifact_ids':[str(artifact.id)],'target_artifact_ids':[str(artifact.id)],'selected_indices':[0]}
            plan=env['meli.optimization.artifact'].create({'case_id':case.id,'payload':plan_payload,'digest':canonical_hash(plan_payload)})
            task=env['meli.optimization.task'].create({'case_id':case.id,'snapshot_id':detail['snapshot']['id'],'task_type':'image.generate',
                 'payload':{'schema_version':'1','source_artifact_ids':[str(artifact.id)],'target_artifact_id':str(artifact.id),'generation_plan_id':str(plan.id)}})
            image={'image_id':'generated','order':0,'role':'front','artifact_id':str(artifact.id),'source':'fixture','evidence_ids':['e'],
                   'mime_type':'image/png','width':1,'height':1,'sha256':digest}
            result={'schema_version':'1','request_id':'fixture','evidence':[{'id':'e','source':'fixture','observed_at':'2026-11-15T00:00:00Z'}],
                    'image':image,'visual_qc':{'status':'passed','candidate_sha256':digest,'report':{'decision':'accept'}}}
            claim=task.claim(['image.generate']);task.complete(claim['lease_token'],claim['lease_epoch'],'fixture-published',result)
            proposal=ui.workbench_image_plan_propose(case.id,plan.id,[task.id]);ui.workbench_confirm(case.id,proposal['id'],proposal['digest'])
            case_id=case.id; company_id=case.company_id.id
            setup.commit()
        fake_shop=SimpleNamespace(id=1,name='Test',site='MLM',seller_id='11',marketplace_seller_id='22',logistic_type='remote',company_id=self.env['res.company'].browse(company_id),_token=lambda:'fixture')
        responses={'/users/me':{'id':11},'/marketplace/users/11':{'user_id':11,'marketplaces':[{'user_id':22,'site_id':'MLM','logistic_type':'remote'}]},
          '/marketplace/items/MLM123':{'id':'MLM123','site_id':'MLM','seller_id':22,'cbt_item_id':'CBT456','user_product_id':'MLMU999','tags':['user_product_listing']},
          '/marketplace/items/CBT456':{'id':'CBT456','site_id':'CBT','seller_id':11,'category_id':'CBT321','marketplace_items':[{'item_id':'MLM123','site_id':'MLM','user_id':22,'logistic_type':'remote','parent_id':'CBT456','parent_user_id':11,'user_product_id':'MLMU999','siteless_user_product_id':'U999'}]},
          '/categories/CBT321':{'id':'CBT321','settings':{'max_pictures_per_item':12}},
          '/user-products/U999':{'id':'U999','user_id':11,'pictures':[{'id':'111-CBT123_012026'}]}}
        calls=[]
        def send(method,path,**kwargs):
            calls.append((method,path))
            if method == 'POST': data={'id':'222-CBT123_012026'}
            else:
                responses['/user-products/U999']['pictures']=[{'id':'222-CBT123_012026'}]
                data={'success':True}
            return SimpleNamespace(status=200,json=lambda:data,close=lambda:None)
        with patch.object(type(self.ui),'_gallery_shop',return_value=fake_shop), patch.object(type(self.ui),'_image_publish_read',side_effect=lambda shop,path:responses[path]), patch('odoo.addons.meli_optimization.models.image_publish.transport.send',side_effect=send):
            with db.cursor() as cr:
                ui=api.Environment(cr,SUPERUSER_ID,{})['meli.optimization.case']
                preview=ui.workbench_image_publish_preview(case_id,proposal['id'],proposal['digest'])
                job=ui.workbench_image_publish_start(case_id,proposal['id'],proposal['digest'],preview['digest']);cr.commit()
            for expected in ('upload','update'):
                self.ui._image_publish_read.reset_mock()
                with db.cursor() as cr:
                    ui=api.Environment(cr,SUPERUSER_ID,{})['meli.optimization.case'];step=ui.workbench_image_publish_reserve(case_id,job['id']);cr.commit()
                self.assertEqual(step['operation'],expected)
                with db.cursor() as cr:
                    ui=api.Environment(cr,SUPERUSER_ID,{})['meli.optimization.case'];result=ui.workbench_image_publish_dispatch(case_id,job['id'],step['nonce']);cr.commit()
                paths = [call.args[1] for call in self.ui._image_publish_read.call_args_list]
                if expected == 'upload':
                    self.assertEqual(paths, [])
                else:
                    self.assertEqual(paths.count('/users/me'), 1)
                    self.assertEqual(paths.count('/user-products/U999'), 2)
            self.assertEqual(result['state'],'published')
            self.assertEqual(calls,[('POST','/pictures/items/upload'),('PUT','/global/user-products/U999')])
            with db.cursor() as cr:
                ui=api.Environment(cr,SUPERUSER_ID,{})['meli.optimization.case']
                with self.assertRaises(ValidationError):ui.workbench_image_publish_dispatch(case_id,job['id'],step['nonce'])
            responses['/marketplace/items/MLM123']['tags']=[]
            responses['/marketplace/items/CBT456']['variations']=[]
            responses['/marketplace/items/CBT456']['pictures']=[{'id':'111-CBT123_012026'}]
            def legacy_send(method,path,**kwargs):
                calls.append((method,path))
                if path == '/pictures/items/upload': data={'id':'333-CBT123_012026'}
                elif path == '/items/CBT456/pictures':
                    responses['/marketplace/items/CBT456']['pictures'].append({'id':'333-CBT123_012026'});data={'id':'333-CBT123_012026'}
                else:
                    responses['/marketplace/items/CBT456']['pictures']=[{'id':'333-CBT123_012026'}];data={'success':True}
                return SimpleNamespace(status=200,json=lambda:data,close=lambda:None)
            with patch('odoo.addons.meli_optimization.models.image_publish.transport.send',side_effect=legacy_send):
                with db.cursor() as cr:
                    ui=api.Environment(cr,SUPERUSER_ID,{})['meli.optimization.case']
                    preview=ui.workbench_image_publish_preview(case_id,proposal['id'],proposal['digest'])
                    job=ui.workbench_image_publish_start(case_id,proposal['id'],proposal['digest'],preview['digest']);cr.commit()
                for expected in ('upload','link','update'):
                    with db.cursor() as cr:
                        ui=api.Environment(cr,SUPERUSER_ID,{})['meli.optimization.case'];step=ui.workbench_image_publish_reserve(case_id,job['id']);cr.commit()
                    self.assertEqual(step['operation'],expected)
                    with db.cursor() as cr:
                        ui=api.Environment(cr,SUPERUSER_ID,{})['meli.optimization.case'];result=ui.workbench_image_publish_dispatch(case_id,job['id'],step['nonce']);cr.commit()
                self.assertEqual(result['state'],'published')
                self.assertEqual(calls[-3:],[('POST','/pictures/items/upload'),('POST','/items/CBT456/pictures'),('PUT','/global/items/CBT456')])

    def collection(self):
        return self.ui.workbench_collection_create({'name': 'Test only dress research',
            'source_url': 'https://example.test/source', 'garment': 'test dress', 'site_id': 'MLM'})

    def create_started_collection(self, ui=None):
        if ui is None:
            ui = self.ui
        detail = ui.workbench_collection_create({
            'garment': 'test dress', 'source_sku': 'TEST-SKU', 'platform': 'mercado-libre-mx',
            'image_data': 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC',
            'image_mime': 'image/png', 'min_sold': 0, 'min_reviews': 0, 'min_rating': 0, 'result_limit': 3,
        })
        self.start_collection(detail, ui)
        return detail

    def start_collection(self, detail, ui=None):
        if ui is None:
            ui = self.ui
        tasks = ui.env['meli.optimization.task']
        self.assertFalse(tasks.search([('case_id', '=', detail['id'])]))
        started = ui.workbench_collection_start(detail['id'], detail['snapshot']['id'], detail['revision'])
        self.assertEqual((started['stage'], started['state']), ('product.facts', 'queued'))

    def test_collection_config_is_bound_to_snapshot(self):
        image = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        config = {'platform':'shein-us', 'min_sold':500, 'min_reviews':50, 'min_rating':4.1, 'result_limit':15}
        detail = self.ui.workbench_collection_create({'garment':'test dress', 'source_sku':'MLM123', 'image_data':image, 'image_mime':'image/png', **config})
        self.start_collection(detail)
        snapshot = detail['snapshot']['payload']
        self.assertEqual(snapshot['collection_config'], config)
        self.assertEqual(snapshot['source_sku'], 'MLM123')
        self.assertEqual(len(snapshot['source_image_artifact_ids']), 1)
        tasks = self.env['meli.optimization.task'].search([('case_id','=',detail['id'])])
        self.assertEqual(tasks.mapped('task_type'), ['product.facts'])
        self.assertEqual(tasks.snapshot_id.id, detail['snapshot']['id'])
        row = next(x for x in self.ui.workbench_collections() if x['id'] == detail['id'])
        self.assertEqual(row['company_id'], self.env.company.id)
        self.assertEqual(row['company_name'], self.env.company.name)

    def test_card_only_candidate_thresholds(self):
        from ..models.library import _validate_card_candidate
        for platform, metric, passing, failing in [
                ('shein-us', 'reviews_display', '20+', '19'),
                ('mercado-libre-mx', 'rating', 4.1, 4.0)]:
            config = dict(platform=platform, min_sold=50, min_reviews=20, min_rating=4.1)
            candidate = dict(platform=platform, sales_tier='threshold_met', sold_lower_bound=50)
            _validate_card_candidate(dict(candidate, **{metric: passing}), config)
            for changed in ({metric: failing}, {metric: None}, {metric: passing, 'sold_lower_bound': 49}):
                with self.assertRaises(ValidationError):
                    _validate_card_candidate(dict(candidate, **changed), config)

    def test_card_only_acceptance_and_rollout(self):
        params = self.env['ir.config_parameter'].sudo()
        key = 'meli_optimization.card_only_collection'
        params.set_param(key, '0')
        values = dict(source_sku='SKU', min_sold=50, result_limit=5, image_mime='image/png',
                      image_data='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC')
        for platform, required in [('shein-us', {'min_reviews': 20}), ('mercado-libre-mx', {'min_rating': 4.1})]:
            optional = self.ui.workbench_collection_create(dict(values, platform=platform, card_only_acceptance=True))
            self.assertTrue(optional['snapshot']['payload']['collection_config']['homepage_rounds'])
            pilot = self.ui.workbench_collection_create(dict(values, platform=platform, card_only_acceptance=True, **required))
            payload = pilot['snapshot']['payload']
            self.assertTrue(payload['card_only_acceptance'])
            self.assertEqual([payload[k] for k in ('collection_mode','search_mode','detail_mode')],
                             ['card-only-v1','continuous-v1','card-only-v1'])
            self.assertEqual(payload['collection_config']['min_rating' if platform == 'shein-us' else 'min_reviews'], 0)
            normal = dict(values, platform=platform, min_rating=4.1, min_reviews=20)
            before = self.ui.workbench_collection_create(normal)['snapshot']['payload']
            self.assertNotEqual(before.get('collection_mode'), 'card-only-v1')
            params.set_param(key, '1')
            after = self.ui.workbench_collection_create(normal)['snapshot']['payload']
            self.assertEqual(after['collection_mode'], 'card-only-v1')
            self.assertFalse(after['card_only_acceptance'])
            params.set_param(key, '0')

    def test_homepage_rounds_normal_entry(self):
        self.env['ir.config_parameter'].sudo().set_param('meli_optimization.homepage_rounds', '1')
        from ..models.library import _validate_card_candidate
        for platform in ('shein-us', 'mercado-libre-mx'):
            detail = self.ui.workbench_collection_create(dict(platform=platform, source_sku='SKU',
                min_sold=100, result_limit=10, image_mime='image/png',
                image_data='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'))
            payload = detail['snapshot']['payload']
            self.assertEqual(payload['collection_mode'], 'card-only-v1')
            config = payload['collection_config']
            self.assertTrue(config['homepage_rounds'])
            self.assertIs(config['full_homepage'], True)
            self.assertNotIn('visual_limit', config)
            candidate = dict(platform=platform, sold_lower_bound=100, sales_tier='threshold_met')
            _validate_card_candidate(candidate, config)
            with self.assertRaises(ValidationError):
                _validate_card_candidate(dict(candidate, sold_lower_bound=99), config)
            self.start_collection(detail)

    def test_full_collection_rollout_is_bound_only_to_new_shein_snapshots(self):
        params = self.env['ir.config_parameter'].sudo()
        key = 'meli_optimization.shein_codex_collection'
        values = dict(source_sku='SKU', platform='shein-us', min_sold=500, min_reviews=20,
                      min_rating=4.1, result_limit=5, image_mime='image/png',
                      image_data='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC')
        params.set_param(key, '1')
        term_key = 'meli_optimization.shein_continuous_search'
        params.set_param(term_key, '0')
        previous = self.ui.workbench_collection_create(values)['snapshot']
        params.set_param(term_key, '1')
        pilot = self.ui.workbench_collection_create(values)['snapshot']
        self.assertEqual(pilot['payload']['search_mode'], 'continuous-v1')
        self.assertNotIn('search_mode', self.env['meli.optimization.snapshot'].browse(previous['id']).payload)
        self.assertEqual(pilot['payload']['collection_mode'], 'shein-codex-v1')
        self.assertEqual(pilot['payload']['detail_mode'], 'codex-v1')
        self.assertEqual(pilot['payload']['collection_config']['visual_limit'], 15)
        other = self.ui.workbench_collection_create(dict(values, platform='mercado-libre-mx'))['snapshot']
        self.assertNotIn('collection_mode', other['payload'])
        params.set_param(key, '0')
        latest = self.ui.workbench_collection_create(values)['snapshot']
        self.assertNotIn('collection_mode', latest['payload'])
        self.assertEqual(self.env['meli.optimization.snapshot'].browse(pilot['id']).payload['collection_mode'], 'shein-codex-v1')

    def test_collection_without_garment_description_can_start(self):
        image = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        values = {'source_sku':'MLM123', 'image_data':image, 'image_mime':'image/png', 'platform':'mercado-libre-mx',
                  'min_sold':500, 'min_reviews':50, 'min_rating':4.1, 'result_limit':15}
        detail = self.ui.workbench_collection_create(values)
        self.assertEqual(detail['name'], 'MLM123')
        self.assertNotIn('garment', detail['snapshot']['payload'])
        self.start_collection(detail)

    def test_new_mercado_collection_uses_visual_v2_and_selected_sales(self):
        image = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        detail=self.ui.workbench_collection_create({'source_sku':'MLM123','image_data':image,'image_mime':'image/png',
            'platform':'mercado-libre-mx','min_sold':800,'min_reviews':50,'min_rating':4.1,'result_limit':15})
        config=detail['snapshot']['payload']['collection_config']
        self.assertEqual(config['strategy'],'card-home-v4')
        self.assertEqual(config['min_sold'],800)
        self.assertEqual((config['initial_query_count'],config['max_expansion_queries'],config['max_pages_per_query'],config['sales_known_target'],config['top_per_query'],config['visual_limit']),(3,6,1,30,30,15))
        self.start_collection(detail)

    def test_collection_source_search_copy_and_idempotency(self):
        image='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        product=self.ui.workbench_create({'shop':'Test','item_id':'MLM123','title':'Source product'})
        artifact=self.env['meli.optimization.artifact'].create({'case_id':product['id'],'data':image,'mime_type':'image/png',
            'digest':hashlib.sha256(base64.b64decode(image)).hexdigest()})
        self.env['meli.optimization.snapshot'].create({'case_id':product['id'],'payload':{'item_id':'MLM123','title':'Source product','source_image_artifact_ids':[str(artifact.id)]}})
        matches=self.ui.workbench_collection_source_search('MLM123',0)
        row=matches['rows'][0]; self.assertEqual(row['case_id'],product['id'])
        self.assertFalse(self.ui.workbench_collection_source_search('MLM12',0)['rows'])
        values={'source_mode':'existing','source_case_id':row['case_id'],'source_snapshot_id':row['snapshot_id'],
                'source_revision':row['revision'],'source_artifact_id':artifact.id,'source_sku':'MLM123',
                'platform':'mercado-libre-mx','min_sold':500,'min_reviews':50,'min_rating':4.1,'result_limit':15}
        source_shops = self.env['meli.independent.store'].create([dict(name='Source', site='MLM', state='connected',
            seller_id=str(i), marketplace_seller_id=str(i+10)) for i in (701,702)])
        self.ui.browse(product['id'])._set({'shop_id':source_shops[0].id})
        other = self.ui.with_context(optimization_scope_v2=True, meli_store_selection=source_shops[1].id)
        first=other.workbench_collection_create_request('a'*32,values)
        again=self.ui.workbench_collection_create_request('a'*32,values)
        self.assertEqual(first['id'],again['id'])
        snap=first['snapshot']['payload'];copy=self.env['meli.optimization.artifact'].browse(int(snap['source_image_artifact_ids'][0]))
        self.assertNotEqual(copy.id,artifact.id);self.assertEqual(copy.digest,artifact.digest);self.assertEqual(copy.case_id.id,first['id'])
        self.assertEqual(snap['source_provenance']['snapshot_id'],row['snapshot_id'])
        self.start_collection(first)
        with self.assertRaises(ValidationError): self.ui.workbench_collection_create_request('c'*32,dict(values,source_artifact_id=artifact.id+1000000))
        with self.assertRaises(ValidationError): self.ui.workbench_collection_create_request('d'*32,dict(values,source_sku='OTHER'))
        self.env['meli.optimization.snapshot'].create({'case_id':product['id'],'payload':{'item_id':'MLM123'}})
        with self.assertRaises(ValidationError): self.ui.workbench_collection_create_request('b'*32,values)
        with self.assertRaises(ValidationError): self.ui.workbench_collection_create_request('a'*32,dict(values,result_limit=3))

    def test_collection_source_search_excludes_other_companies(self):
        company=self.env['res.company'].create({'name':'Other source company'})
        other=self.ui.with_context(allowed_company_ids=[company.id,self.env.company.id]).with_company(company)
        other.workbench_create({'shop':'Other','item_id':'MLM555888','title':'Other company product'})
        result=self.ui.with_context(allowed_company_ids=[self.env.company.id,company.id]).workbench_collection_source_search('MLM555888',0)
        self.assertEqual(result['total'],0)

    def test_collection_config_requires_valid_source_and_thresholds(self):
        image = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        values = {'garment':'dress', 'source_sku':'SKU', 'image_data':image, 'image_mime':'image/png', 'platform':'mercado-libre-mx', 'min_sold':500, 'min_reviews':50, 'min_rating':4.1, 'result_limit':15}
        for bad in ({'source_sku':''}, {'image_data':''}, {'platform':'other'}, {'min_sold':-1}, {'min_reviews':True}, {'min_rating':float('nan')}, {'min_rating':5.1}, {'result_limit':0}, {'min_sold':'500'}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                self.ui.workbench_collection_create(dict(values, **bad))

    def test_collection_accepts_platform_links_and_large_limit(self):
        image = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        values = {'garment':'dress', 'source_sku':'SKU', 'image_data':image, 'image_mime':'image/png', 'platform':'[SHEIN](https://us.shein.com/item)', 'min_sold':0, 'min_reviews':0, 'min_rating':0, 'result_limit':1000001}
        detail = self.ui.workbench_collection_create(values)
        self.assertEqual(detail['snapshot']['payload']['collection_config']['platform'], 'shein-us')
        self.assertEqual(detail['snapshot']['payload']['collection_config']['result_limit'],1000001)
        with self.assertRaises(ValidationError):
            self.ui.workbench_collection_create(dict(values,platform='https://shein.com.example.test/'))

    def test_collection_auto_research_is_idempotent_and_waits_for_empty_keywords(self):
        image = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        detail=self.ui.workbench_collection_create({'garment':'dress','source_sku':'SKU','image_data':image,'image_mime':'image/png','platform':'mercado-libre-mx','min_sold':0,'min_reviews':0,'min_rating':0,'result_limit':3})
        self.start_collection(detail)
        case=self.ui.browse(detail['id']); tasks=self.env['meli.optimization.task']; facts=tasks.search([('case_id','=',case.id),('task_type','=','product.facts')])
        evidence=[{'id':'e','source':'snapshot','observed_at':'2026-11-15T00:00:00Z'}]
        claim=facts.claim(['product.facts']); result={'schema_version':'1','evidence':evidence,'facts':[{'name':'garment','value':'dress','evidence_ids':['e']}],'uncertainties':[]}
        facts.complete(claim['lease_token'],claim['lease_epoch'],'facts',result)
        keywords=tasks.search([('case_id','=',case.id),('task_type','=','research.keywords')]); self.assertEqual(len(keywords),1)
        claim=keywords.claim(['research.keywords']); result={'schema_version':'1','evidence':evidence,'status':'complete','keywords':[{'text':'vestido','evidence_ids':['e']}]}
        keywords.complete(claim['lease_token'],claim['lease_epoch'],'keywords',result)
        research=tasks.search([('case_id','=',case.id),('task_type','=','research.bestseller')]); self.assertEqual(len(research),1)
        self.assertEqual(research.snapshot_id.id,detail['snapshot']['id'])
        self.assertEqual(research.payload['site_id'],'MLM')
        keywords._attempt_derived(); self.assertEqual(len(tasks.search([('case_id','=',case.id),('task_type','=','research.bestseller')])),1)

    def test_collection_empty_keywords_does_not_create_research(self):
        image = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        d=self.ui.workbench_collection_create({'garment':'dress','source_sku':'SKU','image_data':image,'image_mime':'image/png','platform':'mercado-libre-mx','min_sold':0,'min_reviews':0,'min_rating':0,'result_limit':3})
        self.start_collection(d)
        tasks=self.env['meli.optimization.task']; facts=tasks.search([('case_id','=',d['id']),('task_type','=','product.facts')]); evidence=[{'id':'e','source':'snapshot','observed_at':'2026-11-15T00:00:00Z'}]
        claim=facts.claim(['product.facts']); facts.complete(claim['lease_token'],claim['lease_epoch'],'facts',{'schema_version':'1','evidence':evidence,'facts':[{'name':'garment','value':'dress','evidence_ids':['e']}],'uncertainties':[]})
        keywords=tasks.search([('case_id','=',d['id']),('task_type','=','research.keywords')]); claim=keywords.claim(['research.keywords'])
        keywords.complete(claim['lease_token'],claim['lease_epoch'],'keywords',{'schema_version':'1','evidence':evidence,'status':'empty','keywords':[],'reason':'no evidence'})
        self.assertFalse(tasks.search([('case_id','=',d['id']),('task_type','=','research.bestseller')]))

    def test_research_candidates_import_verified_images_and_idempotency(self):
        image='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        d=self.ui.workbench_collection_create({'garment':'dress','source_sku':'SKU','image_data':image,'image_mime':'image/png','platform':'mercado-libre-mx','min_sold':200,'min_reviews':1,'min_rating':4,'result_limit':3})
        self.start_collection(d)
        tasks=self.env['meli.optimization.task']; evidence=[{'id':'e','source':'snapshot','observed_at':'2026-11-15T00:00:00Z'}]
        facts=tasks.search([('case_id','=',d['id']),('task_type','=','product.facts')]); c=facts.claim(['product.facts'])
        facts.complete(c['lease_token'],c['lease_epoch'],'facts',{'schema_version':'1','evidence':evidence,'facts':[{'name':'garment','value':'dress','evidence_ids':['e']}],'uncertainties':[]})
        keywords=tasks.search([('case_id','=',d['id']),('task_type','=','research.keywords')]); c=keywords.claim(['research.keywords'])
        keywords.complete(c['lease_token'],c['lease_epoch'],'keywords',{'schema_version':'1','evidence':evidence,'status':'complete','keywords':[{'text':'dress','evidence_ids':['e']}]})
        task=tasks.search([('case_id','=',d['id']),('task_type','=','research.bestseller')]); aid=self.ui.workbench_upload_garment(d['id'],image,'image/png'); art=self.env['meli.optimization.artifact'].browse(aid)
        candidate={'platform':'mercado-libre-mx','item_id':'MLM1','url':'https://mercadolibre.com.mx/item','raw_url':'https://mercadolibre.com.mx/item','query':'dress','selection_reason':'similar','observed_at':'2026-11-15T00:00:00Z','sold_lower_bound':200,'sold_upper_bound':None,'review_count':None,'position':1,'sold_display':'200','sales_tier':'threshold_met','image_url':'https://example.test/image.png','visual_category':'dress','is_ad':False,'rating':None,'evidence_ids':['e']}
        img={'artifact_id':str(aid),'image_id':'candidate','order':0,'role':'reference','source':'https://example.test/image.png','mime_type':'image/png','sha256':art.digest,'width':1,'height':1,'evidence_ids':['e']}
        candidate['gallery_image_urls']=['https://example.test/image.png','https://example.test/second.png']
        result={'schema_version':'1','evidence':evidence,'status':'complete','candidates':[candidate]}; c=task.claim(['research.bestseller']); task.complete(c['lease_token'],c['lease_epoch'],'research',result)
        self.assertFalse(self.env['meli.optimization.library'].search([('task_id','=',task.id)]))
        self.assertEqual(task.status_detail['code'],'research_images_pending')
        key='mercado-libre-mx:MLM1'
        bad=dict(img,source='http://example.test/image.png')
        self.assertEqual(self.ui.workbench_library_research_import(d['id'],task.id,{key:bad})['pending'],[key])
        bad=dict(img,source='https://example.test/unrelated.png')
        self.assertEqual(self.ui.workbench_library_research_import(d['id'],task.id,{key:bad})['pending'],[key])
        self.assertFalse(self.env['meli.optimization.library'].search([('task_id','=',task.id)]))
        # Historical collector assigned the product id to every image. Import
        # must preserve the original evidence while assigning unique gallery ids.
        legacy_first=dict(img,image_id='MLM1')
        second=dict(legacy_first,order=1,source='https://example.test/second.png')
        self.ui.workbench_library_research_import(d['id'],task.id,{key:[legacy_first,second]})
        self.ui.workbench_library_research_import(d['id'],task.id,{key:[legacy_first,second]})
        libs=self.env['meli.optimization.library'].search([('task_id','=',task.id)]); self.assertEqual(len(libs),1)
        self.assertEqual([i['source'] for i in libs.payload['images']],candidate['gallery_image_urls'])
        self.assertEqual(len({i['image_id'] for i in libs.payload['images']}), 2)
        first=self.ui.workbench_library_recollect(libs.id)
        again=self.ui.workbench_library_recollect(libs.id)
        self.assertEqual(first['task_id'],again['task_id'])
        self.assertFalse(first['reused']); self.assertTrue(again['reused'])
        followup=tasks.browse(first['task_id'])
        self.assertEqual(followup.payload['selected_variant']['product_url'],candidate['url'])
        self.assertEqual(task.result['candidates'][0],candidate)
        claim=followup.claim(['gallery.collect'])
        gallery={'schema_version':'1','evidence':evidence,'reference_item_id':candidate['item_id'],
                 'selected_variant':followup.payload['selected_variant'],'observed_at':candidate['observed_at'],
                 'gallery_manifest_hash':'a'*64,'completeness_status':'complete','images':[img,second]}
        followup.complete(claim['lease_token'],claim['lease_epoch'],'gallery-version',gallery)
        visible=self.ui.workbench_library()['rows']
        versions=[r for r in visible if r['payload'].get('selected_variant',{}).get('library_id')==str(libs.id)]
        self.assertEqual(len(versions),1)
        self.assertNotIn(libs.id,[r['id'] for r in visible])
        self.assertEqual(len(versions[0]['payload']['images']),2)
        self.assertTrue(libs.exists())

    def test_card_v3_supplemental_candidate_is_separately_imported(self, plus_hundred=False):
        image='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        d=self.ui.workbench_collection_create({'garment':'dress','source_sku':'SKU','image_data':image,'image_mime':'image/png','platform':'mercado-libre-mx','min_sold':500,'min_reviews':0,'min_rating':0,'result_limit':3})
        self.start_collection(d)
        tasks=self.env['meli.optimization.task'];evidence=[{'id':'e','source':'snapshot','observed_at':'2026-11-15T00:00:00Z'}]
        facts=tasks.search([('case_id','=',d['id']),('task_type','=','product.facts')]);c=facts.claim(['product.facts'])
        facts.complete(c['lease_token'],c['lease_epoch'],'facts',{'schema_version':'1','evidence':evidence,'facts':[{'name':'garment','value':'dress','evidence_ids':['e']}],'uncertainties':[]})
        keywords=tasks.search([('case_id','=',d['id']),('task_type','=','research.keywords')]);c=keywords.claim(['research.keywords'])
        keywords.complete(c['lease_token'],c['lease_epoch'],'keywords',{'schema_version':'1','evidence':evidence,'status':'complete','keywords':[{'text':'dress','evidence_ids':['e']}]})
        task=tasks.search([('case_id','=',d['id']),('task_type','=','research.bestseller')]);aid=self.ui.workbench_upload_garment(d['id'],image,'image/png');art=self.env['meli.optimization.artifact'].browse(aid)
        candidate={'platform':'mercado-libre-mx','item_id':'MLM2','url':'https://mercadolibre.com.mx/item','raw_url':'https://mercadolibre.com.mx/item','query':'dress','selection_reason':'similar','observed_at':'2026-11-15T00:00:00Z','sold_lower_bound':150,'sold_upper_bound':None,'review_count':None,'position':1,'sold_display':'+150 vendidos','sales_tier':'supplemental','image_url':'https://example.test/image.png','visual_category':'dress','is_ad':False,'rating':None,'evidence_ids':['e']}
        if plus_hundred:candidate.update(sold_lower_bound=100,sold_display='+100 vendidos')
        img={'artifact_id':str(aid),'image_id':'candidate','order':0,'role':'reference','source':'https://example.test/image.png','mime_type':'image/png','sha256':art.digest,'width':1,'height':1,'evidence_ids':['e']}
        result={'schema_version':'1','evidence':evidence,'status':'empty','reason':'search_plan_exhausted','candidates':[],'supplemental_candidates':[candidate]}
        c=task.claim(['research.bestseller']);task.complete(c['lease_token'],c['lease_epoch'],'research',result)
        imported=self.ui.workbench_library_research_import(d['id'],task.id,{'mercado-libre-mx:MLM2':img})
        self.assertEqual(imported['pending'],[]);self.assertEqual(len(imported['library_ids']),1)
        entry=self.env['meli.optimization.library'].browse(imported['library_ids'][0]);self.assertEqual(entry.payload['research_candidate']['sales_tier'],'supplemental')

    def test_home_plus_hundred_supplemental_candidate_is_imported(self):
        self.test_card_v3_supplemental_candidate_is_separately_imported(plus_hundred=True)

    def test_missing_sales_cannot_pass_zero_threshold(self):
        image='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        d=self.ui.workbench_collection_create({'garment':'dress','source_sku':'SKU','image_data':image,'image_mime':'image/png','platform':'mercado-libre-mx','min_sold':0,'min_reviews':1,'min_rating':4,'result_limit':3})
        self.start_collection(d)
        tasks=self.env['meli.optimization.task']; evidence=[{'id':'e','source':'snapshot','observed_at':'2026-11-15T00:00:00Z'}]
        facts=tasks.search([('case_id','=',d['id']),('task_type','=','product.facts')]); c=facts.claim(['product.facts'])
        facts.complete(c['lease_token'],c['lease_epoch'],'facts',{'schema_version':'1','evidence':evidence,'facts':[{'name':'garment','value':'dress','evidence_ids':['e']}],'uncertainties':[]})
        keywords=tasks.search([('case_id','=',d['id']),('task_type','=','research.keywords')]); c=keywords.claim(['research.keywords'])
        keywords.complete(c['lease_token'],c['lease_epoch'],'keywords',{'schema_version':'1','evidence':evidence,'status':'complete','keywords':[{'text':'dress','evidence_ids':['e']}]})
        task=tasks.search([('case_id','=',d['id']),('task_type','=','research.bestseller')]); aid=self.ui.workbench_upload_garment(d['id'],image,'image/png'); art=self.env['meli.optimization.artifact'].browse(aid)
        candidate={'platform':'mercado-libre-mx','item_id':'MLM1','url':'https://mercadolibre.com.mx/item','raw_url':'https://mercadolibre.com.mx/item','query':'dress','selection_reason':'similar','observed_at':'2026-11-15T00:00:00Z','sold_lower_bound':None,'sold_upper_bound':None,'review_count':None,'position':1,'sold_display':'2','image_url':'https://example.test/image.png','visual_category':'dress','is_ad':False,'rating':None,'evidence_ids':['e']}
        img={'artifact_id':str(aid),'image_id':'candidate','order':0,'role':'reference','source':'https://example.test/image.png','mime_type':'image/png','sha256':art.digest,'width':1,'height':1,'evidence_ids':['e']}
        result={'schema_version':'1','evidence':evidence,'status':'complete','candidates':[candidate]}; c=task.claim(['research.bestseller']); task.complete(c['lease_token'],c['lease_epoch'],'research',result)
        key='mercado-libre-mx:MLM1'
        self.assertEqual(self.ui.workbench_library_research_import(d['id'],task.id,{key:img})['pending'],[key])
        self.assertFalse(self.env['meli.optimization.library'].search([('task_id','=',task.id)]))

    def test_shein_import_accepts_review_lower_bound(self):
        image='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        d=self.ui.workbench_collection_create({'garment':'dress','source_sku':'SKU','image_data':image,'image_mime':'image/png','platform':'shein-us','min_sold':2,'min_reviews':50,'min_rating':4,'result_limit':3})
        self.start_collection(d)
        tasks=self.env['meli.optimization.task']; evidence=[{'id':'e','source':'snapshot','observed_at':'2026-11-15T00:00:00Z'}]
        facts=tasks.search([('case_id','=',d['id']),('task_type','=','product.facts')]); c=facts.claim(['product.facts'])
        facts.complete(c['lease_token'],c['lease_epoch'],'facts',{'schema_version':'1','evidence':evidence,'facts':[{'name':'garment','value':'dress','evidence_ids':['e']}],'uncertainties':[]})
        keywords=tasks.search([('case_id','=',d['id']),('task_type','=','research.keywords')]); c=keywords.claim(['research.keywords'])
        keywords.complete(c['lease_token'],c['lease_epoch'],'keywords',{'schema_version':'1','evidence':evidence,'status':'complete','keywords':[{'text':'dress','evidence_ids':['e']}]})
        task=tasks.search([('case_id','=',d['id']),('task_type','=','research.bestseller')]); aid=self.ui.workbench_upload_garment(d['id'],image,'image/png'); art=self.env['meli.optimization.artifact'].browse(aid)
        candidate={'platform':'shein-us','item_id':'MLM1','url':'https://mercadolibre.com.mx/item','raw_url':'https://mercadolibre.com.mx/item','query':'dress','selection_reason':'similar','observed_at':'2026-11-15T00:00:00Z','sold_lower_bound':None,'sold_upper_bound':None,'review_count':None,'reviews_display':'50+','position':1,'sold_display':'2','image_url':'https://example.test/image.png','visual_category':'dress','is_ad':False,'rating':4.5,'evidence_ids':['e']}
        img={'artifact_id':str(aid),'image_id':'candidate','order':0,'role':'reference','source':'https://example.test/image.png','mime_type':'image/png','sha256':art.digest,'width':1,'height':1,'evidence_ids':['e']}
        result={'schema_version':'1','evidence':evidence,'status':'complete','candidates':[candidate]}; c=task.claim(['research.bestseller']); task.complete(c['lease_token'],c['lease_epoch'],'research',result)
        self.assertFalse(self.env['meli.optimization.library'].search([('task_id','=',task.id)]))
        self.assertEqual(task.status_detail['code'],'research_images_pending')
        key='shein-us:MLM1'
        bad=dict(img,sha256='0'*64)
        self.assertEqual(self.ui.workbench_library_research_import(d['id'],task.id,{key:bad})['pending'],[key])
        self.assertFalse(self.env['meli.optimization.library'].search([('task_id','=',task.id)]))
        self.ui.workbench_library_research_import(d['id'],task.id,{key:img})
        self.ui.workbench_library_research_import(d['id'],task.id,{key:img})
        libs=self.env['meli.optimization.library'].search([('task_id','=',task.id)]); self.assertEqual(len(libs),1)
        self.assertEqual(libs.payload['images'][0]['sha256'],art.digest)

    def test_missing_shein_metrics_cannot_pass_zero_threshold(self):
        image='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        d=self.ui.workbench_collection_create({'garment':'dress','source_sku':'SKU','image_data':image,'image_mime':'image/png','platform':'shein-us','min_sold':2,'min_reviews':0,'min_rating':0,'result_limit':3})
        self.start_collection(d)
        tasks=self.env['meli.optimization.task']; evidence=[{'id':'e','source':'snapshot','observed_at':'2026-11-15T00:00:00Z'}]
        facts=tasks.search([('case_id','=',d['id']),('task_type','=','product.facts')]); c=facts.claim(['product.facts'])
        facts.complete(c['lease_token'],c['lease_epoch'],'facts',{'schema_version':'1','evidence':evidence,'facts':[{'name':'garment','value':'dress','evidence_ids':['e']}],'uncertainties':[]})
        keywords=tasks.search([('case_id','=',d['id']),('task_type','=','research.keywords')]); c=keywords.claim(['research.keywords'])
        keywords.complete(c['lease_token'],c['lease_epoch'],'keywords',{'schema_version':'1','evidence':evidence,'status':'complete','keywords':[{'text':'dress','evidence_ids':['e']}]})
        task=tasks.search([('case_id','=',d['id']),('task_type','=','research.bestseller')]); aid=self.ui.workbench_upload_garment(d['id'],image,'image/png'); art=self.env['meli.optimization.artifact'].browse(aid)
        candidate={'platform':'shein-us','item_id':'MLM1','url':'https://mercadolibre.com.mx/item','raw_url':'https://mercadolibre.com.mx/item','query':'dress','selection_reason':'similar','observed_at':'2026-11-15T00:00:00Z','sold_lower_bound':None,'sold_upper_bound':None,'review_count':None,'reviews_display':None,'position':1,'sold_display':'2','image_url':'https://example.test/image.png','visual_category':'dress','is_ad':False,'rating':None,'evidence_ids':['e']}
        img={'artifact_id':str(aid),'image_id':'candidate','order':0,'role':'reference','source':'https://example.test/image.png','mime_type':'image/png','sha256':art.digest,'width':1,'height':1,'evidence_ids':['e']}
        result={'schema_version':'1','evidence':evidence,'status':'complete','candidates':[candidate]}; c=task.claim(['research.bestseller']); task.complete(c['lease_token'],c['lease_epoch'],'research',result)
        key='shein-us:MLM1'
        self.assertEqual(self.ui.workbench_library_research_import(d['id'],task.id,{key:img})['pending'],[key])
        self.assertFalse(self.env['meli.optimization.library'].search([('task_id','=',task.id)]))

    def test_collection_archive_hides_only_its_library(self):
        old=self.create_started_collection(); case=self.ui.browse(old['id']); task=self.env['meli.optimization.task'].search([('case_id','=',case.id)],limit=1); task.cancel()
        library=self.env['meli.optimization.library']._append({'company_id':case.company_id.id,'case_id':case.id,'snapshot_id':old['snapshot']['id'],'name':'fixture','site_id':'MLM','result_hash':'fixture','payload':{'images':[]}})
        self.ui.workbench_collection_archive(case.id,True,case.revision)
        self.assertTrue(library.collection_archived)
        self.assertNotIn(library.id,[r['id'] for r in self.ui.workbench_library()['rows']])
        self.ui.workbench_collection_archive(case.id,False,case.revision)
        self.assertIn(library.id,[r['id'] for r in self.ui.workbench_library()['rows']])

    def test_hide_collection_list_preserves_library(self):
        old=self.create_started_collection(); case=self.ui.browse(old['id'])
        task=self.env['meli.optimization.task'].search([('case_id','=',case.id)],limit=1); task.cancel()
        library=self.env['meli.optimization.library']._append({'company_id':case.company_id.id,'case_id':case.id,'snapshot_id':old['snapshot']['id'],'name':'fixture','site_id':'MLM','result_hash':'hidden-fixture','payload':{'images':[]}})
        self.ui.workbench_collection_hide_from_list(case.id,case.revision)
        self.assertNotIn(case.id,[r['id'] for r in self.ui.workbench_collections()])
        self.assertFalse(case.collection_archived)
        self.assertIn(library.id,[r['id'] for r in self.ui.workbench_library()['rows']])

    def test_replace_does_not_archive_other_company(self):
        other=self.env['res.company'].create({'name':'Synthetic other company'})
        other_ui=self.ui.with_company(other).with_context(allowed_company_ids=[other.id])
        detail=self.create_started_collection(other_ui)
        other_task=self.env['meli.optimization.task'].sudo().search([('case_id','=',detail['id'])],limit=1)
        self.assertEqual(other_task.state,'queued')
        image='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        row={'record':'1','status':'done','garment':'dress','source_sku':'SKU','image_data':image,'image_mime':'image/png','platform':'mercado-libre-mx','min_sold':0,'min_reviews':0,'min_rating':0,'result_limit':1}
        self.ui.workbench_collection_replace_from_records('other-company-test','base','table',[row])
        self.assertFalse(self.ui.sudo().browse(detail['id']).collection_archived)
        self.assertEqual(other_task.state,'queued')

    def test_collection_ir_defaults_cannot_select_foreign_batch(self):
        other=self.env['res.company'].create({'name':'synthetic default batch ' + uuid.uuid4().hex})
        batch=self.env['meli.optimization.batch'].with_company(other).create({'name':'other'})
        defaults=self.env['ir.default'].sudo()
        defaults.set('meli.optimization.case','collection',True)
        defaults.set('meli.optimization.case','batch_id',batch.id)
        with self.assertRaises(AccessError): self.ui.create({'name':'foreign defaults'})

    def test_collection_ir_defaults_cannot_set_archive_flag(self):
        defaults=self.env['ir.default'].sudo(); defaults.set('meli.optimization.case','collection_archived',True)
        with self.assertRaises(AccessError): self.collection()

    def test_collection_create_rejects_other_company_batch(self):
        other=self.env['res.company'].create({'name':'synthetic batch company'})
        batch=self.env['meli.optimization.batch'].with_company(other).create({'name':'other'})
        with self.assertRaises(AccessError): self.ui.create({'name':'foreign','batch_id':batch.id,'collection':True})

    def test_derived_serialization_errors_are_not_swallowed(self):
        d=self.create_started_collection(); task=self.env['meli.optimization.task'].search([('case_id','=',d['id'])],limit=1)
        for error in (SerializationFailure, DeadlockDetected):
            with patch.object(type(task),'_run_derived',side_effect=error('retry whole transaction')):
                with self.assertRaises(error): task._attempt_derived()

    def _cancel_race_fixtures(self, company_id):
        with self.env.registry.cursor() as cleanup:
            env=odoo.api.Environment(cleanup,odoo.SUPERUSER_ID,{'allowed_company_ids':[company_id]})
            for task in env['meli.optimization.task'].search([('company_id','=',company_id),('state','=','queued')]):
                task.cancel()
            cleanup.commit()

    def test_stale_snapshot_archive_conflicts_with_concurrent_task_create(self):
        with self.env.registry.cursor() as setup:
            env=odoo.api.Environment(setup,odoo.SUPERUSER_ID,{})
            company=env['res.company'].create({'name':'synthetic task race ' + uuid.uuid4().hex});company_id=company.id
            env=odoo.api.Environment(setup,odoo.SUPERUSER_ID,{'allowed_company_ids':[company_id]})
            d=self.create_started_collection(env['meli.optimization.case'])
            task=env['meli.optimization.task'].search([('case_id','=',d['id'])],limit=1);task.cancel(); cid=d['id']; setup.commit()
        with self.env.registry.cursor() as stale, self.env.registry.cursor() as fresh:
            old=odoo.api.Environment(stale,odoo.SUPERUSER_ID,{'allowed_company_ids':[company_id]})
            new=odoo.api.Environment(fresh,odoo.SUPERUSER_ID,{'allowed_company_ids':[company_id]})
            old_case=old['meli.optimization.case'].browse(cid); rev=old_case.revision
            new['meli.optimization.case'].workbench_task(cid,'product.facts',{}); fresh.commit()
            with self.assertRaises(SerializationFailure): old['meli.optimization.case'].workbench_collection_archive(cid,True,rev)
            stale.rollback()
        self._cancel_race_fixtures(company_id)

    def test_stale_replace_conflicts_with_concurrent_replace(self):
        with self.env.registry.cursor() as setup:
            env=odoo.api.Environment(setup,odoo.SUPERUSER_ID,{})
            company=env['res.company'].create({'name':'synthetic replace race ' + uuid.uuid4().hex}); company_id=company.id;setup.commit()
        image='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        row={'record':'1','status':'done','garment':'dress','source_sku':'SKU','image_data':image,'image_mime':'image/png','platform':'mercado-libre-mx','min_sold':0,'min_reviews':0,'min_rating':0,'result_limit':1}
        with self.env.registry.cursor() as stale, self.env.registry.cursor() as fresh:
            old=odoo.api.Environment(stale,odoo.SUPERUSER_ID,{'allowed_company_ids':[company_id]})
            new=odoo.api.Environment(fresh,odoo.SUPERUSER_ID,{'allowed_company_ids':[company_id]})
            old['meli.optimization.case'].search_count([('collection','=',True)])
            ids=new['meli.optimization.case'].workbench_collection_replace_from_records('first','base','table',[row]);fresh.commit()
            with self.assertRaises(SerializationFailure): old['meli.optimization.case'].workbench_collection_replace_from_records('second','base','table',[row])
            stale.rollback()
            self.assertEqual(len(ids),1)
        self._cancel_race_fixtures(company_id)

    def test_stale_company_snapshot_conflicts_with_new_collection(self):
        with self.env.registry.cursor() as setup:
            env=odoo.api.Environment(setup,odoo.SUPERUSER_ID,{})
            company=env['res.company'].create({'name':'synthetic creation race ' + uuid.uuid4().hex});company_id=company.id;setup.commit()
        with self.env.registry.cursor() as stale, self.env.registry.cursor() as fresh:
            old=odoo.api.Environment(stale,odoo.SUPERUSER_ID,{'allowed_company_ids':[company_id]})
            new=odoo.api.Environment(fresh,odoo.SUPERUSER_ID,{'allowed_company_ids':[company_id]})
            old['meli.optimization.case'].search_count([('collection','=',True)])
            new['meli.optimization.case'].workbench_collection_create({'garment':'synthetic race'}); fresh.commit()
            image='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
            row={'record':'1','status':'done','garment':'dress','source_sku':'SKU','image_data':image,'image_mime':'image/png','platform':'mercado-libre-mx','min_sold':0,'min_reviews':0,'min_rating':0,'result_limit':1}
            with self.assertRaises(SerializationFailure): old['meli.optimization.case'].workbench_collection_replace_from_records('race','base','table',[row])
            stale.rollback()
        self._cancel_race_fixtures(company_id)

    def test_collection_company_lock_blocks_competing_transaction(self):
        with self.env.registry.cursor() as first, self.env.registry.cursor() as second:
            first.execute('SELECT pg_advisory_xact_lock(hashtext(%s), %s)', ('collection-company',self.env.company.id))
            second.execute('SELECT pg_try_advisory_xact_lock(hashtext(%s), %s)', ('collection-company',self.env.company.id))
            self.assertFalse(second.fetchone()[0])
            second.rollback(); first.rollback()

    def test_archive_rejects_unknown_external_request(self):
        d=self.create_started_collection(); case=self.ui.browse(d['id']); task=self.env['meli.optimization.task'].search([('case_id','=',case.id)],limit=1);task.cancel()
        self.env['meli.optimization.external.request']._append({'task_id':task.id,'company_id':case.company_id.id,'request_id':'synthetic-pending','state':'unknown'})
        with self.assertRaises(ValidationError): self.ui.workbench_collection_archive(case.id,True,case.revision)
        self.assertFalse(case.collection_archived)

    def test_replace_rejects_activity_without_side_effects(self):
        old=self.create_started_collection(); image='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        row={'record':'1','status':'done','garment':'dress','source_sku':'SKU','image_data':image,'image_mime':'image/png','platform':'mercado-libre-mx','min_sold':0,'min_reviews':0,'min_rating':0,'result_limit':1}
        with self.assertRaises(ValidationError): self.ui.workbench_collection_replace_from_records('busy','base','table',[row])
        self.assertFalse(self.ui.browse(old['id']).collection_archived)
        self.assertEqual(self.env['meli.optimization.task'].search_count([('case_id','=',old['id']),('state','=','queued')]),1)

    def test_replace_failure_rolls_back_archive(self):
        old=self.create_started_collection(); task=self.env['meli.optimization.task'].search([('case_id','=',old['id'])],limit=1); task.cancel()
        image='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        row={'record':'1','status':'done','garment':'','source_sku':'SKU','image_data':image,'image_mime':'image/png','platform':'mercado-libre-mx','min_sold':0,'min_reviews':0,'min_rating':0,'result_limit':0}
        with self.assertRaises(ValidationError): self.ui.workbench_collection_replace_from_records('bad','base','table',[row])
        case=self.ui.browse(old['id']);case.invalidate_recordset();self.assertFalse(case.collection_archived)

    def test_replace_synthetic_large_images_roundtrip(self):
        import io
        from PIL import Image
        rows=[]
        for i, fmt in enumerate(('WEBP','JPEG','PNG')*4):
            out=io.BytesIO()
            if fmt == 'WEBP':
                image_data='UklGRiQAAABXRUJQVlA4IBgAAAAwAQCdASoCAAIAAUAmJaQAA3AA/v0gUAA='
            else:
                Image.new('RGB',(800,1200),(i*10,0,80)).save(out,format=fmt)
                image_data=base64.b64encode(out.getvalue()).decode()
            rows.append({'record':str(i),'status':'done','garment':'dress','source_sku':'SKU','image_data':image_data,'image_mime':{'WEBP':'image/webp','JPEG':'image/jpeg','PNG':'image/png'}[fmt],'platform':'mercado-libre-mx','min_sold':0,'min_reviews':0,'min_rating':0,'result_limit':5})
        ids=self.ui.workbench_collection_replace_from_records('synthetic-large','base','table',rows)
        for cid,row in zip(ids,rows):
            snap=self.ui.workbench_detail(cid)['snapshot']['payload'];artifact=self.env['meli.optimization.artifact'].browse(int(snap['source_image_artifact_ids'][0]))
            self.assertEqual(hashlib.sha256(base64.b64decode(artifact.data)).hexdigest(),hashlib.sha256(base64.b64decode(row['image_data'])).hexdigest())

    def test_replace_import_is_atomic_and_idempotent(self):
        old=self.create_started_collection(); old_case=self.ui.browse(old['id']); old_task=self.env['meli.optimization.task'].search([('case_id','=',old_case.id)],limit=1); old_task.cancel()
        image='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        records=[{'record':str(i),'status':'已完成','garment':'dress','source_sku':'SKU','image_data':image,'image_mime':'image/png','platform':'mercado-libre-mx','min_sold':0,'min_reviews':0,'min_rating':0,'result_limit':5} for i in range(12)]
        ids=self.ui.workbench_collection_replace_from_records('batch-1','base','table',records)
        self.assertEqual(len(ids),12);self.assertTrue(old_case.collection_archived)
        self.assertEqual(ids,self.ui.workbench_collection_replace_from_records('batch-1','base','table',records))
        tasks = self.env['meli.optimization.task']
        self.assertFalse(tasks.search([('case_id', 'in', ids)]))
        for case_id in ids:
            self.start_collection(self.ui.workbench_detail(case_id))
        self.assertEqual(self.env['meli.optimization.task'].search_count([('case_id','in',ids),('task_type','=','product.facts')]),12)
        self.assertEqual(self.ui.workbench_detail(ids[0])['snapshot']['payload']['external_source']['status'],'已完成')
        with self.assertRaises(ValidationError): self.ui.workbench_collection_replace_from_records('batch-1','base','table',records[:-1])

    def test_archive_collection_requires_idle_and_is_reversible(self):
        detail=self.create_started_collection(); case=self.ui.browse(detail['id'])
        task=self.env['meli.optimization.task'].search([('case_id','=',case.id)], limit=1)
        with self.assertRaises(ValidationError): self.ui.workbench_collection_archive(case.id,True,case.revision)
        task.cancel(); self.ui.workbench_collection_archive(case.id,True,case.revision)
        self.assertNotIn(case.id,[r['id'] for r in self.ui.workbench_collections()])
        self.assertTrue(self.ui.workbench_detail(case.id)['collection'])
        with self.assertRaises(ValidationError): self.ui.workbench_task(case.id,'product.facts',{})
        self.ui.workbench_collection_archive(case.id,False,case.revision)
        self.assertIn(case.id,[r['id'] for r in self.ui.workbench_collections()])

    def test_upload_source_image_creates_new_snapshot_without_losing_fields(self):
        detail = self.ui.workbench_create({'shop':'Test', 'item_id':'SRC-IMG', 'title':'Dress', 'site_id':'MLM'})
        image = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        before = dict(detail['snapshot']['payload'])
        proposal = self.env['meli.optimization.proposal'].create({'case_id':detail['id'], 'payload':{'action':'title'}})
        confirmation = proposal.confirm(proposal.digest)
        updated = self.ui.workbench_snapshot_source_image(detail['id'], image, 'image/png', detail['revision'])
        self.assertNotEqual(updated['snapshot']['id'], detail['snapshot']['id'])
        payload = dict(updated['snapshot']['payload'])
        refs = payload.pop('source_image_artifact_ids')
        self.assertEqual(payload, before)
        artifact = self.env['meli.optimization.artifact'].browse(int(refs[0]))
        self.assertEqual(artifact.case_id.id, detail['id'])
        self.assertEqual(artifact.digest, hashlib.sha256(base64.b64decode(image)).hexdigest())
        self.assertFalse(confirmation.is_valid())
        with self.assertRaises(ValidationError):
            self.ui.workbench_snapshot_source_image(detail['id'], image, 'image/png', detail['revision'])
        with self.assertRaises(ValidationError):
            self.ui.workbench_snapshot_source_image(detail['id'], image, 'text/plain', updated['revision'])
        other = self.ui.workbench_create({'shop':'Test', 'item_id':'OTHER-SRC', 'title':'Other', 'site_id':'MLM'})
        foreign = self.ui.workbench_upload_garment(other['id'], image, 'image/png')
        corrupt_payload = dict(updated['snapshot']['payload'], source_image_artifact_ids=[str(foreign)])
        with self.assertRaises(ValidationError):
            self.env['meli.optimization.snapshot'].create({'case_id':detail['id'], 'payload':corrupt_payload})
        current = self.ui.workbench_detail(detail['id'])
        count = self.env['meli.optimization.artifact'].search_count([('case_id', '=', detail['id'])])
        self.assertEqual(self.env['meli.optimization.artifact'].search_count([('case_id', '=', detail['id'])]), count)
        self.assertEqual(self.ui.workbench_detail(detail['id'])['snapshot']['id'], current['snapshot']['id'])

    def test_independent_qc_creation_rejected_even_via_defaults(self):
        detail = self.collection()
        values = {'case_id': detail['id'], 'snapshot_id': detail['snapshot']['id'],
                  'task_type': 'image.qc', 'payload': {'schema_version': '1',
                  'image_artifact_id': '1', 'generation_plan_id': '1'}}
        tasks = self.env['meli.optimization.task']
        with self.assertRaises(ValidationError):
            tasks.create(values)
        with self.assertRaises(ValidationError):
            tasks.with_context(default_task_type='image.qc').create(
                {key: value for key, value in values.items() if key != 'task_type'})
        self.assertFalse(tasks.search([('case_id', '=', detail['id']), ('task_type', '=', 'image.qc')]))

    def test_import_error_does_not_rollback_completed_gallery(self):
        detail = self.collection()
        with patch.object(type(self.ui), 'workbench_library_import', side_effect=ValidationError('fixture')):
            task, _ = self.gallery(detail)
        self.assertEqual(task.state, 'succeeded')
        self.assertEqual(task.status_detail['code'], 'derived_action_failed')
        self.assertFalse(self.env['meli.optimization.library'].search([('task_id', '=', task.id)]))
        self.ui.workbench_retry_derived(detail['id'], task.id)
        self.assertEqual(self.env['meli.optimization.library'].search_count([('task_id', '=', task.id)]), 1)

    def test_oversized_combined_gallery_preserves_completed_result(self):
        detail = self.collection()
        previous, _ = self.gallery(detail)
        snapshot = self.env['meli.optimization.snapshot'].create({'case_id':detail['id'], 'payload':{'filler':'x' * 140000}})
        task = self.env['meli.optimization.task'].create({'case_id':detail['id'], 'snapshot_id':snapshot.id,
            'task_type':'gallery.collect', 'payload':previous.payload})
        result = dict(previous.result, evidence=[{'id':'fixture', 'source':'x' * 140000,
                                                  'observed_at':'2026-11-15T00:00:00Z'}])
        claim = task.claim(['gallery.collect'])
        task.complete(claim['lease_token'], claim['lease_epoch'], 'large-gallery', result)
        self.assertEqual(task.state, 'succeeded')
        self.assertEqual(task.status_detail['code'], 'derived_action_failed')
        self.assertFalse(self.env['meli.optimization.library'].search([('task_id', '=', task.id)]))
        self.assertFalse(self.ui.workbench_retry_derived(detail['id'], task.id)['ok'])
        self.assertEqual(task.state, 'succeeded')

    def gallery(self, detail):
        raw = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC')
        artifact = self.env['meli.optimization.artifact'].create({'case_id': detail['id'],
            'data': base64.b64encode(raw), 'digest': hashlib.sha256(raw).hexdigest(), 'mime_type': 'image/png'})
        task_id = self.ui.workbench_task(detail['id'], 'gallery.collect',
            {'reference_item_id': 'TEST-REF', 'selected_variant': {'seller_sku': 'TEST-SKU'}})
        task = self.env['meli.optimization.task'].browse(task_id)
        result = {'schema_version': '1', 'evidence': [{'id': 'fixture', 'source': 'https://example.test/item', 'observed_at': '2026-11-15T00:00:00Z'}],
            'reference_item_id': 'TEST-REF', 'selected_variant': {'seller_sku': 'TEST-SKU'},
            'observed_at': '2026-11-15T00:00:00Z', 'gallery_manifest_hash': 'a' * 64,
            'completeness_status': 'complete', 'images': [{'image_id': 'TEST-IMAGE', 'order': 0,
                'role': 'front', 'artifact_id': str(artifact.id), 'source': 'https://example.test/item',
                'evidence_ids': ['fixture'], 'mime_type': 'image/png', 'width': 1, 'height': 1, 'sha256': artifact.digest}]}
        claim = task.claim(['gallery.collect'])
        task.complete(claim['lease_token'], claim['lease_epoch'], 'test-gallery', result)
        return task, artifact

    def test_external_result_import_is_idempotent_and_has_no_fake_gallery(self):
        image = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        value = {'base': 'base1', 'table': 'tbl1', 'record': 'rec1', 'source_sku': 'SKU1',
                 'image_data': image, 'image_mime': 'image/png', 'url': 'https://example.test/item',
                 'platform': 'SHEIN US', 'title': 'Test title', 'rating': '5.0'}
        first = self.ui.workbench_library_external_import(value)
        self.assertEqual(first, self.ui.workbench_library_external_import(value))
        row = next(r for r in self.ui.workbench_library()['rows'] if r['id'] == first)
        self.assertEqual(row['source_sku'], 'SKU1')
        self.assertEqual(row['title'], 'Test title')
        self.assertEqual(row['payload']['images'], [])
        self.assertTrue(row['source_image_artifact_ids'])
        self.assertFalse(self.env['meli.optimization.library'].browse(first).task_id)
        second = self.ui.workbench_library_external_import(dict(value, record='rec2'))
        records = self.env['meli.optimization.library'].browse([first, second])
        self.assertEqual(len(records.mapped('case_id.batch_id')), 1)
        self.assertTrue(records[0].case_id.batch_id.external_import_key)
        with self.assertRaises(ValidationError):
            self.ui.workbench_library_generate(row['payload']['case_id'], first, [], [], 0)

    def test_standalone_collection_and_idempotent_library(self):
        detail = self.collection()
        overview = self.ui.workbench_overview()
        self.assertFalse(any(r['id'] == detail['id'] for r in overview['rows']))
        collection_batch = self.ui.browse(detail['id']).batch_id.id
        self.assertFalse(any(b['id'] == collection_batch for b in overview['batches']))
        self.assertIn(detail['id'], [r['id'] for r in self.ui.workbench_collections()])
        task, artifact = self.gallery(detail)
        self.assertEqual(self.env['meli.optimization.library'].search_count([('task_id', '=', task.id)]), 1)
        entry = self.ui.workbench_library_import(detail['id'], task.id, canonical_hash(task.result))
        self.assertEqual(entry, self.ui.workbench_library_import(detail['id'], task.id, canonical_hash(task.result)))
        row = self.ui.workbench_library('TEST-REF')['rows'][0]
        self.assertEqual(row['id'], entry)
        self.assertFalse(row['source_sku'])
        self.assertEqual(row['source_image_artifact_ids'], [])
        self.assertFalse(row['price'])
        self.assertFalse(row['title'])

        page = self.ui.workbench_library('', '', {'query': 'absent'}, 0)
        self.assertEqual(page['total'], 0)
        self.assertEqual(page['rows'], [])
        self.assertEqual(page['limit'], 50)
        library = self.env['meli.optimization.library'].browse(entry)
        library._set({'payload': dict(library.payload, research_candidate={'platform': 'MLM'})})
        self.assertEqual(self.ui.workbench_library('', '', {'platform': 'Mercado Libre México'}, 0)['total'], 1)
        self.assertEqual(self.ui.workbench_library('', '', {'platform': 'SHEIN US'}, 0)['total'], 0)
        library._set({'payload': dict(library.payload, research_candidate={'platform': 'SHEIN US'})})
        self.assertEqual(self.ui.workbench_library('', '', {'platform': 'SHEIN US'}, 0)['total'], 1)
        self.assertEqual(row['payload']['images'][0]['sha256'], artifact.digest)
        with self.assertRaises(AccessError):
            self.env['meli.optimization.library'].browse(entry).write({'name': 'tampered'})

    def test_collection_list_batches_latest_visible_snapshots(self):
        prior = self.ui.workbench_collections()
        cases = [self.ui.browse(self.collection()['id']) for _ in range(10)]
        self.env['meli.optimization.snapshot'].create({'case_id': cases[0].id, 'payload': {'revision': 'new'}})
        cases[1]._set({'collection_list_hidden': True})
        cases[2]._set({'collection_archived': True})
        expected = [c.id for c in reversed(cases) if c not in cases[1:3]]
        self.env.flush_all()
        self.env.invalidate_all(flush=False)
        before = self.env.cr.sql_log_count
        rows = self.ui.workbench_collections()
        queries = self.env.cr.sql_log_count - before
        self.assertEqual([r['id'] for r in rows], expected + [r['id'] for r in prior])
        self.assertEqual(rows[len(expected)-1]['snapshot'], {'revision': 'new'})
        self.assertLessEqual(queries, 8)

    def test_library_summary_excludes_images(self):
        entry = self._facet_entries(1)
        candidate = dict(entry.payload['research_candidate'], images=[{'url':'image'}],
                         image={'url':'cover'}, gallery_image_urls=['url'], rating=0)
        entry._set({'payload':{'research_candidate':candidate}})
        summary = self.ui._library_summaries(entry)[entry.id]['research_candidate']
        self.assertEqual(summary, {k:candidate[k] for k in ('item_id', 'title', 'platform', 'rating')})
        page = self.ui.workbench_library('', '', {'withFacets':True})
        self.assertEqual(page['rows'][0]['payload']['research_candidate'], candidate)

    def test_library_incompatible_components(self):
        from ..domain.library_categories import classify_style
        for category, title in [('dress', 'High Waist Wide Leg Pants'),
                                ('womens_skirt_set','Pantalón de tiro alto'), ('pants_set','Falda')]:
            self.assertEqual(classify_style(dict(visual_category=category,title=title)), ('unknown','unknown'))
        for category, title in [('skirt_set','Blusa'), ('pants_set','Wide leg pants')]:
            self.assertEqual(classify_style(dict(visual_category=category,title=title)), (category,'collection'))

    def _facet_entries(self, count):
        detail = self.collection()
        return self.env['meli.optimization.library']._append([{
            'company_id':self.env.company.id, 'case_id':detail['id'], 'snapshot_id':detail['snapshot']['id'],
            'name':f'item-{i}', 'site_id':'MLM', 'result_hash':str(i),
            'payload':{'source_snapshot':{'source_sku':'shared'}, 'images':[],
                       'research_candidate':{'item_id':f'ID-{i}', 'platform':'shein-us', 'title':'Skirt Set'}},
        } for i in range(count)])

    def test_library_facets_before_paging(self):
        entries = self._facet_entries(23)
        for entry, title in zip(entries[-2:], ['Vestido Azul', 'Conjunto Falda']):
            entry._set({'payload':{'research_candidate':{'title':title, 'platform':'Temu'}}})
        def page(offset=0, **filters):
            return self.ui.workbench_library('', '', dict(filters, withFacets=True), offset, 20)
        first = page()
        self.assertIn('facets', first)
        self.assertEqual(first['total'], 23)
        self.assertEqual(first['facets'], page(20)['facets'])
        result = page(style='skirt_set', platform='temu')
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['rows'][0]['style_label'], '半裙套装')
        self.assertEqual(result['rows'][0]['style_source'], 'title')
        for dim, expected in [('platforms',{'':22,'shein-us':21,'temu':1}),
                              ('styles',{'':2,'dress':1,'skirt_set':1})]:
            counts = {x['key']:x['count'] for x in result['facets'][dim] if x['count']}
            self.assertEqual(counts, expected)
        self.assertEqual(page(200, query='半裙套装')['offset'], 20)
        self.assertEqual(page(query=' id-12 ')['total'], 1)
        self.assertEqual(page(query='shared')['total'], 21)
        self.assertEqual(page(platform='SHEIN US')['total'], 21)
        self.assertEqual(page(100, dateFrom='2020-01-01')['offset'], 0)
        for invalid in [dict(style='bad'), dict(platform='bad'), dict(dateFrom='2026-02-10',dateTo='2026-02-01')]:
            with self.assertRaises(ValidationError):
                page(**invalid)

    def test_library_facet_visibility(self):
        entries = self._facet_entries(3)
        entries[0]._set({'collection_archived':True})
        company = self.env['res.company'].create({'name':'Foreign library'})
        entries[1]._set({'company_id':company.id})
        last = entries[2]
        self.env['meli.optimization.detail.link'].create({
            'company_id':last.company_id.id, 'case_id':last.case_id.id, 'snapshot_id':last.snapshot_id.id, 'library_id':last.id,
            'request_key':uuid.uuid4().hex, 'url':'https://us.shein.com/example-p-123.html',
            'target':{'item':'123'}, 'state':'done', 'observed_metadata':{'listed_at':'2026-11-30'}})
        page = self.ui.workbench_library('', '', {'withFacets':True})
        self.assertEqual(page['facets']['styles'][0]['count'], 1)
        self.assertEqual(page['rows'][0]['id'], last.id)
        dated = self.ui.workbench_library('', '', {'withFacets':True,'dateFrom':'2026-11-30','dateTo':'2026-11-30'})
        self.assertEqual(dated['total'], 1)
        self.assertEqual(dated['rows'][0]['listed_at'], '2026-11-30')

    def test_library_facets_legacy_and_ratings(self):
        entry = self._rated_entry()
        payload = dict(entry.payload)
        payload.pop('research_candidate')
        entry._set({'name':'MLM1', 'payload':payload})
        page = self.ui.workbench_library('', '', {'withFacets':True, 'platform':'MLM', 'style':'unknown'})
        self.assertEqual(page['total'], 1)
        self.assertEqual(page['rows'][0]['research_metadata_origin'], 'legacy_backfill')
        self.assertEqual(page['rows'][0]['rating_text'], 4.7)
        self.assertNotIn('research_candidate', entry.payload)

    def test_library_facet_query_budget(self):
        costs = []
        for extra in [20, 180]:
            self._facet_entries(extra)
            self.env.flush_all()
            self.env.invalidate_all(flush=False)
            before = self.env.cr.sql_log_count
            page = self.ui.workbench_library('', '', {'withFacets':True}, 0, 20)
            costs.append(self.env.cr.sql_log_count - before)
            self.assertEqual(len(page['rows']), 20)
            self.assertEqual(page['facets']['styles'][0]['count'], page['total'])
        self.assertLessEqual(costs[1], costs[0]+2, costs)

    def _rated_entry(self):
        detail = self.collection()
        task, _ = self.gallery(detail)
        entry = self.env['meli.optimization.library'].search([('task_id', '=', task.id)], limit=1)
        candidate = {'platform':'mercado-libre-mx', 'item_id':'MLM1', 'rating':None}
        raw = json.dumps({'platform':'mercado-libre-mx', 'details':[{'identity':'mercado-libre-mx:MLM1', 'product_id':'MLM1', 'rating_display':'4.7'}]}).encode()
        digest = hashlib.sha256(raw).hexdigest()
        artifact = self.env['meli.optimization.artifact']._append({'company_id':entry.company_id.id,'case_id':entry.case_id.id,'data':base64.b64encode(raw),'digest':digest,'mime_type':'application/json'})
        evidence = [{'id':'collector','source':f'odoo-artifact:{artifact.id}:sha256:{digest}','observed_at':'2026-11-27T22:32:53Z'}]
        task._set({'task_type':'research.bestseller','state':'succeeded','result':{'candidates':[candidate],'evidence':evidence}})
        entry._set({'payload':dict(entry.payload, research_candidate=candidate)})
        return entry

    def test_library_rating_queries_are_page_scoped_and_bounded(self):
        entries = [self._rated_entry() for _ in range(7)]
        costs = []
        for size in (1, 7):
            self.env.flush_all()
            self.env.invalidate_all(flush=False)
            before = self.env.cr.sql_log_count
            page = self.ui.workbench_library('', '', {}, 0, size)
            costs.append(self.env.cr.sql_log_count - before)
            self.assertEqual(page['total'], 7)
            self.assertEqual([r['id'] for r in page['rows']], [e.id for e in reversed(entries)][:size])
            self.assertEqual([r['rating_text'] for r in page['rows']], [4.7] * size)
        self.assertLessEqual(max(costs), 14, costs)
        self.assertLessEqual(abs(costs[0] - costs[1]), 2, costs)
        with patch('odoo.addons.meli_optimization.models.library.historical_rating', return_value=4.7) as rating:
            page = self.ui.workbench_library('', '', {'platform':'mercado-libre-mx'}, 2, 1)
            self.assertEqual(page['total'], 7)
            self.assertEqual(page['rows'][0]['id'], entries[4].id)
            self.assertEqual(rating.call_count, 1)

    def test_library_restores_rating_only_from_verified_evidence(self):
        entry = self._rated_entry()
        row = next(r for r in self.ui.workbench_library()['rows'] if r['id'] == entry.id)
        self.assertEqual(row['rating_text'], 4.7)
        self.assertEqual(row['rating_source'], 'verified_historical_evidence')
        self.assertIsNone(entry.payload['research_candidate']['rating'])

    def test_library_resolves_replacements_before_count_and_page_cut(self):
        task, _ = self.gallery(self.collection())
        library = self.env['meli.optimization.library']
        original = library.search([('task_id', '=', task.id)], limit=1)
        other_task, _ = self.gallery(self.collection())
        other = library.search([('task_id', '=', other_task.id)], limit=1)
        other._set({'payload': dict(other.payload, selected_variant={'library_id': original.id})})
        self.assertEqual(self.ui.workbench_library('', '', {}, 0, 1)['total'], 2)
        replacement = library._append({
            'case_id': original.case_id.id, 'snapshot_id': original.snapshot_id.id, 'task_id': task.id,
            'company_id': original.company_id.id, 'name': original.name, 'site_id': original.site_id,
            'result_hash': 'new', 'payload': dict(original.payload, selected_variant={'library_id': str(original.id)}),
        })
        page = self.ui.workbench_library('', '', {}, 100, 1)
        self.assertEqual((page['total'], page['offset']), (2, 1))
        self.assertEqual([row['id'] for row in page['rows']], [other.id])
        self.assertEqual([row['id'] for row in self.ui.workbench_library()['rows']], [replacement.id, other.id])
        faceted = self.ui.workbench_library('', '', {'withFacets':True})
        self.assertEqual([r['id'] for r in faceted['rows']], [replacement.id, other.id])
        self.assertEqual(faceted['facets']['styles'][0]['count'], 2)
        replacement._set({'collection_archived': True})
        self.assertEqual(self.ui.workbench_library('', '', {}, 1, 1)['rows'][0]['id'], original.id)

    def test_library_rating_respects_artifact_case_even_with_same_digest(self):
        first, second = self._rated_entry(), self._rated_entry()
        second.task_id._set({'result': first.task_id.result})
        rows = self.ui.workbench_library('', '', {}, 0, 2)['rows']
        self.assertEqual([r['id'] for r in rows], [second.id, first.id])
        self.assertIs(rows[0]['rating_text'], False)
        self.assertEqual(rows[1]['rating_text'], 4.7)

    def test_import_rejects_wrong_hash_stale_missing_and_wrong_sku(self):
        detail = self.collection()
        task, artifact = self.gallery(detail)
        with self.assertRaises(ValidationError):
            self.ui.workbench_library_import(detail['id'], task.id, 'wrong')
        original = task.result
        task._set({'result': dict(original, selected_variant={'seller_sku': 'FORGED'})})
        with self.assertRaises(ValidationError):
            self.ui.workbench_library_import(detail['id'], task.id, canonical_hash(task.result))
        task._set({'result': original})
        artifact._set({'data': False})
        with self.assertRaises(ValidationError):
            self.ui.workbench_library_import(detail['id'], task.id, canonical_hash(task.result))
        self.env['meli.optimization.snapshot'].create({'case_id': detail['id'], 'payload': {'changed': True}})
        with self.assertRaises(ValidationError):
            self.ui.workbench_library_import(detail['id'], task.id, canonical_hash(task.result))

    def test_ambiguous_research_and_legacy_metadata_origin(self):
        detail = self.create_started_collection()
        gallery, _ = self.gallery(detail)
        tasks = self.env['meli.optimization.task']
        research = []
        for platform in ('MLM', 'SHEIN US'):
            t = tasks.create({'case_id': detail['id'], 'snapshot_id': gallery.snapshot_id.id,
                'task_type': 'product.facts', 'payload': {'schema_version': '1',
                    'product_snapshot_id': str(gallery.snapshot_id.id)}})
            t._set({'task_type': 'research.bestseller', 'state': 'succeeded', 'result': {'candidates': [{'item_id': 'TEST-REF', 'platform': platform}]}})
            research.append(t)
        entry = self.ui.workbench_library_import(detail['id'], gallery.id, canonical_hash(gallery.result))
        row = self.ui.workbench_library('TEST-REF')['rows'][0]
        self.assertFalse(row['platform'])
        self.assertEqual(row['research_metadata_origin'], 'unknown')
        research[1]._set({'state': 'cancelled'})
        row = self.ui.workbench_library('TEST-REF')['rows'][0]
        self.assertFalse(row['platform'])  # frozen absence must not change later
        library = self.env['meli.optimization.library'].browse(entry)
        old_payload = dict(library.payload)
        old_payload.pop('research_candidate')
        library._set({'payload': old_payload})
        row = self.ui.workbench_library('TEST-REF')['rows'][0]
        self.assertEqual(row['platform'], 'MLM')
        self.assertEqual(row['research_metadata_origin'], 'legacy_backfill')

    def test_completed_old_snapshot_is_not_automatically_archived(self):
        detail = self.collection()
        prior, _ = self.gallery(detail)
        old = self.env['meli.optimization.task'].create({'case_id': detail['id'], 'snapshot_id': prior.snapshot_id.id,
            'task_type': 'gallery.collect', 'payload': prior.payload})
        claim = old.claim(['gallery.collect'])
        self.env['meli.optimization.snapshot'].create({'case_id': detail['id'], 'payload': {'changed': True}})
        old.complete(claim['lease_token'], claim['lease_epoch'], 'old-snapshot', prior.result)
        self.assertFalse(self.env['meli.optimization.library'].search([('task_id', '=', old.id)]))

    def test_cross_case_selection_freezes_exact_scope_and_origin(self):
        detail = self.collection()
        task, artifact = self.gallery(detail)
        library_id = self.ui.workbench_library_import(detail['id'], task.id, canonical_hash(task.result))
        destination = self.ui.workbench_create({'shop': 'Test', 'item_id': 'MLM123', 'title': 'Destination'})
        source = self.env['meli.optimization.artifact'].create({'case_id': destination['id'], 'data': artifact.data,
            'digest': artifact.digest, 'mime_type': artifact.mime_type})
        self.env['meli.optimization.snapshot'].create({'case_id': destination['id'], 'payload': {'item_id':'MLM123', 'source_image_artifact_ids': [str(source.id)]}})
        destination = self.ui.workbench_detail(destination['id'])
        shops = self.env['meli.independent.store'].create([dict(name='Gallery', state='connected', site='MLM',
            seller_id=str(i), marketplace_seller_id=str(i+10)) for i in (311,312)])
        self.ui.browse(detail['id'])._set({'shop_id': shops[0].id})
        self.ui.browse(destination['id'])._set({'shop_id': shops[1].id})
        scoped = self.ui.with_context(optimization_scope_v2=True, meli_store_selection=shops[1].id)
        selected = scoped.workbench_library_generate(destination['id'], library_id, [0], [], destination['revision'])
        self.assertEqual(self.env['meli.optimization.library'].browse(library_id).case_id.shop_id, shops[0])
        self.assertEqual(self.env['meli.optimization.task'].browse(selected['task_ids']).case_id.shop_id, shops[1])
        self.assertEqual(len(selected['task_ids']), 1)
        generated = self.env['meli.optimization.task'].browse(selected['task_ids'])
        self.assertEqual(generated.payload['source_artifact_ids'], [str(source.id)])
        clone = self.env['meli.optimization.artifact'].browse(int(generated.payload['target_artifact_id']))
        self.assertEqual(clone.case_id.id, destination['id'])
        self.assertEqual(clone.library_origin_id.id, library_id)
        self.assertEqual(clone.library_artifact_id, artifact)
        plan = self.env['meli.optimization.artifact'].browse(int(generated.payload['generation_plan_id']))
        output = self.env['meli.optimization.artifact'].create({'case_id': destination['id'], 'data': artifact.data,
            'digest': artifact.digest, 'mime_type': artifact.mime_type})
        evidence = [{'id':'e', 'source':'fixture', 'observed_at':'2026-11-15T00:00:00Z'}]
        image = {'image_id':'generated', 'order':0, 'role':'front', 'artifact_id':str(output.id),
                 'source':'fixture', 'evidence_ids':['e'], 'mime_type':'image/png', 'width':1, 'height':1, 'sha256':output.digest}
        result = {'schema_version':'1', 'request_id':'fixture', 'evidence':evidence, 'image':image,
                  'visual_qc': {'status':'passed', 'candidate_sha256':output.digest, 'report':{'decision':'accept'}}}
        claim = generated.claim(['image.generate'])
        generated.complete(claim['lease_token'], claim['lease_epoch'], 'generated', result)
        unified = self.ui.workbench_image_plan_propose(destination['id'], plan.id, [generated.id])
        self.assertEqual(unified['payload']['desired_value'], [image])
        self.assertEqual(unified['payload']['quality_resolutions'], ['passed'])
        self.assertTrue(self.ui.workbench_confirm(destination['id'], unified['id'], unified['digest']))
        fake_shop = SimpleNamespace(id=1, name='Test', site='MLM', seller_id='11', marketplace_seller_id='22', logistic_type='remote', company_id=self.env.company, _token=lambda:'fixture')
        responses={'/users/me':{'id':11}, '/marketplace/users/11':{'user_id':11,'marketplaces':[{'user_id':22,'site_id':'MLM','logistic_type':'remote'}]},
          '/marketplace/items/MLM123':{'id':'MLM123','site_id':'MLM','seller_id':22,'cbt_item_id':'CBT456','user_product_id':'MLMU999','tags':['user_product_listing']},
          '/marketplace/items/CBT456':{'id':'CBT456','site_id':'CBT','seller_id':11,'category_id':'CBT321','marketplace_items':[{'item_id':'MLM123','site_id':'MLM','user_id':22,'logistic_type':'remote','parent_id':'CBT456','parent_user_id':11,'user_product_id':'MLMU999','siteless_user_product_id':'U999'}]},
          '/categories/CBT321':{'id':'CBT321','settings':{'max_pictures_per_item':12}},
          '/user-products/U999':{'id':'U999','user_id':11,'pictures':[{'id':'111-CBT123_012026'}]}}
        with patch.object(type(self.ui), '_gallery_shop', return_value=fake_shop), patch.object(type(self.ui), '_image_publish_read', side_effect=lambda shop,path:responses[path]):
            with patch.object(type(self.ui), '_image_publish_prepare_image', side_effect=ValidationError('invalid image')):
                with self.assertRaises(ValidationError): self.ui.workbench_image_publish_preview(destination['id'], unified['id'], unified['digest'])
            preview = self.ui.workbench_image_publish_preview(destination['id'], unified['id'], unified['digest'])
            self.assertEqual(preview['target']['target_id'], 'U999')
            self.assertEqual(preview['target']['picture_ids'], ['111-CBT123_012026'])
            with self.assertRaises(ValidationError): self.ui.workbench_image_publish_preview(destination['id'], unified['id'], 'wrong')
            queued = self.ui.workbench_image_publish_start(destination['id'], unified['id'], unified['digest'], preview['digest'])
            self.assertEqual(queued['state'], 'queued')
            self.assertEqual(self.ui.workbench_detail(destination['id'])['image_publications'][0]['id'],queued['id'])
            progress = dict(self.env['meli.optimization.image.publication'].browse(queued['id']).progress)
            checks = progress.pop('checks')
            self.assertEqual(checks['category_id'], 'CBT321')
            self.assertEqual(progress, {'phase':'ready','uploaded':[],'total':1})
            self.assertEqual(self.ui.workbench_image_publish_start(destination['id'], unified['id'], unified['digest'], preview['digest'])['id'], queued['id'])
            step = self.ui.workbench_image_publish_reserve(destination['id'], queued['id'])
            self.assertEqual((step['state'],step['operation']), ('uploading','upload'))
            self.assertEqual(self.ui.workbench_image_publish_reserve(destination['id'], queued['id'])['nonce'],step['nonce'])
            publication=self.env['meli.optimization.image.publication'].browse(queued['id'])
            publication._set({'progress':dict(publication.progress, dispatched=True)})
            self.assertEqual(self.ui.workbench_image_publish_reserve(destination['id'], queued['id'])['code'], 'dispatch_in_progress')
            self.assertEqual(publication.state, 'uploading')
            publication._set({'progress':dict(publication.progress, dispatched=False)})
            from ..domain.image_publish import mark_dispatched, finish_step
            def fence(job_id, nonce):
                publication._set({'progress':mark_dispatched(publication.progress,nonce)})
            def complete(job_id, nonce, outcome, **values):
                values.pop('diagnostic', None)
                progress=finish_step(publication.progress,nonce,outcome,**values)
                publication._set({'progress':progress, 'state':'uploading' if progress['phase']=='ready' else progress['phase']})
                return {'id':job_id,'state':publication.state,'progress':progress}
            response=SimpleNamespace(status=200,json=lambda:{'id':'333-CBT123_012026'},close=lambda:None)
            with patch.object(type(self.ui), '_image_publish_fence', side_effect=fence), patch.object(type(self.ui), '_image_publish_complete', side_effect=complete), patch('odoo.addons.meli_optimization.models.image_publish.transport.send', return_value=response) as send:
                completed=self.ui.workbench_image_publish_dispatch(destination['id'], queued['id'], step['nonce'])
                self.assertEqual(completed['progress']['uploaded'], ['333-CBT123_012026'])
                self.assertEqual(send.call_args.args[:2], ('POST','/pictures/items/upload'))
            update = self.ui.workbench_image_publish_reserve(destination['id'], queued['id'])
            self.assertEqual(update['operation'], 'update')
            with patch.object(type(self.ui), '_image_publish_fence', side_effect=fence), patch.object(type(self.ui), '_image_publish_complete', side_effect=complete), patch('odoo.addons.meli_optimization.models.image_publish.transport.send', side_effect=TimeoutError):
                uncertain = self.ui.workbench_image_publish_dispatch(destination['id'], queued['id'], update['nonce'])
                self.assertEqual(uncertain['state'], 'reconciliation_required')
                with self.assertRaises(ValidationError): self.ui.workbench_image_publish_reserve(destination['id'], queued['id'])
            self.assertEqual(self.ui.workbench_image_publish_reconcile(destination['id'], queued['id'])['state'], 'reconciliation_required')
            responses['/user-products/U999']['pictures']=[{'id':'333-CBT123_012026'}]
            self.assertEqual(self.ui.workbench_image_publish_reconcile(destination['id'], queued['id'])['state'], 'published')
            responses['/user-products/U999']['pictures']=[{'id':'222-CBT123_012026'}]
            with self.assertRaises(ValidationError): self.ui.workbench_image_publish_start(destination['id'], unified['id'], unified['digest'], preview['digest'])
            responses['/marketplace/items/MLM123']['tags']=[]
            responses['/marketplace/items/CBT456']['variations']=[]
            responses['/marketplace/items/CBT456']['pictures']=[{'id':'111-CBT123_012026'}]
            responses['/categories/CBT321']['settings']['max_pictures_per_item']=1
            too_full=self.ui.workbench_image_publish_preview(destination['id'], unified['id'], unified['digest'])
            self.assertFalse(too_full['execution_available'])
            self.assertEqual(too_full['unavailable_code'],'temporary_picture_limit')
            responses['/categories/CBT321']['settings']['max_pictures_per_item']=12
            legacy_preview=self.ui.workbench_image_publish_preview(destination['id'], unified['id'], unified['digest'])
            self.assertTrue(legacy_preview['execution_available'])
            legacy_job=self.ui.workbench_image_publish_start(destination['id'], unified['id'], unified['digest'], legacy_preview['digest'])
            publication=self.env['meli.optimization.image.publication'].browse(legacy_job['id'])
            calls=[]
            def legacy_send(method,path,**kwargs):
                calls.append((method,path))
                if path == '/pictures/items/upload': data={'id':'444-CBT123_012026'}
                elif path == '/items/CBT456/pictures':
                    responses['/marketplace/items/CBT456']['pictures'].append({'id':'444-CBT123_012026'}); raise TimeoutError()
                else:
                    responses['/marketplace/items/CBT456']['pictures']=[{'id':'444-CBT123_012026'}]; data={'success':True}
                return SimpleNamespace(status=200,json=lambda:data,close=lambda:None)
            with patch.object(type(self.ui), '_image_publish_fence', side_effect=fence), patch.object(type(self.ui), '_image_publish_complete', side_effect=complete), patch('odoo.addons.meli_optimization.models.image_publish.transport.send', side_effect=legacy_send):
                for expected in ('upload','link','update'):
                    step=self.ui.workbench_image_publish_reserve(destination['id'],legacy_job['id']);self.assertEqual(step['operation'],expected)
                    final=self.ui.workbench_image_publish_dispatch(destination['id'],legacy_job['id'],step['nonce'])
                    if expected == 'link':
                        self.assertEqual(final['state'],'reconciliation_required')
                        self.assertEqual(self.ui.workbench_image_publish_reconcile(destination['id'],legacy_job['id'])['state'],'linking')
            self.assertEqual(final['state'],'published')
            self.assertEqual(calls,[('POST','/pictures/items/upload'),('POST','/items/CBT456/pictures'),('PUT','/global/items/CBT456')])
            parent=responses['/marketplace/items/CBT456']
            parent['pictures']=[{'id':'111-CBT123_012026'},{'id':'222-CBT123_012026'}]
            parent['variations']=[{'id':12,'seller_custom_field':'BLACK-S','picture_ids':['111-CBT123_012026'], 'attribute_combinations':[{'id':'COLOR','value_id':'black','value_name':'Black'}]},
                                  {'id':13,'seller_custom_field':'BLUE-M','picture_ids':['222-CBT123_012026'], 'attribute_combinations':[{'id':'COLOR','value_id':'blue','value_name':'Blue'}]}]
            responses['/items/CBT456']=parent
            responses['/categories/CBT321']['settings']['max_pictures_per_item_var']=6
            responses['/categories/CBT321/attributes']=[{'id':'COLOR','tags':{'defines_picture':True}}]
            pending=self.ui.workbench_image_publish_preview(destination['id'], unified['id'], unified['digest'])
            self.assertFalse(pending['execution_available']);self.assertEqual(pending['unavailable_code'],'variant_selection_required')
            selected=self.ui.workbench_image_publish_preview(destination['id'], unified['id'], unified['digest'], '12')
            self.assertTrue(selected['execution_available'])
            self.assertEqual(selected['capacity']['target_count'], 1)
            self.assertEqual(selected['capacity']['retained_count'], 1)
            self.assertEqual(selected['capacity']['final_count'], 2)
            subset=self.ui.workbench_image_publish_preview(destination['id'], unified['id'], unified['digest'], '12', [0])
            self.assertEqual(subset['desired_value'], selected['desired_value'])
            self.assertNotEqual(subset['digest'], selected['digest'])
            with self.assertRaises(ValidationError):
                self.ui.workbench_image_publish_start(destination['id'], unified['id'], unified['digest'], selected['digest'], '12', True, [0])
            with self.assertRaises(ValidationError):
                self.ui.workbench_image_publish_preview(destination['id'], unified['id'], unified['digest'], '12', [0, 0])
            parent['pictures'].append({'id':'333-CBT123_012026'})
            parent['variations'][0]['picture_ids'].append('333-CBT123_012026')
            responses['/categories/CBT321']['settings']['max_pictures_per_item']=2
            excess=self.ui.workbench_image_publish_preview(destination['id'], unified['id'], unified['digest'], '12', [0])
            self.assertIsNone(excess['unavailable_code'])
            self.assertTrue(excess['execution_available'])
            self.assertEqual(excess['target']['picture_limit_policy'], 'variant_only_v1')
            self.assertEqual(excess['capacity']['final_count'], 2)
            parent['pictures'].pop()
            parent['variations'][0]['picture_ids'].pop()
            responses['/categories/CBT321']['settings']['max_pictures_per_item']=12
            with self.assertRaises(ValidationError):
                self.ui.workbench_image_publish_start(destination['id'], unified['id'], unified['digest'], selected['digest'], '12')
            variant_job=self.ui.workbench_image_publish_start(destination['id'], unified['id'], unified['digest'], selected['digest'], '12', True)
            publication=self.env['meli.optimization.image.publication'].browse(variant_job['id'])
            def variant_send(method,path,**kwargs):
                if path == '/pictures/items/upload': data={'id':'555-CBT123_012026'}
                elif path == '/items/CBT456/pictures': parent['pictures'].append({'id':'555-CBT123_012026'});data={'id':'555-CBT123_012026'}
                else:
                    sent=json.loads(kwargs['body']);self.assertEqual(sent['variations'],[
                        {'id':'12','picture_ids':['555-CBT123_012026']},{'id':'13','picture_ids':['222-CBT123_012026']}])
                    parent['pictures']=sent['pictures']
                    parent['variations'][0]['picture_ids']=['555-CBT123_012026']
                    data={'success':True}
                return SimpleNamespace(status=200,json=lambda:data,close=lambda:None)
            with patch.object(type(self.ui), '_image_publish_fence', side_effect=fence), patch.object(type(self.ui), '_image_publish_complete', side_effect=complete), patch('odoo.addons.meli_optimization.models.image_publish.transport.send', side_effect=variant_send):
                for expected in ('upload','update'):
                    step=self.ui.workbench_image_publish_reserve(destination['id'],variant_job['id']);self.assertEqual(step['operation'],expected)
                    final=self.ui.workbench_image_publish_dispatch(destination['id'],variant_job['id'],step['nonce'])
            self.assertEqual(final['state'],'published')
            parent['variations'][1]['picture_ids'] = ['555-CBT123_012026']
            parent['variations'][1]['attribute_combinations'] = [{'id':'COLOR','value_id':'black','value_name':'Black'}]
            grouped = self.ui.workbench_image_publish_preview(destination['id'], unified['id'], unified['digest'], '12')
            self.assertEqual(grouped['target']['selected_group_variant_ids'], ['12','13'])
            self.assertTrue(grouped['execution_available'])
            group_job=self.ui.workbench_image_publish_start(destination['id'], unified['id'], unified['digest'], grouped['digest'], '12', True)
            publication=self.env['meli.optimization.image.publication'].browse(group_job['id'])
            def group_send(method,path,**kwargs):
                if path == '/pictures/items/upload': data={'id':'666-CBT123_012026'}
                else:
                    sent=json.loads(kwargs['body'])
                    self.assertEqual([v['picture_ids'] for v in sent['variations']], [['666-CBT123_012026'],['666-CBT123_012026']])
                    parent['pictures']=sent['pictures']
                    for v in parent['variations']: v['picture_ids']=['666-CBT123_012026']
                    raise TimeoutError()
                return SimpleNamespace(status=200,json=lambda:data,close=lambda:None)
            with patch.object(type(self.ui), '_image_publish_fence', side_effect=fence), patch.object(type(self.ui), '_image_publish_complete', side_effect=complete), patch('odoo.addons.meli_optimization.models.image_publish.transport.send', side_effect=group_send):
                for expected in ('upload','update'):
                    step=self.ui.workbench_image_publish_reserve(destination['id'],group_job['id']); self.assertEqual(step['operation'],expected)
                    final=self.ui.workbench_image_publish_dispatch(destination['id'],group_job['id'],step['nonce'])
                    if expected == 'update':
                        self.assertEqual(final['state'], 'reconciliation_required')
                        with self.assertRaises(ValidationError): self.ui.workbench_image_publish_reserve(destination['id'],group_job['id'])
                        self.assertEqual(self.ui.workbench_image_publish_reconcile(destination['id'],group_job['id'])['state'], 'published')
        with self.assertRaises(ValidationError):
            self.ui.workbench_image_plan_propose(destination['id'], plan.id, [generated.id, generated.id])
        second_target = self.env['meli.optimization.artifact'].create({'case_id': destination['id'], 'data': artifact.data,
            'digest': artifact.digest, 'mime_type': artifact.mime_type})
        multi_payload = dict(plan.payload, selected_indices=[3, 0], target_count=2,
                             target_artifact_ids=[str(clone.id), str(second_target.id)])
        multi_plan = self.env['meli.optimization.artifact'].create({'case_id': destination['id'], 'payload': multi_payload,
            'digest': canonical_hash(multi_payload)})
        multi_tasks = []
        for target in (clone, second_target):
            task_id = self.ui.workbench_task(destination['id'], 'image.generate', {'source_artifact_ids': [str(source.id)],
                'target_artifact_id': str(target.id), 'generation_plan_id': str(multi_plan.id)})
            task_record = self.env['meli.optimization.task'].browse(task_id)
            current = task_record.claim(['image.generate'])
            task_record.complete(current['lease_token'], current['lease_epoch'], 'multi-' + str(task_id), result)
            multi_tasks.append(task_record)
        ordered = self.ui.workbench_image_plan_propose(destination['id'], multi_plan.id, [multi_tasks[1].id, multi_tasks[0].id])
        self.assertEqual(ordered['payload']['task_ids'], [multi_tasks[1].id, multi_tasks[0].id])
        self.assertTrue(self.ui.workbench_confirm(destination['id'], ordered['id'], ordered['digest']))
        with self.assertRaises(ValidationError):
            self.ui.workbench_image_plan_propose(destination['id'], multi_plan.id, [generated.id, multi_tasks[0].id])
        multi_tasks[1]._set({'result': dict(result, request_id='changed')})
        with self.assertRaises(ValidationError):
            self.ui.workbench_confirm(destination['id'], ordered['id'], ordered['digest'])
        qcs = self.env['meli.optimization.task'].search([('case_id','=',destination['id']), ('task_type','=','image.qc')])
        self.assertEqual(len(qcs), 0)
        generated.complete(claim['lease_token'], claim['lease_epoch'], 'generated', result)
        self.assertEqual(self.env['meli.optimization.task'].search_count([('case_id','=',destination['id']), ('task_type','=','image.qc')]), 0)
        forged = self.env['meli.optimization.proposal'].create({'case_id':destination['id'], 'payload': {
            'action':'images', 'task_id':generated.id, 'result_hash':canonical_hash(result), 'desired_value':[image]}})
        proposal = self.ui.workbench_propose(destination['id'], generated.id, canonical_hash(result), 'images', [0])
        self.assertTrue(proposal['id'])
        self.assertTrue(self.ui.workbench_confirm(destination['id'], proposal['id'], proposal['digest']))
        with self.assertRaises(ValidationError):
            self.ui.workbench_task(destination['id'], 'image.qc', {'image_artifact_id':str(output.id), 'generation_plan_id':str(plan.id)})
        tampered = dict(result, visual_qc={'status':'passed', 'candidate_sha256':'0'*64, 'report':{}})
        generated._set({'result':tampered})
        with self.assertRaises(ValidationError):
            self.env['meli.optimization.proposal'].browse(proposal['id']).confirm(proposal['digest'])
        self.assertEqual(plan.payload['target_count'], 1)
        self.assertEqual(plan.payload['source_artifact_ids'], [str(source.id)])
        self.assertEqual(plan.payload['library_result_hash'], canonical_hash(task.result))
        with self.assertRaises(ValidationError):
            self.ui.workbench_library_generate(destination['id'], library_id, [0, 0], [source.id], destination['revision'])
        company = self.env['res.company'].create({'name': 'Other library company'})
        cross = self.ui.with_context(allowed_company_ids=[company.id, self.env.company.id])
        other = cross.workbench_create({'shop': 'Other', 'item_id': 'OTHER', 'title': 'Other company'})
        with self.assertRaises(AccessError):
            cross.workbench_library_generate(other['id'], library_id, [0], [source.id], other['revision'])

    def test_binary_content_and_dimensions_must_be_real_images(self):
        detail = self.collection()
        task, artifact = self.gallery(detail)
        bad = b'not an image'
        digest = hashlib.sha256(bad).hexdigest()
        artifact._set({'data': base64.b64encode(bad), 'digest': digest})
        result = dict(task.result)
        result['images'] = [dict(result['images'][0], sha256=digest)]
        task._set({'result': result})
        with self.assertRaises(ValidationError):
            self.ui.workbench_library_import(detail['id'], task.id, canonical_hash(result))

    def test_library_rejects_non_web_source_and_other_company_reads(self):
        detail = self.collection()
        task, artifact = self.gallery(detail)
        original = task.result
        forged = dict(original, images=[dict(original['images'][0], source='file:///etc/passwd')])
        task._set({'result': forged})
        with self.assertRaises(ValidationError):
            self.ui.workbench_library_import(detail['id'], task.id, canonical_hash(forged))
        task._set({'result': original})
        entry = self.ui.workbench_library_import(detail['id'], task.id, canonical_hash(original))
        company = self.env['res.company'].create({'name': 'Excluded library company'})
        worker = self.env['res.users'].create({'name': 'Library readonly', 'login': 'library-excluded',
            'company_id': company.id, 'company_ids': [(6, 0, company.ids)],
            'group_ids': [(6, 0, [self.env.ref('meli_optimization.group_worker').id])]})
        scoped = self.ui.with_user(worker).with_context(allowed_company_ids=company.ids)
        self.assertFalse(scoped.workbench_library()['rows'])
        with self.assertRaises(AccessError):
            self.env['meli.optimization.library'].with_user(worker).with_context(allowed_company_ids=company.ids).browse(entry).read(['payload'])
        with self.assertRaises(AccessError):
            scoped.workbench_library_import(detail['id'], task.id, canonical_hash(original))

    def test_upload_source_reference_preserves_actual_bytes_in_collection_snapshot(self):
        import io
        from PIL import Image
        buffer = io.BytesIO()
        Image.new('RGB', (3, 4), 'navy').save(buffer, format='PNG')
        data = base64.b64encode(buffer.getvalue()).decode()
        detail = self.ui.workbench_collection_create({'garment': 'Test source image', 'image_data': data, 'image_mime': 'image/png'})
        references = detail['snapshot']['payload']['source_image_artifact_ids']
        self.assertEqual(len(references), 1)
        self.assertEqual(self.env['meli.optimization.artifact'].browse(references).data.decode(), data)
        with self.assertRaises(ValidationError):
            self.ui.workbench_upload_garment(detail['id'], base64.b64encode(b'not an image').decode(), 'image/png')

    def test_invalid_generic_garment_artifact_creates_no_generation_side_effects(self):
        detail = self.collection()
        task, image = self.gallery(detail)
        library_id = self.ui.workbench_library_import(detail['id'], task.id, canonical_hash(task.result))
        destination = self.ui.workbench_create({'shop': 'Test', 'item_id': 'BAD-SOURCE', 'title': 'Source validation'})
        raw = b'not an image'
        artifacts = self.env['meli.optimization.artifact']
        source = artifacts.create({'case_id': destination['id'], 'data': base64.b64encode(raw),
            'digest': hashlib.sha256(raw).hexdigest(), 'mime_type': 'image/png'})
        domain = [('case_id', '=', destination['id'])]
        before_artifacts = artifacts.search_count(domain)
        before_tasks = self.env['meli.optimization.task'].search_count(domain)
        with self.assertRaisesRegex(ValidationError, '缺少可用原图'):
            self.ui.workbench_library_generate(destination['id'], library_id, [0], [source.id], destination['revision'])
        self.assertEqual(artifacts.search_count(domain), before_artifacts)
        self.assertEqual(self.env['meli.optimization.task'].search_count(domain), before_tasks)

    def test_stale_destination_revision_creates_no_generation_side_effects(self):
        detail = self.collection()
        task, image = self.gallery(detail)
        library_id = self.ui.workbench_library_import(detail['id'], task.id, canonical_hash(task.result))
        destination = self.ui.workbench_create({'shop': 'Test', 'item_id': 'STALE', 'title': 'Before'})
        artifacts = self.env['meli.optimization.artifact']
        source = artifacts.create({'case_id': destination['id'], 'data': image.data,
            'digest': image.digest, 'mime_type': image.mime_type})
        self.ui.workbench_snapshot(destination['id'], {'shop': 'Test', 'item_id': 'STALE', 'title': 'After'})
        domain = [('case_id', '=', destination['id'])]
        before = artifacts.search_count(domain)
        with self.assertRaisesRegex(ValidationError, '快照'):
            self.ui.workbench_library_generate(destination['id'], library_id, [0], [source.id], destination['revision'])
        self.assertEqual(artifacts.search_count(domain), before)
        self.assertFalse(self.env['meli.optimization.task'].search(domain))

    def test_image_style_priority_and_manual_revision(self):
        from ..domain.library_categories import decide
        observation = dict(category='dress', certainty='clear', evidence=[0])
        self.assertEqual(decide({'title':'Vintage Formal'}, observation, 1)['category'], 'dress')
        self.assertEqual(decide({'title':'Conjunto de pantalones'}, observation, 1)['reason'], 'title_conflict')
        self.assertEqual(decide({'title':'Mini Dress'}, dict(observation, certainty='uncertain'), 1)['category'], 'unknown')
        self.assertEqual(decide({'title':'Falda'}, dict(observation, category='womens_skirt_set'), 1)['category'], 'womens_skirt_set')
        with self.assertRaises(ValueError):
            decide({}, dict(observation, evidence=[1]), 1)
        self.env['ir.config_parameter'].sudo().set_param('meli_optimization.library_style_companies', self.env.company.id)
        entry = self._rated_entry()
        original = entry.payload
        def row():
            return self.ui.workbench_library(filters={'withFacets':True})['rows'][0]
        self.assertEqual(row()['style_key'], 'pending')
        first = row()['style_stamp']
        self.assertTrue(entry._apply_style_observation(first, observation))
        self.assertEqual(row()['style_key'], 'dress')
        with self.assertRaises(ValidationError):
            self.ui.workbench_library_set_style(entry.id, first, 'top')
        self.ui.workbench_library_set_style(entry.id, row()['style_stamp'], 'womens_shorts_set')
        self.assertEqual(row()['style_source'], 'manual')
        self.assertEqual(row()['style_key'], 'pants_set')
        self.assertEqual(entry.style_review['ai']['category'], 'dress')
        self.assertFalse(entry._apply_style_observation(entry._style_stamp(), observation))
        self.assertEqual(entry.payload, original)
        with self.assertRaises(ValidationError):
            self.ui.workbench_library_set_style(entry.id, row()['style_stamp'], 'bogus')

    def test_gallery_style_retry_access_and_stale_results(self):
        from odoo.exceptions import AccessError
        self.env['ir.config_parameter'].sudo().set_param('meli_optimization.library_style_companies', self.env.company.id)
        entry = self._rated_entry()
        stamp = entry._style_stamp()
        self.assertFalse(entry._apply_style_observation(stamp, None))
        self.assertEqual(entry.style_review['attempts'], 1)
        self.assertTrue(entry.style_review['retry_at'])
        with self.assertRaises(AccessError):
            self.ui.with_user(self.env.ref('base.public_user')).workbench_library_set_style(entry.id, stamp, 'dress')
        self.ui.workbench_library_set_style(entry.id, stamp, 'dress')
        self.assertFalse(entry._apply_style_observation(stamp, dict(category='pants', certainty='clear', evidence=[0])))
        self.assertEqual(entry.style_review['category'], 'dress')
        with self.assertRaises(ValidationError):
            self.ui.workbench_library_set_style(entry.id, stamp, 'pants')
        entry._set(dict(collection_archived=True))
        with self.assertRaises(ValidationError):
            self.ui.workbench_library_set_style(entry.id, entry._style_stamp(), 'pants')
