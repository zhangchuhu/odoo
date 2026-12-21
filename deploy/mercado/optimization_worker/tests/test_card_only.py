import base64
import io
import json
from pathlib import Path
import sqlite3
import tempfile
from unittest.mock import Mock, patch
import unittest

from PIL import Image

from optimization_worker.term_search import run_term
from optimization_worker.card_only import evidence, progress
from optimization_worker.shein_navigation_failure import record


class CardOnlyTests(unittest.TestCase):
    def exercise(self, platform, rounds=False):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        ledger = Path(folder.name)/'ledger.sqlite'
        db = sqlite3.connect(ledger)
        self.addCleanup(db.close)
        terms = ['dress', 'set', 'top']
        config = dict(platform=platform,card_only=True,min_sold=500,min_reviews=50,min_rating=4.1,
                      sales_known_target=30,visual_limit=15,result_limit=10)
        if rounds:
            config.pop('visual_limit')
            config.update(homepage_rounds=True,result_limit=2)
        key = ('request','digest',1)
        import hashlib
        def save_viewport(raw):
            name=hashlib.sha256(raw).hexdigest()+'.jpg'
            (Path(folder.name)/name).write_bytes(raw)
            return name
        def advance(data=None):
            return run_term(db,key,terms,config,data,lambda:True,save_viewport,tiers=terms)
        first = advance()
        buffer = io.BytesIO()
        Image.new('RGB',(160,120)).save(buffer,format='JPEG')
        mercado = platform=='mercado-libre-mx'
        page = 'https://listado.mercadolibre.com.mx/dress' if mercado else 'https://us.shein.com/pdsearch/dress/'
        rows = []
        for i in range(1,36 if rounds else 31):
            pid = ('MLM' if mercado else '')+str(i)
            card = dict(query='dress',product_id=pid,rank=i,bbox=[1,2,80,80],title='Dress',is_ad=False,
                        sales_text='500 vendidos' if mercado else '500 sold',
                        thumbnail_url='https://http2.mlstatic.com/abc.jpg' if mercado else 'https://img.ltwebstatic.com/abc.jpg',
                        url=f'https://articulo.mercadolibre.com.mx/MLM-{i}-dress' if mercado else f'https://us.shein.com/Dress-p-{i}.html',
                        card_metrics={'rating_display':'4.2'} if mercado else {'reviews_display':'50'})
            if rounds:
                card['card_metrics'] = {'reviews_display':'0'}
            card['card_metrics']['price_display']='$129.90'
            if mercado:
                card['thumbnail_bbox']=[5,5,64,64]
            rows.append(card)
        if rounds:
            # A card can expose a usable image and sales but no optional metrics.
            rows[33].pop('card_metrics')
            self.assertIsNotNone(evidence(dict(rows[0],card_metrics=None),config))
        else:
            self.assertIsNone(evidence(dict(rows[0],card_metrics={}),config))
        self.assertIsNone(evidence(dict(rows[0],sales_text='499 vendidos' if mercado else '499 sold'),config))
        packet = dict(term_id=first['term_id'],first_batch=0,final_count=1,reason='target',batches=[
            dict(screenshot=base64.b64encode(buffer.getvalue()).decode(),observation=dict(
                search_query='dress',page_url=page,operation_id=first['term_id'],observations=rows+[rows[0]]))])
        if rounds:
            # Missing sales is ineligible even if all the other fields were observed.
            unknown = dict(rows[-1],product_id='MLM99' if mercado else '99',
                           url=rows[-1]['url'].replace('35','99'))
            unknown.pop('sales_text')
            packet['batches'][0]['observation']['observations'].append(unknown)
            packet['reason'] = 'batch_ready'
            packet['batches'][0]['observation']['next_y'] = 500
        step = advance(packet)
        self.assertEqual((step['stage'],step['product_id'],step['known_products']),('visual',rows[0]['product_id'],len(rows)))
        self.assertEqual(advance(packet),step)
        self.assertEqual(db.execute('SELECT count(*) FROM card_v3_queue').fetchone(),(1 if rounds else 15,))
        details = [json.loads(body) for body, in db.execute('SELECT body FROM card_v3_details ORDER BY ordinal')]
        event = dict(identity=platform+':'+step['product_id'],stage='visual',code='content_unavailable',
                     duration_ms=0,attempt_id='aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa')
        for _ in range(2):
            self.assertEqual(record(db,key,event,[],details,details,0,config,'photos'),'skipped')
        db.commit()
        self.assertEqual(advance()['product_id'],rows[1]['product_id'])
        self.assertEqual(db.execute('SELECT count(*) FROM card_v3_queue').fetchone(),(2 if rounds else 16,))
        from optimization_worker.visual_candidate import VisualCandidate
        from optimization_worker.visual_v3_finalize import build_result, snapshot_evidence
        import hashlib
        primary=dict(category='dress',components='one_piece',length='long',shoulders='regular',structure='one_piece',
                     silhouette='a_line',fit='loose',sleeve_length='short')
        plan=dict(platform=platform,strategy='card-home-v4' if mercado else 'shein-home-v1',category='dress',
                  design_profile=dict(primary=primary,secondary=['lace'],styles=['boho'],occasions=[]))
        claim=dict(id=1,snapshot_id=2,company_id=3,input_hash='hash')
        review=VisualCandidate(ledger,key,plan,config,claim)
        store=Mock(files=Path(folder.name))
        def save(raw):
            path=store.files/(hashlib.sha256(raw).hexdigest()+'.jpg')
            path.write_bytes(raw)
            return str(path)
        store._file.side_effect=save
        raw=buffer.getvalue()
        with patch('optimization_worker.gallery_download.fetch_verified_source',return_value=raw) as fetch:
            for _ in range(2):
                review.stage_card_photo(store,lambda:True)
            if mercado:
                fetch.assert_not_called()
            else:
                fetch.assert_called_once_with(rows[1]['thumbnail_url'],platform,card_thumbnail=True)
        image=review.status(store,folder.name)['images'][0]
        verdict=dict(submission_id='card-photo-test',receipts=[image['receipt']],candidate_primary=primary,
                     secondary=['lace'],styles=['boho'],occasions=[],features=['lace'])
        if rounds:
            verdict['candidate_primary'] = dict(primary,category='other')
        with patch('optimization_worker.collector_cli.validate_source'):
            saved=review.submit(verdict,store,lambda:True)
            self.assertEqual(review.submit(verdict,store,lambda:True),saved)
        with patch('optimization_worker.gallery_download.fetch_verified_source',return_value=raw), patch('optimization_worker.collector_cli.validate_source'):
            for index in range(1,33 if rounds else 15):
                self.assertEqual(advance()['stage'],'visual')
                review.stage_card_photo(store,lambda:True)
                current=review.status(store,folder.name)['images'][0]
                if rounds and index >= 31:
                    verdict['candidate_primary'] = primary
                review.submit(dict(verdict,submission_id=f'card-photo-test-{index}',receipts=[current['receipt']]),store,lambda:True)
        final=advance()
        if rounds:
            self.assertEqual((final['stage'],final['end_reason']),('round_end','result_limit_reached'))
            self.assertEqual(advance(packet)['stage'],'round_end')
            from optimization_worker.card_sales_v3_pipeline import progress as checkpoint_progress
            counters=checkpoint_progress(db,key,platform=platform,threshold=500,homepage_only=True,homepage_rounds=True)
            self.assertEqual(counters['selected_per_query'],[2,None,None])
            self.assertEqual(counters['visual_done'],33)
            self.assertEqual(counters['visual_threshold_passed'],2)
            result=build_result(db,key,review.scope,plan,config,'2026-12-04T00:00:00Z',lambda name,sha:raw)
            self.assertEqual([(c['item_id'],c['review_count']) for c in result['candidates']],
                             [(rows[32]['product_id'],0),(rows[33]['product_id'],None)])
            from optimization_worker.homepage_gallery import checkpoint
            sealed = checkpoint(db,key,terms,config,lambda:True)
            self.assertEqual(sealed,dict(index=0,final=True,reason='result_limit_reached',evidence_key=''))
            archive = snapshot_evidence(db,key,review.scope,plan,result,'task',direct=True,homepage_rounds=True)
            proof = archive['v3_observations']
            self.assertEqual(len(proof['checkpoint_sha256']),64)
            self.assertEqual(len(proof['photos']),2)
            self.assertEqual(sum(len(batch['cards']) for batch in proof['batches']),2)
            self.assertEqual(progress(db,key,config),dict(seen=36,numeric_passed=35,visual_reviewed=33,visual_passed=2))
            return
        self.assertEqual((final['stage'],final['end_reason']),('finished','visual_limit_reached'))
        self.assertEqual(advance(packet)['stage'],'finished')
        result=build_result(db,key,review.scope,plan,config,'2026-12-04T00:00:00Z',lambda name,sha:raw)
        self.assertEqual(len(result['candidates']),15)
        self.assertEqual({item['item_id'] for item in result['candidates']},{item['product_id'] for item in rows[1:16]})
        photo=snapshot_evidence(db,key,review.scope,plan,result,'rec-test',direct=True)['v3_observations']['photos'][0]
        self.assertEqual(photo['primary_image_kind'],'card_thumbnail')
        self.assertEqual(progress(db,key,config),dict(seen=30,numeric_passed=30,visual_reviewed=15,visual_passed=15))
        self.assertIsNone(photo['selected_variant'])
        self.assertEqual(result['candidates'][0]['price_source'],'search_card')

    def test_avif_card_response_decodes_real_format(self):
        from optimization_worker.gallery_download import _card_avif_to_png

        if Image.registered_extensions().get('.avif') != 'AVIF':
            import pillow_avif
        for actual_format in ('AVIF', 'JPEG'):
            with self.subTest(actual_format=actual_format):
                source = io.BytesIO()
                Image.new('RGB', (40, 60), 'purple').save(source, format=actual_format)
                raw = _card_avif_to_png(source.getvalue(), 8 * 1024 * 1024)
                with Image.open(io.BytesIO(raw)) as image:
                    self.assertEqual((image.format, image.size), ('PNG', (40, 60)))
                    image.verify()

    def test_crop_uses_complete_view_of_same_product_and_source(self):
        from optimization_worker.visual_candidate import VisualCandidate
        review=object.__new__(VisualCandidate)
        review.key=('req','digest',1)
        photo=io.BytesIO()
        Image.new('RGB',(200,150)).save(photo,format='JPEG')
        review.photo=Mock(return_value=photo.getvalue())
        card=dict(product_id='MLM1',thumbnail_url='image1',bbox=[2,0,104,145],thumbnail_bbox=[4,0,100,42])
        complete=dict(card,thumbnail_bbox=[4,14,100,100])
        observations=[card,dict(complete,product_id='MLM2'),dict(complete,thumbnail_url='image2')]
        def collect(rows):
            db=Mock()
            db.execute.return_value=[(json.dumps([row]),str(i),'sha',200,150) for i,row in enumerate(rows)]
            return review.card_thumbnail_crop(db,Mock(files='files'),card)
        self.assertIsNone(collect(observations))
        raw=collect(observations+[complete])
        self.assertEqual(Image.open(io.BytesIO(raw)).size,(100,100))
        review.photo.assert_called_once_with('files','3','sha')

    def test_accented_mercado_search_and_sales_groups(self):
        from optimization_worker.direct_search import search_page_matches
        from optimization_worker.card_only import sales_parser
        url='https://listado.mercadolibre.com.mx/pantalon-largo'
        self.assertTrue(search_page_matches(url,'pantalón largo','pantalón largo','mercado-libre-mx'))
        self.assertFalse(search_page_matches(url+'_Desde_51','pantalón largo','pantalón largo','mercado-libre-mx'))
        self.assertEqual(sales_parser('mercado-libre-mx')('+1,200 vendidos'),1200)

    def test_rounds_compare_skirt_and_sleeve_lengths(self):
        from optimization_worker.card_sales_v3 import assess_visual
        for strict in (True,False):
            for category in ('top','skirt','dress','formal_gown'):
                source=dict(category=category,components='one_piece',length='long',shoulders='regular',structure='one_piece',
                            silhouette='a_line',fit='loose',sleeve_length='short')
                def assess(**change):
                    return assess_visual(source,dict(source,**change),[],[],[],[],strict=strict,homepage_rounds=True)['level']
                self.assertEqual(assess(length='short'),'competitor' if category=='top' else 'reject')
                self.assertEqual(assess(sleeve_length='long'),'competitor' if category=='skirt' else 'reject')
                self.assertEqual(assess(length='maxi', sleeve_length='short sleeve'),'competitor')
                self.assertEqual(assess(length=None),'competitor' if category=='top' else 'review')

    def test_v5_skirt_set_lengths(self):
        from optimization_worker.card_sales_v3 import assess_visual
        source=dict(category='womens_skirt_set',components='cropped top and skirt',length='midi',shoulders='regular',
                    structure='two_piece',silhouette='straight',fit='loose',sleeve_length='short')
        def assess(**changes):
            return assess_visual(source,dict(source,**changes),[],[],[],[],rules_version='skirt-set-v5')['level']
        self.assertEqual(assess(components='long top and skirt'),'competitor')
        self.assertEqual(assess(length='maxi'),'reject')
        self.assertEqual(assess(length='below the knee'),'competitor')
        self.assertEqual(assess(sleeve_length='long'),'reject')
        self.assertEqual(assess(sleeve_length=None),'review')

    def test_sales_only_qualification(self):
        for platform, label in [('shein-us','{} sold'),('mercado-libre-mx','+{} vendidos')]:
            config=dict(platform=platform,homepage_rounds=True,min_sold=100,min_reviews=20,min_rating=4.1)
            card=dict(product_id='1',url='test',title='test',thumbnail_url=(
                'https://img.ltwebstatic.com/a.jpg' if platform=='shein-us' else 'https://http2.mlstatic.com/a.jpg'))
            for sales in (None,99,100,1000):
                for reviews in (None,0,19,20,100):
                    observation=dict(card,sales_text=label.format(sales) if sales else None)
                    if reviews is not None:
                        observation.update(card_metrics=dict(reviews_display=str(reviews),rating_display='1'))
                    proof=evidence(observation,config)
                    self.assertEqual(proof is not None, sales in (100,1000))
                    if proof:
                        self.assertEqual(proof[0]['reviews_display'],None if reviews is None else str(reviews))

    def test_homepage_rounds(self):
        for platform in ('mercado-libre-mx','shein-us'):
            with self.subTest(platform=platform):
                self.exercise(platform,rounds=True)

    def test_mercado(self):
        self.exercise('mercado-libre-mx')

    def test_shein(self):
        self.exercise('shein-us')
