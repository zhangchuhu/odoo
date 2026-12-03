import json
import sqlite3
import unittest
from optimization_worker.card_sales_v3_pipeline import initialize_pipeline
from optimization_worker.direct_detail import process

class DirectDetailTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        initialize_pipeline(self.db)
        self.scope = ('request', 'digest', 1)
        self.config = dict(min_sold=500, min_reviews=16, min_rating=4.1, visual_limit=15)
        self.db.execute('INSERT INTO card_v3_meta VALUES (?,?,?,NULL)', self.scope)
        for i, pid in enumerate(('123','456')):
            card = dict(product_id=pid,url=f'https://us.shein.com/Item-p-{pid}.html',sales_text='500+ sold')
            self.db.execute('INSERT INTO card_v3_queue VALUES (?,?,?,?,?,?)', (*self.scope,i,pid,json.dumps(card)))
        self.db.commit()

    def run_step(self, data=None):
        return process(self.db,self.scope,self.config,data,lambda:True)

    def test_save_and_replay(self):
        step = self.run_step()
        obs = dict(status='ok', read_id='389279fd-9a73-489d-a221-413be2bf1417', product_id='123',
                   detail_url='https://us.shein.com/Item-p-123.html',title='Skirt',reviews_display='100+',rating_display='4.71',price_observation=None,listed_at=None)
        data = dict(operation_id=step['operation_id'], observation=obs)
        self.assertEqual(self.run_step(data)['stage'],'visual')
        self.assertEqual(self.run_step(data)['stage'],'visual')
        self.assertEqual(self.db.execute('select count(*) from card_v3_details').fetchone()[0],1)
        with self.assertRaises(ValueError):
            self.run_step(dict(data,observation=dict(obs,title='Different')))

    def test_two_distinct_failed_reads_skip_one_product(self):
        op = self.run_step()['operation_id']
        obs = dict(read_id='389279fd-9a73-489d-a221-413be2bf1417',status='not_ready',product_id='123')
        payload = dict(operation_id=op,observation=obs)
        self.assertEqual(self.run_step(payload)['product_id'],'123')
        self.assertEqual(self.run_step(payload)['product_id'],'123')
        obs = dict(obs,read_id='bfba8697-a554-4a62-8706-610111565c42')
        self.assertEqual(self.run_step(dict(payload,observation=obs))['product_id'],'456')

    def test_expired_lease_rolls_back_failure_receipt(self):
        payload = dict(operation_id=self.run_step()['operation_id'], observation=dict(
            read_id='389279fd-9a73-489d-a221-413be2bf1417',status='not_ready',product_id='123'))
        fences = iter([True, False])
        with self.assertRaises(ValueError):
            process(self.db,self.scope,self.config,payload,lambda:next(fences))
        self.assertEqual(self.run_step(payload)['saved'],'retry')

    def test_blocked_page_preserves_candidate(self):
        payload = dict(operation_id=self.run_step()['operation_id'],observation=dict(
            read_id='389279fd-9a73-489d-a221-413be2bf1417',status='blocked',product_id='123'))
        self.assertEqual(self.run_step(payload)['action'],'wait')
        self.assertEqual(self.run_step()['product_id'],'123')

    def test_navigation_without_reader_has_bounded_idempotent_retry(self):
        step = self.run_step()
        first = dict(operation_id=step['operation_id'],observation=dict(
            read_id=step['navigation_attempt_id'],status='product_unavailable'))
        retry = self.run_step(first)
        self.assertEqual(self.run_step(first),retry)
        self.assertNotEqual(retry['navigation_attempt_id'],step['navigation_attempt_id'])
        second = dict(operation_id=retry['operation_id'],observation=dict(
            read_id=retry['navigation_attempt_id'],status='product_unavailable'))
        self.assertEqual(self.run_step(second)['product_id'],'456')

    def test_visual_skip_still_uses_one_of_the_fifteen_places(self):
        self.config['visual_limit'] = 1
        self.run_step()
        row = dict(identity='123', status='exclude', review_decision='threshold_met')
        self.db.execute('INSERT INTO card_v3_details VALUES (?,?,?,?,?,?)', (*self.scope,0,'123',json.dumps(row)))
        self.db.commit()
        self.assertEqual(self.run_step()['stage'], 'finished')
        from optimization_worker.card_sales_v3_pipeline import visual_budget
        self.assertEqual(visual_budget(self.db, self.scope, {}, self.config), 0)
