import json
import unittest
from optimization_worker.direct_gallery import gallery_event


class DirectGalleryTests(unittest.TestCase):
    def setUp(self):
        self.pid='shein-us:123'
        url='https://us.shein.com/Dress-p-123.html'
        self.row={'order':0,'source':'https://img.ltwebstatic.com/abc.jpg','thumbnail':'https://img.ltwebstatic.com/abc_thumbnail_100x.webp'}
        self.obs=dict(identity=self.pid,detail_url=url,variant=json.dumps([url,[],['Color: Black']]),photos=[self.row])

    def test_shein_shared_thumbnail_preserves_distinct_originals_only(self):
        second = dict(self.row, order=1, source='https://img.sheincdn.com/other.jpg')
        self.obs['photos'].append(second)
        event = gallery_event(self.pid, self.obs)
        self.assertEqual(event['manifest']['images'], [self.row['source'], second['source']])
        self.assertEqual(event['gallery_evidence']['photos'], self.obs['photos'])
        second['source'] = self.row['source'] + '?rev=2'
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            gallery_event(self.pid, self.obs)

    def test_partial_manifest_allows_only_resolved_visual_prefix(self):
        self.obs['photos'].append(dict(self.row,order=1,source=None))
        self.assertEqual(gallery_event(self.pid,self.obs,1)['manifest']['images'],[self.row['source']])
        with self.assertRaises(ValueError): gallery_event(self.pid,self.obs)

    def test_rejects_cross_product_variant_and_untrusted_source(self):
        for change in (dict(identity='shein-us:124'),dict(variant=self.obs['variant'].replace('123','124')),
                       dict(photos=[dict(self.row,source='https://evil.example/other.jpg')])):
            with self.assertRaises(ValueError): gallery_event(self.pid,dict(self.obs,**change))

    def test_visual_photo_uses_current_detail_and_replays_without_fetch(self):
        from contextlib import closing
        from io import BytesIO
        from pathlib import Path
        import sqlite3
        import tempfile
        from unittest.mock import patch
        from PIL import Image
        from optimization_worker.card_sales_v3_pipeline import initialize_pipeline
        from optimization_worker.direct_detail import process
        from optimization_worker.direct_gallery import store_visual_photo
        from optimization_worker.host_session import SessionStore
        from optimization_worker.visual_candidate import VisualCandidate
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            store=SessionStore(folder/'host','test')
            store.files.mkdir(exist_ok=True)
            scope=('r','d',1)
            config=dict(min_sold=500,min_reviews=16,min_rating=4.1,visual_limit=15)
            review=VisualCandidate(folder/'ledger',scope,dict(strategy='shein-home-v1',platform='shein-us'),config,
                dict(id=1,snapshot_id=1,company_id=1,input_hash='abc'))
            url=self.obs['detail_url']
            with closing(sqlite3.connect(review.ledger)) as db:
                initialize_pipeline(db)
                db.execute('INSERT INTO card_v3_meta VALUES (?,?,?,NULL)',scope)
                db.execute('INSERT INTO card_v3_queue VALUES (?,?,?,?,?,?)',(*scope,0,'123',json.dumps(dict(product_id='123',url=url,sales_text='500+ sold'))))
                db.commit()
                step=process(db,scope,config,None,lambda:True)
                detail=dict(read_id='389279fd-9a73-489d-a221-413be2bf1417',status='ok',product_id='123',detail_url=url,title='Dress',
                    reviews_display='100+',rating_display='4.7',price_observation=None,listed_at=None)
                process(db,scope,config,dict(operation_id=step['operation_id'],observation=detail),lambda:True)
            data=dict(identity=self.pid,photo=1,observation=self.obs)
            out=BytesIO()
            Image.new('RGB',(200,300)).save(out,format='JPEG')
            with patch('optimization_worker.direct_gallery.fetch_verified_source',return_value=out.getvalue()) as fetch:
                store_visual_photo(review,store,data,lambda:True)
                store_visual_photo(review,store,data,lambda:True)
                self.assertEqual(fetch.call_count,1)
            self.assertEqual(len(review.status(store,folder)['images']),1)
            with closing(review.open()) as db, db:
                db.execute('DELETE FROM visual_photos')
            self.obs['photos'][0]['source']=None
            with patch('optimization_worker.direct_gallery.fetch_verified_source',return_value=out.getvalue()) as fetch:
                store_visual_photo(review,store,data,lambda:True)
                fetch.assert_called_once_with(self.row['thumbnail'],'shein-us')
            image=review.status(store,folder)['images'][0]
            self.assertEqual(image['image_kind'],'thumbnail')
            self.assertEqual(image['source'],self.row['thumbnail'])
            with self.assertRaises(ValueError):
                gallery_event(self.pid,self.obs)

    def test_two_colors_sharing_first_image_still_require_original_variant(self):
        from optimization_worker.direct_gallery import verify_reviewed_gallery
        record={'collector_evidence':{'v3_observations':{'photos':[dict(identity=self.pid,status='qualified',
                selected_variant=self.obs['variant'],images=[{'source':self.row['source']}])]}}}
        verify_reviewed_gallery(record,gallery_event(self.pid,self.obs))
        red=dict(self.obs,variant=self.obs['variant'].replace('Black','Red'))
        with self.assertRaisesRegex(ValueError,'reviewed variant'):
            verify_reviewed_gallery(record,gallery_event(self.pid,red))

class MercadoCardGallery(unittest.TestCase):
    def test_card_thumbnail_and_selected_variation_match_the_same_gallery(self):
        from optimization_worker.direct_gallery import verify_reviewed_gallery
        identity = 'mercado-libre-mx:MLM123'
        url = 'https://articulo.mercadolibre.com.mx/MLM-123-dress'
        thumb = 'https://http2.mlstatic.com/D_123-I.webp'
        full = 'https://http2.mlstatic.com/D_123-O.jpg'
        variant = [url, [['searchVariation','321']], ['Verde']]
        observed = dict(identity=identity, detail_url=url, variant=json.dumps(variant),
                        photos=[dict(order=0, thumbnail=thumb, source=full)])
        record = dict(context={'snapshot':{'payload':{'collection_mode':'card-only-v1',
                      'collection_config':{'platform':'mercado-libre-mx'}}}},
                      collector_evidence={'v3_observations':{'photos':[dict(identity=identity,
                          status='qualified',images=[{'source':thumb}])]}},
                      collector_pending={'result':{'candidates':[dict(platform='mercado-libre-mx',
                          item_id='MLM123',raw_url=url+'?searchVariation=321')]}})
        verify_reviewed_gallery(record, gallery_event(identity, observed))
        variant[1][0][1]='999'
        with self.assertRaisesRegex(ValueError,'selection'):
            verify_reviewed_gallery(record, gallery_event(identity, dict(observed,variant=json.dumps(variant))))

    def test_product_level_review_can_enter_manifest_without_selected_sku(self):
        from optimization_worker.direct_gallery import reviewed_target
        row = dict(identity='mercado-libre-mx:MLM123', status='qualified',
                   primary_image_kind='card_thumbnail',images=[{'source':'https://http2.mlstatic.com/D_123-I.webp'}])
        self.assertEqual(reviewed_target({'collector_evidence':{'v3_observations':{'photos':[row]}}},row['identity']),
                         (None,row['images'][0]['source']))
