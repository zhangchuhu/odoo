import hashlib
import io
import sqlite3
import unittest

from PIL import Image

from optimization_worker.direct_search import run_search
from optimization_worker.card_sales_v3_recovery import restore_scope, validate_direct_reads


class DirectRecovery(unittest.TestCase):
    def test_cross_epoch_preserves_batch_retry_and_original_observation(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        scope = ('one','digest1',1)
        target = ('two','digest2',2)
        buf = io.BytesIO()
        Image.new('RGB',(120,120)).save(buf,'JPEG')
        raw = buf.getvalue()
        photo = hashlib.sha256(raw).hexdigest()+'.jpg'
        def search(key,data=None):
            return run_search(db,key,['dress','skirt','gown'],dict(min_sold=100,sales_known_target=30),
                              data,lambda:True,lambda _:photo)
        step = search(scope)
        row = dict(query='dress',product_id='12',url='https://us.shein.com/Red-p-12.html',
                   rank=1,bbox=[1,2,10,10],sales_text='200 sold',is_ad=False,title='Dress')
        obs = dict(operation_id=step['operation_id'],search_query='dress',page_url='https://us.shein.com/pdsearch/dress/?page=2',
                   observations=[row])
        search(scope,(step['operation_id'],obs,raw))
        from optimization_worker.shein_navigation_failure import initialize
        initialize(db)
        db.execute('INSERT INTO shein_navigation_failures VALUES (?,?,?,?,?,?)',(*scope,'attempt','12','retry'))
        check = lambda filename,sha: raw if filename==photo and filename.startswith(sha) else None
        validate_direct_reads(db,scope,check)
        restore_scope(db,scope,target,'plan','plan',authorize=lambda:True,fence=lambda:True,direct=True)
        db.commit()
        self.assertEqual(search(target)['resume_url'],obs['page_url'])
        self.assertNotEqual(search(target)['operation_id'],step['operation_id'])
        with self.assertRaisesRegex(ValueError, 'replay conflict'):
            search(target,(step['operation_id'],obs,raw))
        latest = ('three','digest3',3)
        restore_scope(db,target,latest,'plan','plan',authorize=lambda:True,fence=lambda:True,direct=True)
        db.commit()
        validate_direct_reads(db,latest,check)
        self.assertEqual(search(latest)['known_products'],1)
        self.assertEqual(db.execute('SELECT count(*) FROM shein_navigation_failures WHERE lease_epoch=2').fetchone(),(1,))
        validate_direct_reads(db,target,check)
        db.execute("UPDATE card_v3_batches SET body='[]' WHERE lease_epoch=2")
        with self.assertRaises(ValueError):
            validate_direct_reads(db,target,check)
