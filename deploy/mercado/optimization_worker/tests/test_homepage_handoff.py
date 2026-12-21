import unittest
from optimization_worker import homepage_gallery as gallery
from optimization_worker.ranked_gallery import heartbeat
from optimization_worker.domain import homepage_selection as hp
from test_ranked_pool import setup, pool, SCOPE, LIVE

class Handoff(unittest.TestCase):
    def test_confirmed_counts_only(self):
        order=list('CDAB')
        self.assertEqual(gallery.next_slot(order,2,{'C':'unknown'})['stage'],'reconcile')
        self.assertEqual(gallery.next_slot(order,2,{'C':'failed'})['identity'],'D')
        self.assertEqual(gallery.next_slot(order,2,{'C':'failed','D':'confirmed'})['identity'],'A')
        self.assertEqual(gallery.next_slot(order,2,{'C':'failed','D':'confirmed','A':'confirmed'})['success_ids'],['D','A'])

    def test_skip_needs_registered_failure(self):
        m=dict(k=1,platform='shein-us',order=[[0]*5+[i] for i in ('1','2')])
        skip=dict(identity='shein-us:1',reason='operator_requested',attempts=[])
        self.assertFalse(hp.valid_slot(m,[],[skip],'shein-us:2'))
        skip.update(reason='retry_exhausted',attempts=['a','b'])
        self.assertFalse(hp.valid_slot(m,[],[skip],'shein-us:2'))
        self.assertTrue(hp.valid_slot(m,[],[skip],'shein-us:2',registered={'shein-us:1':['a','b']}))

    def test_three_of_four_on_new_lease(self):
        db=setup(version=hp.VERSION,k=4,soft=1500,budget=1800)
        self.addCleanup(db.close)
        saved=pool.state(db,SCOPE)
        saved.update(frozen=True,order=list('ABCDE'),phase='gallery',confirmed=list('ABC'))
        pool.put(db,SCOPE,saved)
        new=('resume','new-plan',2)
        pool.recover(db,SCOPE,new,saved['policy'],fence=LIVE)
        restored=pool.state(db,new)
        with self.assertRaises(ValueError):
            pool.state(db,SCOPE)
        receipts=dict.fromkeys(restored['confirmed'],'confirmed')
        def route():
            return gallery.next_slot(restored['order'],restored['policy']['k'],receipts)
        self.assertEqual(route(),dict(stage='next',identity='D'))
        receipts['D']='unknown'
        self.assertEqual(route(),dict(stage='reconcile',identity='D'))
        receipts['D']='confirmed'
        self.assertEqual(route(),dict(stage='finished',success_ids=list('ABCD')))

    def test_resume_once(self):
        for soft, budget in ((1500, 1800), (3300, 3600)):
            with self.subTest(budget=budget):
                db = setup(version=hp.VERSION, soft=soft, budget=budget)
                self.addCleanup(db.close)
                state = pool.state(db, SCOPE)
                state['elapsed'] = soft + 10
                pool.put(db, SCOPE, state)
                for _ in range(2):
                    heartbeat(db, SCOPE, 'retry', 3000, fence=LIVE)
                self.assertEqual(pool.state(db, SCOPE)['extension'], 1800)
