import base64
import hashlib
import unittest
from test_ranked_pool import SCOPE,LIVE,setup,pool
from optimization_worker import ranked_rounds as rr
import test_term_search


class Sorts(unittest.TestCase):
    def setUp(self):
        self.db=setup(sorts=list(rr.LABELS),limit=100)
        self.addCleanup(self.db.close)
        self.db.commit()
        self.terms=['dress '+str(i) for i in range(9)]
        self.cfg=dict(ranked_policy=pool.state(self.db,SCOPE)['policy'],platform='shein-us',
                      homepage_rounds=True,full_homepage=True,card_only=True,min_sold=1000,
                      min_reviews=0,result_limit=10,sales_known_target=30)
        self.packet=test_term_search.TermSearchTests()
        self.packet.setUp()
        self.addCleanup(self.packet.doCleanups)

    def step(self,data=None):
        return rr.run(self.db,SCOPE,self.terms[:3],self.cfg,data,LIVE,lambda raw:'photo.jpg',tiers=self.terms)

    def send(self,step,code=None):
        data=self.packet.packet(step,[[12345]],'end')
        batch=data['batches'][0]
        batch['observation'].update(end=True,checkpoint=dict(pagination_visible=True,last_card_visible=True))
        batch['sort_proof']=dict(sort_code=code or step['sort_code'],sort_label=step['sort_label'],round_id=step['term_id'],
                                query=step['query'],page=1,refresh='initial',screenshot_sha=hashlib.sha256(base64.b64decode(batch['screenshot'])).hexdigest())
        return self.step(data)

    def test_refresh_pending_cannot_submit_old_screenshot(self):
        step=self.step()
        data=self.packet.packet(step,[[12345]],'end')
        batch=data['batches'][0]
        batch['observation'].update(end=True,checkpoint=dict(pagination_visible=True,last_card_visible=True))
        batch['sort_proof']=dict(sort_code=step['sort_code'],sort_label=step['sort_label'],round_id=step['term_id'],
            query=step['query'],page=1,refresh='changed',screenshot_sha='0'*64)
        with self.assertRaises(ValueError):
            self.step(data)
        self.assertEqual(self.step()['term_id'],step['term_id'])

    def test_stale_lease_cannot_submit(self):
        step = self.step()
        data = self.packet.packet(step, [[12345]], 'end')
        with self.assertRaisesRegex(ValueError, 'lease'):
            rr.run(self.db,SCOPE,self.terms[:3],self.cfg,data,lambda:False,
                   lambda raw:self.fail('stale write'),tiers=self.terms)
        self.assertEqual(self.step()['term_id'],step['term_id'])
        for table in ('ranked_packets','ranked_rounds','ranked_exposures'):
            self.assertEqual(self.db.execute('SELECT count(*) FROM '+table).fetchone()[0],0)

    def test_nine_terms_twenty_seven_rounds(self):
        step=self.step()
        for index in range(9):
            for code in rr.LABELS:
                self.assertEqual((step['query_index'],step['sort_code']),(index,code))
                step=self.send(step)
        self.assertEqual(step['stage'],'round_end')
        self.assertEqual(self.db.execute('select count(*) from ranked_rounds').fetchone()[0],27)

    def test_two_sort_barrier(self):
        from optimization_worker.domain import homepage_selection as hp
        self.db=setup(k=1, sorts=['popular','rated'], version=hp.VERSION, profile='dress.v1',platform='shein-us',soft=1500,budget=1800)
        self.addCleanup(self.db.close)
        self.db.commit()
        self.cfg.update(result_limit=1,ranked_policy=pool.state(self.db,SCOPE)['policy'])
        self.terms=self.terms[:4]
        first=self.step()
        self.assertEqual(first['sort_code'],'popular')
        second=self.send(first)
        self.assertEqual(second['sort_code'],'rated')
        self.assertEqual(self.step()['term_id'],second['term_id'])
        self.assertEqual(self.send(second)['stage'],'round_end')

    def test_new_policy_deduplicates_both_pages(self):
        from optimization_worker.domain import homepage_selection as hp
        self.db=setup(k=1,sorts=['popular','rated'],version=hp.VERSION,profile='dress.v1',platform='shein-us',soft=1500,budget=1800)
        self.addCleanup(self.db.close)
        self.db.commit()
        self.cfg.update(result_limit=1,ranked_policy=pool.state(self.db,SCOPE)['policy'])
        step=self.step()
        for code, ids in [('popular',[12345,12346]),('rated',[12346,12347])]:
            self.assertEqual(step['sort_code'],code)
            self.assertFalse(pool.items(self.db,SCOPE))
            data=self.packet.packet(step,[ids],'end')
            batch=data['batches'][0]
            obs=batch['observation']
            obs.update(end=True,checkpoint=dict(pagination_visible=True,last_card_visible=True))
            for card in obs['observations']:
                card.update(sales_text='1500 sold',thumbnail_url='https://img.ltwebstatic.com/abc.jpg')
            batch['sort_proof']=dict(sort_code=code,sort_label=step['sort_label'],round_id=step['term_id'],
                query=step['query'],page=1,refresh='initial',screenshot_sha=hashlib.sha256(base64.b64decode(batch['screenshot'])).hexdigest())
            step=self.step(data)
        self.assertEqual(step['stage'],'visual_batch')
        self.assertEqual(len(pool.items(self.db,SCOPE)),3)
        self.assertEqual(len(pool.state(self.db,SCOPE)['audit']),4)

    def test_resume_second_sort(self):
        step=self.send(self.step())
        self.assertEqual(step['sort_code'],'rated')
        self.assertEqual(step['term_id'],self.step()['term_id'])
        with self.assertRaises(ValueError):
            self.send(step,'popular')

    def test_multi_sort_dedup(self):
        step=self.step()
        for _ in range(3):
            data=self.packet.packet(step,[[12345]],'end')
            batch=data['batches'][0]
            obs=batch['observation']
            obs.update(end=True,checkpoint=dict(pagination_visible=True,last_card_visible=True))
            obs['observations'][0].update(sales_text='1500 sold',thumbnail_url='https://img.ltwebstatic.com/abc.jpg')
            batch['sort_proof']=dict(sort_code=step['sort_code'],sort_label=step['sort_label'],round_id=step['term_id'],
                                    query=step['query'],page=1,refresh='initial',screenshot_sha=hashlib.sha256(base64.b64decode(batch['screenshot'])).hexdigest())
            step=self.step(data)
            self.assertEqual(self.step(data),step)
        self.assertEqual(step['stage'],'visual_batch')
        self.assertEqual(len(pool.items(self.db,SCOPE)),1)
        self.assertEqual(self.db.execute('select count(*) from ranked_exposures').fetchone()[0],3)

    def test_cutoff_after_first_sort(self):
        step=self.step()
        saved=pool.state(self.db,SCOPE)
        saved.update(elapsed=1501)
        pool.put(self.db,SCOPE,saved)
        self.db.commit()
        self.assertEqual(self.send(step)['stage'],'round_end')

    def test_single_inflight_before_freeze(self):
        from optimization_worker.term_search import run_term
        db=setup(limit=100)
        self.addCleanup(db.close)
        db.commit()
        config=dict(self.cfg,ranked_policy=pool.state(db,SCOPE)['policy'])
        def one():
            return run_term(db,SCOPE,self.terms[:3],config,None,LIVE,lambda _:None,tiers=self.terms)
        active=one()
        saved=pool.state(db,SCOPE)
        saved.update(elapsed=1501)
        pool.put(db,SCOPE,saved)
        db.commit()
        self.assertEqual(one()['term_id'],active['term_id'])
