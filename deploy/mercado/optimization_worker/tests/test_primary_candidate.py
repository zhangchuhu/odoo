import json
import unittest

from optimization_worker.domain import normalize_shein_variant


class PrimaryVariantTests(unittest.TestCase):
    url = 'https://us.shein.com/dress-p-123.html'

    def test_variant_is_stable_across_label_order(self):
        one = json.dumps([self.url, [['sku', 'B']], [' Blue ', 'M']])
        two = json.dumps([self.url, [['sku', 'B']], ['M', 'Blue']])
        self.assertEqual(normalize_shein_variant(one, '123'), normalize_shein_variant(two, '123'))
        self.assertNotEqual(normalize_shein_variant(one, '123'), normalize_shein_variant(one.replace('Blue', 'Red'), '123'))

    def test_ambiguous_or_different_product_is_rejected(self):
        for variant in ([self.url, [], []], [self.url.replace('123','124'), [], ['Blue']]):
            with self.assertRaises(ValueError):
                normalize_shein_variant(json.dumps(variant), '123')


class PrimaryDeliveryTests(unittest.TestCase):
    def test_one_verdict_delivered_while_next_candidate_pending_and_lost_reply_reconciled(self):
        import hashlib
        import io
        import tempfile
        from contextlib import closing, nullcontext
        from pathlib import Path
        from types import SimpleNamespace
        from PIL import Image
        from optimization_worker.card_sales_v3_checkpoints import initialize
        from optimization_worker.card_sales_v3_pipeline import initialize_pipeline, record_shein_detail, record_visual_observation
        from optimization_worker.primary_candidate import drain
        from optimization_worker.visual_candidate import VisualCandidate

        primary=dict(category='dress',components='one_piece',length='long',shoulders='regular',
                     structure='one_piece',silhouette='a_line',fit='loose',sleeve_length='short')
        design=dict(primary=primary,secondary=[],styles=[],occasions=[])
        claim=dict(id=1,company_id=2,snapshot_id=3,input_hash='h',lease_epoch=1,shein_collection_policy='primary-v1')
        plan=dict(platform='shein-us',strategy='shein-home-v1',category='dress',design_profile=design)
        config=dict(min_sold=500,min_reviews=50,result_limit=5)
        key=('request','binding',1)
        pid='123'
        identity='shein-us:'+pid
        url='https://us.shein.com/dress-p-123.html'
        source='https://img.sheincdn.com/a.jpg'
        card=dict(product_id=pid,url=url,sales_text='500+ sold',query='dress',rank=1,bbox=[1,1,30,40],
                  is_ad=False,thumbnail_url=source)
        detail=dict(identity=identity,product_id=pid,detail_url=url,reviews_display='51',title='Example')
        variant=json.dumps([url,[],['Blue']])
        with tempfile.TemporaryDirectory() as folder:
            directory=Path(folder)
            def image(fmt):
                stream=io.BytesIO()
                Image.new('RGB',(120,120),'pink').save(stream,format=fmt)
                raw=stream.getvalue()
                digest=hashlib.sha256(raw).hexdigest()
                path=directory/(digest+('.jpg' if fmt=='JPEG' else '.png'))
                path.write_bytes(raw)
                return digest,path.name
            sha,filename=image('PNG')
            shot,screenshot=image('JPEG')
            review=VisualCandidate(directory/'ledger',key,plan,config,claim)
            with closing(review.open()) as db,db:
                initialize(db)
                initialize_pipeline(db)
                db.execute('insert into card_v3_meta values (?,?,?,NULL)',key)
                db.execute('insert into card_v3_queue values (?,?,?,?,?,?)',(*key,0,pid,json.dumps(card)))
                db.execute('insert into card_v3_queue values (?,?,?,?,?,?)',(*key,1,'124',json.dumps(dict(card,product_id='124'))))
                db.execute('insert into card_v3_batches values (?,?,?,?,?,?,?)',(*key,0,1,0,json.dumps([card])))
                db.execute('insert into card_v3_batch_evidence values (?,?,?,?,?,?,?,?,?,?)',(*key,0,1,0,shot,screenshot,120,120))
                record_shein_detail(db,key,0,detail,500,50,fence=lambda:True)
                db.execute('insert into card_v3_detail_observations values (?,?,?,?,?)',(*key,0,json.dumps(detail)))
                decision=record_visual_observation(db,key,0,pid,primary,primary,[],[],[],[],fence=lambda:True)
                meta=dict(detail=detail,source=source,variant=variant,photo=1)
                db.execute('insert into visual_photos (id,scope,ordinal,photo,metadata,sha,file) values (?,?,?,?,?,?,?)',
                           ('token',review.scope,0,1,json.dumps(meta),sha,filename))
                verdict=dict(ordinal=0,identity=identity,classification=decision['level'],status='qualified',
                             images=[dict(receipt='token',source=source,sha256=sha)],saved_at='2026-12-01T01:00:00+00:00')
                db.execute('insert into visual_verdicts values (?,?,?,?,?)',(review.scope,0,'submission','digest',json.dumps(verdict)))
            record=dict(state='prepared',collector_plan=dict(digest=key[1]))
            store=SimpleNamespace(files=directory,inspect=lambda _:record,_db=nullcontext,
                                  _get=lambda *_:record,_put=lambda *_:None)

            class Archive:
                writes=0
                receipt=None
                artifacts={}
                def research_candidate_import_status(self,*args):
                    return self.receipt
                def research_intent(self,*args):
                    return self.artifacts.get(args[-1],{})
                def create_research_artifact(self,claim,request,intent,*,data,mime_type):
                    self.artifacts[intent]=dict(artifact_id=len(self.artifacts)+1,digest=hashlib.sha256(data).hexdigest())
                    return self.artifacts[intent]
                def import_research_candidate(self,claim,request,payload):
                    from optimization_worker.domain import validate_result
                    validate_result('research.bestseller',payload['result'])
                    self.writes+=1
                    self.receipt=dict(library_id=9,gallery_state='primary_only',identity=identity,
                                      primary_sha256=sha,primary_source=source,variant_key=payload['primary_evidence']['variant_key'])
                    raise TimeoutError('response lost after commit')
            archive=Archive()
            self.assertEqual(drain(review,store,archive,lambda:True)[identity]['state'],'unknown')
            confirmed=drain(review,store,archive,lambda:True)[identity]
            self.assertEqual(confirmed['receipt']['library_id'],9)
            self.assertEqual((archive.writes,len(archive.artifacts)),(1,2))
