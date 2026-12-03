import io
import sqlite3
import unittest
from PIL import Image
from optimization_worker.direct_search import run_search


class DirectSearchTests(unittest.TestCase):
    def test_first_batch_freezes_and_replays(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        buf = io.BytesIO()
        Image.new('RGB', (120,120)).save(buf, 'JPEG')
        raw = buf.getvalue()
        scope = ('request','digest',1)
        def run(data=None):
            return run_search(db, scope, ['dress','gown','skirt'], {'min_sold':101,'sales_known_target':30},data,
                              lambda: True,lambda _: 'photo.jpg')
        step = run()
        obs = dict(operation_id=step['operation_id'],search_query='dress',page_url='https://us.shein.com/pdsearch/dress/',
                   observations=[dict(query='dress',product_id=str(i),url=f'https://us.shein.com/Dress-p-{i}.html',
                                      rank=i,bbox=[1,2,10,10],sales_text='200 sold',is_ad=False,title='Dress') for i in range(1,31)])
        payload = (step['operation_id'],obs,raw)
        with self.assertRaises(ValueError):
            run((step['operation_id'],dict(obs,search_query='other'),raw))
        self.assertEqual(run(payload)['stage'],'detail')
        self.assertEqual(run(payload)['known_products'],30)
        self.assertEqual(db.execute('select count(*) from card_v3_batches').fetchone()[0],1)

    def test_second_page_deduplicates_and_stops_at_thirty(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        buf = io.BytesIO()
        Image.new('RGB',(160,120)).save(buf,'JPEG')
        def run(data=None):
            return run_search(db,('r','d',3),['dress','gown','skirt'],
                              {'min_sold':101,'sales_known_target':30},data,lambda:True,lambda _: 's.jpg')
        def batch(step, ids, page):
            obs = dict(operation_id=step['operation_id'],search_query='dress',page_url='https://us.shein.com/pdsearch/dress/?page='+str(page),
                       observations=[dict(query='dress',product_id=str(i),url=f'https://us.shein.com/Dress-p-{i}.html',
                                          rank=j+1,bbox=[1,2,10,10],sales_text='200 sold',is_ad=False,title='Dress') for j,i in enumerate(ids)])
            return (step['operation_id'],obs,buf.getvalue())
        first = batch(run(),range(1,22),1)
        step = run(first)
        self.assertEqual((step['stage'],step['known_products']),('search',21))
        step = run(batch(step,range(19,30),2))
        self.assertEqual(step['known_products'],29)
        self.assertEqual(run(first),step)
        step = run(batch(step,[29,30],2))
        self.assertEqual((step['stage'],step['known_products']),('detail',30))

    def test_verified_no_results_advance_and_expand(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        buf=io.BytesIO()
        Image.new('RGB',(120,120)).save(buf,'JPEG')
        initial=['dress','gown','skirt']
        def run(data=None):
            return run_search(db,('r','d',1),initial,{'min_sold':101,'sales_known_target':30},data,lambda:True,
                              lambda _: 's.jpg',lambda used: ['frock'] if 'frock' not in used else [])
        step=run()
        for term in [*initial,'frock']:
            self.assertEqual(step['query'],term)
            obs=dict(operation_id=step['operation_id'],page_url=f'https://us.shein.com/pdsearch/{term}/',
                     search_query=term,observations=[],no_results=True)
            step=run((step['operation_id'],obs,buf.getvalue()))
        self.assertEqual(step['end_reason'],'terms_exhausted')
