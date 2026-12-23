import base64
import hashlib
import unittest
from unittest.mock import patch
from test_shein_round_submit import round_case
from test_visual_ranking import DRESS
from optimization_worker import collector_cli
from optimization_worker.domain import homepage_selection as hp


class Flow(unittest.TestCase):
    def make(self, shortlist=None, limit=1, quick=False):
        from test_shein_four_groups import v5case
        def setup(test):
            case=v5case(test)
            with case.store._db() as db:
                rec=case.store._get(db,case.id)
                payload=rec['context']['snapshot']['payload']
                payload['search_mode']='continuous-v1'
                payload['homepage_selection']=hp.settings('shein-us',{'shein':'dress','shortlist':shortlist}.get)
                if shortlist == 'global-pool-v2':
                    payload['homepage_selection']['k'] = limit
                    if quick:
                        hp.global_pool.configure_text_sales(payload['homepage_selection'])
                case.store._put(db,rec)
            return case
        original = collector_cli.bind_plan
        def bind(store, rid, claim, plan):
            return original(store,rid,claim,dict(plan,ranked_source=dict(DRESS,length='long')))
        with patch.object(collector_cli,'bind_plan',side_effect=bind), patch('test_shein_round_submit.v5case',setup):
            case=round_case(self,limit=limit)
        case.bridge.save_directory=case.root
        return case

    def send(self,case,step,sold):
        packet=case.page(step,sold)
        batch=packet['batches'][0]
        if sold is None:
            packet['reason']='no_results'
            obs=batch['observation']
            obs.pop('end')
            obs.pop('checkpoint')
            obs.update(observations=[],no_results=True)
        self.jpeg=base64.b64decode(batch['screenshot'])
        batch['sort_proof']=dict(sort_code=step['sort_code'],sort_label=step['sort_label'],
            round_id=step['term_id'],query=step['query'],page=1,refresh='initial',
            screenshot_sha=hashlib.sha256(self.jpeg).hexdigest())
        return case.step('search_term_save',packet)

    def global_case(self, sizes, page_size=None):
        from optimization_worker import ranked_pool
        case = self.make('global-pool-v2')
        original = case.page
        def many(step, sold):
            packet = original(step, sold)
            obs = packet['batches'][0]['observation']
            i = step['query_index']
            start = 12345 + 100*i
            obs['observations'] = [dict(obs['observations'][0], product_id=str(start+j), rank=j+1,
                title='Dress', url=f'https://us.shein.com/Dress-p-{start+j}.html',
                is_ad=j>=sizes[i]) for j in range(page_size or sizes[i])]
            return packet
        case.page = many
        key = (case.id,case.store.inspect(case.id)['collector_plan']['digest'],case.claim['lease_epoch'])
        step = case.step()
        for i in range(len(sizes)):
            self.assertEqual((step['query_index'],step['sort_code']), (i,'popular'))
            step = self.send(case,step,1500)
            self.assertEqual(step['sort_code'],'rated')
            self.assertEqual(case.db.execute('SELECT count(*) FROM card_v3_queue').fetchone()[0],0)
            step = self.send(case,step,1500)
        self.assertEqual(step['stage'],'visual_batch')
        case.client.create_research_artifact.assert_not_called()
        state = ranked_pool.state(case.db,key)
        n = min(sum(sizes),50)
        progress=ranked_pool.ranking_progress(case.db,key)
        self.assertEqual(progress['expected'],n)
        self.assertTrue(hp.valid_progress(progress,1,state['policy']))
        self.assertFalse(hp.valid_progress(dict(progress,expected=51),1,state['policy']))
        self.assertEqual(len(state['expected']),n)
        self.assertEqual(len(state['rounds']),len(sizes))
        self.assertEqual(state['reason'],'pool_full' if n==50 else 'terms_exhausted')
        return case,key

    def test_resume_after_popular(self):
        from optimization_worker import ranked_rounds
        for quick in (False, True):
            case = self.make('global-pool-v2',quick=quick)
            self.send(case,case.step(),1500)
            new = self.recover(case)
            target = (new['request_id'],new['collector_plan']['digest'],2)
            step = ranked_rounds.next_sort_round(case.db,target,['dress'],fence=lambda:True)
            self.assertEqual((step['query_index'],step['sort_code']),(0,'rated'))

    def test_sort_receipt_after_epoch_change_and_same_lease_prefix(self):
        from test_term_search import TermSearchTests
        case = self.make('global-pool-v2',quick=True)
        rated = self.send(case,case.step(),1500)
        packets = TermSearchTests()
        packets.setUp()
        self.addCleanup(packets.doCleanups)
        data = packets.packet(rated,[[10001]],'more')
        batch = data['batches'][0]
        batch['observation']['next_y'] = 640
        batch['sort_proof'] = dict(sort_code='rated',sort_label='Top Rated',
            round_id=rated['term_id'],query=rated['query'],page=1,refresh='initial',
            screenshot_sha=hashlib.sha256(base64.b64decode(batch['screenshot'])).hexdigest())
        saved=case.step('search_term_save',data)
        self.assertEqual(saved['receipt']['confirmed'],1)
        self.assertEqual(saved,case.step('search_term_save',data))
        for step in (saved,case.step()):
            self.assertEqual(step['term_id'],rated['term_id'])
            self.assertNotIn('ack_fragment',step)
            self.assertIn('~1~viewport=640~homepage~anchor=10001',step['fragment'])
            self.assertTrue(step['fragment'].endswith('~sort=rated'))

    def test_partial_rated_ack_lost(self):
        from test_term_search import TermSearchTests
        case = self.make('global-pool-v2',quick=True)
        rated = self.send(case,case.step(),1500)
        packets = TermSearchTests()
        packets.setUp()
        self.addCleanup(packets.doCleanups)
        data = packets.packet(rated,[[10001]],'read_failure')
        batch = data['batches'][0]
        batch['observation']['next_y'] = 640
        batch['sort_proof'] = dict(sort_code='rated',sort_label='Top Rated',
            round_id=rated['term_id'],query=rated['query'],page=1,refresh='initial',
            screenshot_sha=hashlib.sha256(base64.b64decode(batch['screenshot'])).hexdigest())
        saved = case.step('search_term_save',data)
        self.assertEqual(case.step('search_term_save',data),saved)
        resume = case.step()
        self.assertEqual((resume['sort_code'],resume['start_batch']),('rated',1))
        self.assertEqual(case.db.execute('SELECT count(*) FROM ranked_packets WHERE sort=?',('rated',)).fetchone()[0],1)
        case.client.create_research_artifact.assert_not_called()
        from optimization_worker import ranked_rounds
        new = self.recover(case)
        target = (new['request_id'], new['collector_plan']['digest'], 2)
        restored = ranked_rounds.next_sort_round(case.db, target, ['dress'], fence=lambda: True)
        self.assertEqual(restored['sort_code'], 'rated')
        from optimization_worker.term_search import WHERE
        reads = case.db.execute('SELECT batch_index FROM shein_direct_search_reads_v1'+WHERE,
                                ranked_rounds.child(target,'rated')).fetchall()
        self.assertEqual(reads, [(0,)])
        self.assertEqual(case.db.execute('SELECT count(*) FROM ranked_packets WHERE sort=?',('rated',)).fetchone()[0],1)

    def test_repeated_anchor_mismatch_restarts_only_incomplete_sort(self):
        from optimization_worker import ranked_pool, ranked_rounds
        from optimization_worker.term_search import WHERE
        from test_term_search import TermSearchTests
        for failures in (['anchor_mismatch'], ['anchor_mismatch','capture_failed'],
                         ['anchor_mismatch','anchor_mismatch']):
            with self.subTest(failures=failures):
                case=self.make('global-pool-v2',quick=True)
                rated=self.send(case,case.step(),1500)
                packets=TermSearchTests()
                packets.setUp()
                self.addCleanup(packets.doCleanups)
                data=packets.packet(rated,[[10001]],'read_failure')
                batch=data['batches'][0]
                batch['observation']['next_y']=640
                batch['sort_proof']=dict(sort_code='rated',sort_label='Top Rated',
                    round_id=rated['term_id'],query=rated['query'],page=1,refresh='initial',
                    screenshot_sha=hashlib.sha256(base64.b64decode(batch['screenshot'])).hexdigest())
                step=case.step('search_term_save',data)
                for code in failures:
                    failed=packets.packet(step,[],'read_failure')
                    failed['diagnostic']=dict(code=code,batch_index=1,scroll_y=0,card_count=5)
                    step=case.step('search_term_save',failed)
                    self.assertTrue(step['receipt']['terminal'])
                source=(case.id,case.store.inspect(case.id)['collector_plan']['digest'],1)
                new=self.recover(case)
                target=(new['request_id'],new['collector_plan']['digest'],2)
                pool=ranked_pool.state(case.db,target)['pool']
                def reads(scope,sort):
                    return case.db.execute('SELECT batch_index FROM shein_direct_search_reads_v1'+WHERE,
                                           ranked_rounds.child(scope,sort)).fetchall()
                self.assertEqual(reads(source,'rated'),[(0,)])
                self.assertEqual(reads(target,'popular'),[(0,)])
                self.assertEqual(ranked_rounds.next_sort_round(case.db,target,['dress'],fence=lambda:True)['sort_code'],'rated')
                restart=failures.count('anchor_mismatch')==2
                self.assertEqual(reads(target,'rated'),[] if restart else [(0,)])
                pools=case.db.execute("SELECT pool FROM ranked_packets WHERE sort='rated'").fetchall()
                self.assertEqual(len(pools),1)
                self.assertEqual(pools[0][0]!=pool,restart)
                terms=[row[0] for row in case.db.execute('SELECT query FROM card_v3_queries'+WHERE+
                    ' ORDER BY query_index',ranked_rounds.child(target,'rated'))]
                config=dict(min_sold=500,ranked_policy=ranked_pool.state(case.db,target)['policy'],
                            search_term_version=5,platform='shein-us',marker_sort=True,
                            full_homepage=True,homepage_rounds=True,card_only=True,sales_known_target=100)
                resumed=ranked_rounds.run(case.db,target,terms,config,None,lambda:True,
                                          lambda _:None,tiers=terms)
                self.assertEqual((resumed['sort_code'],resumed['start_batch']),('rated',0 if restart else 1))
                self.assertEqual('~anchor=' in resumed['fragment'],not restart)

    def test_both_modes_preserve_receipts(self):
        for quick in (False,True):
            case = self.make('global-pool-v2',limit=3,quick=quick)
            step = case.step()
            for index in range(4):
                for sort in ('popular','rated'):
                    self.assertEqual((step['query_index'],step['sort_code']),(index,sort))
                    term = step['term_id']
                    step = self.send(case,step,1500+index*500)
                    self.assertTrue(step['receipt']['terminal'])
                    self.assertEqual(step['receipt']['term_id'],term)
            self.assertEqual(case.db.execute('SELECT count(*) FROM ranked_rounds').fetchone()[0],8)
            if quick:
                self.assertEqual(step.get('round_submission'),'gallery')
            else:
                self.assertEqual(step['stage'],'visual_batch')

    def test_five_batches_before_interruption(self):
        from test_term_search import TermSearchTests
        from optimization_worker import ranked_pool
        case=self.make('global-pool-v2')
        step=case.step()
        packet=TermSearchTests()
        packet.setUp()
        self.addCleanup(packet.doCleanups)
        data=packet.packet(step,[[10001+i] for i in range(5)],'read_failure')
        for i,batch in enumerate(data['batches']):
            batch['observation']['next_y']=(i+1)*640
            batch['sort_proof']=dict(sort_code=step['sort_code'],sort_label=step['sort_label'],
                round_id=step['term_id'],query=step['query'],page=1,refresh='initial',
                screenshot_sha=hashlib.sha256(base64.b64decode(batch['screenshot'])).hexdigest())
        resume=case.step('search_term_save',data)
        self.assertEqual((resume['stage'],resume['sort_code'],resume['start_batch']),('search','popular',5))
        key=(case.id,case.store.inspect(case.id)['collector_plan']['digest'],1)
        self.assertFalse(ranked_pool.items(case.db,key))
        self.assertEqual(case.db.execute('SELECT count(*) FROM card_v3_queue').fetchone()[0],0)
        case.client.create_research_artifact.assert_not_called()

    def test_510_exposures(self):
        from optimization_worker import ranked_pool
        case,key=self.global_case([20,18,12],page_size=85)
        self.assertEqual(ranked_pool.ranking_progress(case.db,key)['exposures'],510)

    def test_fill_across_terms(self):
        for sizes in ([55],[36,25],[20,18,12],[8,10,9,6]):
            with self.subTest(sizes=sizes):
                self.global_case(sizes)

    def test_first_seen_before_quota_split(self):
        from optimization_worker import ranked_pool
        case,key = self.global_case([55])
        rows=ranked_pool.items(case.db,key)
        self.assertEqual([r['first_seen'] for r in rows],list(range(1,51)))

    def test_shein_search_leaves_five_minutes_for_gallery(self):
        from optimization_worker import ranked_pool
        for quick in (False, True):
            for elapsed, expected in ((3299, 'search'), (3300, 'paused')):
                with self.subTest(quick=quick, elapsed=elapsed):
                    case = self.make('global-pool-v2', quick=quick)
                    first = case.step()
                    key = (case.id, case.store.inspect(case.id)['collector_plan']['digest'],
                           case.claim['lease_epoch'])
                    with case.db:
                        saved = ranked_pool.state(case.db, key)
                        saved.pop('tick', None)
                        ranked_pool.put(case.db, key, dict(saved, elapsed=elapsed))
                    next_step = self.send(case, first, 1500)
                    self.assertEqual(next_step['stage'], expected)
                    if expected == 'search':
                        self.assertEqual(next_step['sort_code'], 'rated')
                    else:
                        self.assertEqual(next_step['reason'], 'ranked_budget_exhausted')

    def test_shein_gallery_shares_one_hour_and_resumes_once(self):
        from optimization_worker import ranked_gallery, ranked_pool
        for quick in (False, True):
            with self.subTest(quick=quick):
                case = self.make('global-pool-v2', quick=quick)
                case.step()
                key = (case.id, case.store.inspect(case.id)['collector_plan']['digest'],
                       case.claim['lease_epoch'])
                with case.db:
                    saved = ranked_pool.state(case.db, key)
                    saved.update(phase='gallery', elapsed=3299, tick=1000)
                    ranked_pool.put(case.db, key, saved)
                    def expired(now, marker=None):
                        return ranked_gallery.heartbeat(case.db, key, marker, now, fence=lambda: True)
                    self.assertFalse(expired(1300))
                    self.assertTrue(expired(1301))
                    self.assertFalse(expired(1301, 'resume'))
                    self.assertFalse(expired(1600, 'resume'))
                    self.assertTrue(expired(1601, 'resume'))

    def test_resume_after_43(self):
        from optimization_worker import ranked_pool
        case,key = self.global_case([50])
        with patch('optimization_worker.gallery_download.fetch_verified_source',return_value=self.jpeg):
            for i in range(43):
                batch=case.bridge.call(case.id,'visual_batch_next',{})['visual']
                item,=batch['items']
                item.pop('path')
                item.update(features=dict(DRESS,length='long'),differences=[])
                case.bridge.call(case.id,'visual_batch_save',batch)
                self.assertEqual(case.step()['stage'],'visual_batch')
        with case.db:
            state=ranked_pool.state(case.db,key)
            ranked_pool.put(case.db,key,dict(state,elapsed=3301))
        self.assertEqual(case.step()['stage'],'paused')
        new=self.recover(case)
        target=(new['request_id'],new['collector_plan']['digest'],2)
        saved=ranked_pool.state(case.db,target)
        self.assertEqual(saved['extension'],1800)
        self.assertEqual(saved['pool_digest'],state['pool_digest'])
        self.assertEqual([r['identity'] for r in ranked_pool.items(case.db,target) if 'score' not in r],
                         state['expected'][43:])
        with self.assertRaises(ValueError):
            ranked_pool.state(case.db,key)

    def test_early_full_reserve(self):
        case,key = self.global_case([60])
        with patch('optimization_worker.gallery_download.fetch_verified_source',return_value=self.jpeg):
            for i in range(50):
                batch=case.bridge.call(case.id,'visual_batch_next',{})['visual']
                item,=batch['items']
                item.pop('path')
                item.update(features=dict(DRESS,length='long',silhouette='straight',closure='zip',
                                          texture='satin' if i<49 else 'lace'),differences=[])
                case.bridge.call(case.id,'visual_batch_save',batch)
                if i<49:
                    self.assertEqual(case.step()['stage'],'visual_batch')
                    case.client.create_research_artifact.assert_not_called()
        self.assertEqual(case.step()['round_submission'],'gallery')
        pending=case.store.inspect(case.id)['collector_pending']
        self.assertTrue(pending['homepage_round']['final'])
        m=pending['result']['ranking_manifest']
        self.assertEqual((len(m['rounds']),len(m['reserve_ids'])),(1,50))
        self.assertEqual(m['order'][0][5],m['rounds'][0]['expected'][-1])
        self.assertTrue(hp.valid_manifest(m,7,case.claim['id'],case.claim['snapshot_id'],1))
        self.assertTrue(hp.can_finish(m,1))
        self.assertFalse(hp.can_finish(m,0))

    def test_last_term_first_place(self):
        case,key = self.global_case([1,1,1,1])
        with patch('optimization_worker.gallery_download.fetch_verified_source',return_value=self.jpeg):
            for i in range(4):
                batch=case.bridge.call(case.id,'visual_batch_next',{})['visual']
                item,=batch['items']
                item.pop('path')
                item.update(features=dict(DRESS,length='long',texture='lace' if i==3 else 'satin'),differences=[])
                case.bridge.call(case.id,'visual_batch_save',batch)
                if i<3:
                    self.assertEqual(case.step()['stage'],'visual_batch')
                    case.client.create_research_artifact.assert_not_called()
        self.assertEqual(case.step()['round_submission'],'gallery')
        pending=case.store.inspect(case.id)['collector_pending']
        result=pending['result']
        m=result['ranking_manifest']
        self.assertEqual(m['order'][0][0],3)
        self.assertTrue(hp.valid_manifest(m,7,case.claim['id'],case.claim['snapshot_id'],1))
        proof=pending['data']['v3_observations']['homepage_proof']
        self.assertTrue(hp.check_proof(m,proof,terms=[g[0]['query'] for g in proof],candidates=result['candidates']))
        self.assertTrue(all(hp.valid_ranked_item(r) and hp.bound_item(m,r) for r in result['candidates']))
        self.assertFalse(hp.check_proof(m,proof[:-1]))
        self.assertFalse(hp.check_proof(dict(m,pool_digest='0'*64),proof))

    def test_exhausted_and_empty(self):
        case = self.make('global-pool-v2')
        step = case.step()
        for _ in range(4):
            step = self.send(case,self.send(case,step,None),None)
        self.assertEqual(step['reason'],'homepage_no_candidates')
        case.client.create_research_artifact.assert_not_called()

    def test_20_of_161(self):
        from optimization_worker import ranked_pool
        case = self.make(hp.shortlist.VERSION)
        original = case.page
        def many(step, sold):
            packet = original(step,sold)
            obs = packet['batches'][0]['observation']
            start, stop = (0,80) if step['sort_code']=='popular' else (80,161)
            obs['observations'] = [
                dict(obs['observations'][0], product_id=str(i+12345), rank=i-start+1,
                     title='A-line lace dress' if i==stop-1 else 'Dress',
                     url=f'https://us.shein.com/Dress-p-{i+12345}.html')
                for i in range(start,stop)]
            return packet
        case.page = many
        step = self.send(case,case.step(),1500)
        self.assertEqual(step['sort_code'],'rated')
        self.assertEqual(case.db.execute('SELECT count(*) FROM ranked_items').fetchone()[0],0)
        self.assertEqual(self.send(case,step,1500)['stage'],'visual_batch')
        record = case.store.inspect(case.id)
        key = (case.id,record['collector_plan']['digest'],case.claim['lease_epoch'])
        state = ranked_pool.state(case.db,key)
        self.assertEqual(len(state['audit']),161)
        self.assertEqual(len(state['expected']),20)
        self.assertEqual(len(ranked_pool.items(case.db,key)),20)
        self.assertEqual(state['expected'][-1],'12505')
        self.assertEqual(state['shortlist_counts']['excluded'],141)
        progress = ranked_pool.ranking_progress(case.db,key)
        self.assertTrue(hp.valid_progress(progress,1,state['policy']))
        self.assertFalse(hp.valid_progress(progress,1))
        progress['shortlist_counts']['by_sort']['rated']['page']=True
        self.assertFalse(hp.valid_progress(progress,1,state['policy']))
        self.assertEqual(sum(r[4]=='page' for r in state['picks']),4)

    def test_pause_is_persisted_and_can_resume_without_recollecting(self):
        import sqlite3
        from optimization_worker import ranked_pool
        case = self.make()
        step = self.send(case,case.step(),1500)
        self.assertEqual(self.send(case,step,1500)['stage'],'visual_batch')
        record = case.store.inspect(case.id)
        key = (case.id,record['collector_plan']['digest'],case.claim['lease_epoch'])
        with sqlite3.connect(case.path) as db:
            state = ranked_pool.state(db,key)
            state['elapsed'] = 3301
            ranked_pool.put(db,key,state)
        self.assertEqual(case.step()['stage'],'paused')
        before = case.store.inspect(case.id)
        self.assertEqual((before['state'],before['reason']),('waiting','homepage_budget_exhausted'))
        self.assertFalse(case.client.create_research_artifact.called)
        with sqlite3.connect(case.path) as db:
            self.assertNotIn('tick',ranked_pool.state(db,key))
            target = ('next','new',key[2]+1)
            ranked_pool.recover(db,key,target,state['policy'],fence=lambda:True, resume_budget=True)
            resumed = ranked_pool.state(db,target)
            self.assertEqual(resumed['extension'],1800)
            self.assertEqual(resumed['expected'],state['expected'])

    def test_four_empty_groups(self):
        case=self.make()
        for i in range(4):
            first=case.step()
            self.assertEqual((first['sort_code'],first['query_index']),('popular',i))
            second=self.send(case,first,1)
            self.assertEqual(second['sort_code'],'rated')
            step=self.send(case,second,1)
            self.assertEqual(step['round_submission'],'continue' if i<3 else 'complete')
        self.assertEqual(case.client.create_research_artifact.call_count,4)

    def test_verified_empty_both_sorts(self):
        case=self.make()
        step=self.send(case,self.send(case,case.step(),None),None)
        self.assertEqual(step['round_submission'],'continue')
        self.assertEqual(case.step()['query_index'],1)

    def test_unavailable_is_terminal(self):
        case=self.make()
        self.send(case,self.send(case,case.step(),1500),1500)
        from optimization_worker.visual_candidate import ThumbnailUnavailable,VisualCandidate
        with patch.object(VisualCandidate,'stage_card_photo',side_effect=ThumbnailUnavailable) as stage:
            case.bridge.call(case.id,'visual_batch_next',{})
            self.assertEqual(stage.call_count,2)
        self.assertEqual(case.step()['round_submission'],'continue')

    def test_budget_expires_before_reservation(self):
        import sqlite3
        from optimization_worker import ranked_pool
        case=self.make()
        self.send(case,self.send(case,case.step(),1500),1500)
        key=(case.id,case.store.inspect(case.id)['collector_plan']['digest'],case.claim['lease_epoch'])
        with sqlite3.connect(case.path) as db:
            state=ranked_pool.state(db,key)
            ranked_pool.put(db,key,dict(state,elapsed=3301))
        with patch('optimization_worker.gallery_download.fetch_verified_source',return_value=self.jpeg):
            case.bridge.call(case.id,'visual_batch_next',{})
        self.assertEqual(case.store.inspect(case.id).get('reason'),'homepage_budget_exhausted')
        with sqlite3.connect(case.path) as db:
            self.assertNotIn('reservation',ranked_pool.state(db,key))

    def test_expired_sealed_pool_stops_before_scoring(self):
        case,key=self.global_case([50])
        with case.db:
            case.db.execute("UPDATE shein_direct_search_reads_v1 SET observed_at='2020-01-01T00:00:00+00:00'")
        with patch('optimization_worker.gallery_download.fetch_verified_source',return_value=self.jpeg) as fetch:
            result=case.bridge.call(case.id,'visual_batch_next',{})['visual']
            self.assertEqual(result.get('reason'),'homepage_pool_expired')
            self.assertEqual(case.store.inspect(case.id)['state'],'waiting')
            fetch.assert_not_called()

    def test_expired_first_page(self):
        from optimization_worker import ranked_pool, ranked_rounds
        case=self.make('global-pool-v2')
        step=self.send(case,self.send(case,case.step(),1500),1500)
        step=self.send(case,step,1500)
        key=(case.id,case.store.inspect(case.id)['collector_plan']['digest'],1)
        with case.db:
            case.db.execute("UPDATE shein_direct_search_reads_v1 SET observed_at='2020-01-01T00:00:00+00:00' "
                            "WHERE plan_digest=? AND query_index=0",(ranked_rounds.child(key,'rated')[1],))
        new=self.recover(case)
        target=(new['request_id'],new['collector_plan']['digest'],2)
        self.assertEqual(ranked_pool.state(case.db,target)['term'],0)
        self.assertEqual(ranked_rounds.next_sort_round(case.db,target,['q','q2'],fence=lambda:True)['sort_code'],'rated')
        self.assertEqual(case.db.execute("SELECT count(*) FROM ranked_rounds WHERE pool=? AND sort='popular'",
                          (ranked_pool.state(case.db,target)['pool'],)).fetchone()[0],2)

    def test_second_term_browser_loss(self):
        from optimization_worker import ranked_pool, ranked_rounds
        case=self.make('global-pool-v2')
        step=self.send(case,self.send(case,case.step(),1500),1500)
        self.send(case,step,1500)
        new=self.recover(case)
        target=(new['request_id'],new['collector_plan']['digest'],2)
        self.assertEqual(ranked_pool.state(case.db,target)['term'],1)
        self.assertEqual(ranked_rounds.next_sort_round(case.db,target,['q','q2'],fence=lambda:True)['sort_code'],'rated')
        self.assertEqual(len(ranked_pool.items(case.db,target)),1)

    def test_stale_current_term_requires_recapture(self):
        from datetime import datetime,timezone,timedelta
        case=self.make()
        step=self.send(case,case.step(),1)
        with case.db:
            case.db.execute('UPDATE shein_direct_search_reads_v1 SET observed_at=?',
                            ((datetime.now(timezone.utc)-timedelta(hours=25)).isoformat(),))
        response=self.send(case,step,1)
        self.assertEqual(response.get('reason'),'homepage_evidence_expired')
        self.assertEqual(case.store.inspect(case.id)['state'],'waiting')
        case.client.create_research_artifact.assert_not_called()
        new=self.recover(case)
        from optimization_worker import ranked_pool,ranked_rounds
        key=(new['request_id'],new['collector_plan']['digest'],2)
        self.assertEqual(ranked_pool.state(case.db,key)['term'],0)
        self.assertEqual(ranked_rounds.next_sort_round(case.db,key,['dress'],fence=lambda:True)['sort_code'],'popular')

    def test_second_term_resume(self):
        case=self.make()
        self.assertEqual(self.send(case,self.send(case,case.step(),1),1)['round_submission'],'continue')
        self.assertEqual(case.step()['query_index'],1)
        new=self.recover(case)
        src=case.store.inspect(case.id)
        self.assertEqual(new['completed_homepage_gallery'],src['completed_homepage_gallery'])
        self.assertNotIn('auto_round',new)
        self.assertEqual(case.client.create_research_artifact.call_count,1)

    def recover(self,case):
        from optimization_worker.prepared_search_recovery import restore_search_checkpoint
        from optimization_worker.tab_receipt_store import TabReceiptStore
        src=case.store.inspect(case.id)
        claim=dict(case.claim,lease_epoch=2,lease_token='new')
        target='c'+case.id[1:]
        case.context['snapshot']['payload']=src['context']['snapshot']['payload']
        case.store.enqueue(target,'research.bestseller',claim['payload'],case.context)
        def permit(method,path,params):
            params.pop('lease_token')
            return dict(params,allowed=True,snapshot_id=claim['snapshot_id'],input_hash=claim['input_hash'])
        case.client.request.side_effect=permit
        runs=[dict(claim=case.claim,done=True,request_id=case.id)]
        self.assertTrue(restore_search_checkpoint(TabReceiptStore(str(case.path)),case.store,runs,
                                                 case.client,target,claim,lambda:True))
        return case.store.inspect(target)

    def test_quick_refills_only_after_complete_sort_pair(self):
        case=self.make('global-pool-v2',limit=3,quick=True)
        step=case.step()
        for i in range(4):
            self.assertEqual((step['query_index'],step['sort_code']),(i,'popular'))
            step=self.send(case,step,1500+i*500)
            self.assertEqual(step['sort_code'],'rated')
            step=self.send(case,step,1500+i*500)
        self.assertEqual(step.get('round_submission'),'gallery')
        pending=case.store.inspect(case.id)['collector_pending']
        result=pending['result']
        m=result['ranking_manifest']
        self.assertEqual([r[5] for r in m['order']],['12348','12347','12346','12345'])
        self.assertTrue(hp.valid_manifest(m,7,case.claim['id'],case.claim['snapshot_id'],3))
        self.assertTrue(hp.check_proof(m,pending['data']['v3_observations']['homepage_proof'],candidates=result['candidates']))
        from optimization_worker.domain import ranked_history
        fail=dict(identity='shein-us:12348')
        replay=ranked_history.replay(m,[('homepage_failure',dict(fail,attempt_id=i)) for i in ('a','b')])
        self.assertEqual(replay['next'],'shein-us:12347')
        self.assertFalse(hp.can_finish(m,0))

    def quick_gallery_case(self, title="Dress"):
        case=self.make('global-pool-v2',quick=True)
        original=case.page
        def many(step,sold):
            packet = original(step,sold)
            obs=packet['batches'][0]['observation']
            obs['observations']=[dict(obs['observations'][0], product_id=str(12345+j), rank=j+1,
                title=title if j else 'Sale', url=f'https://us.shein.com/Dress-p-{12345+j}.html')
                for j in range(3)]
            return packet
        case.page=many
        first=self.send(case,case.step(),1500)
        self.assertEqual(first['sort_code'],'rated')
        case.client.create_research_artifact.assert_not_called()
        step=self.send(case,first,1500)
        self.assertEqual(step.get('round_submission'),'gallery',step)
        return case

    def test_quick_manifest_checks_set_count_after_normalization(self):
        from test_homepage_profiles import SKIRT
        from optimization_worker.domain import canonical_hash
        case = self.quick_gallery_case(title='Sale')
        m = case.store.inspect(case.id)['collector_pending']['result']['ranking_manifest']
        m.update(profile='skirt_set.v1', profiles=['skirt_set.v1'])
        for count, accepted in [('two', True), (None, True), ('one', False), ('three', False)]:
            with self.subTest(count=count):
                m['source'] = hp.profiles.normalize_observation(m['profile'], dict(SKIRT, piece_count=count))
                m['pool_digest'] = hp.global_pool.digest(m, m['rounds'], m['stop_reason'])
                m['score_digest'] = canonical_hash([m['pool_digest'], m['decisions']])
                m['digest'] = canonical_hash({k:v for k,v in m.items() if k != 'digest'})
                self.assertEqual(hp.valid_manifest(m, 7, case.claim['id'], case.claim['snapshot_id'], 1), accepted)

    def test_quick_gallery_retry(self):
        from optimization_worker.research_return_bridge import build_bridge
        case=self.quick_gallery_case()
        case.claim['lease_token']='test'
        def receipt(method,path,body):
            self.assertTrue(path.endswith('/homepage-failure'))
            return {key:body['failure'][key] for key in ('identity','attempt_id')}
        case.client.request.side_effect=receipt
        first='shein-us:12346'
        failure=dict(identity=first,stage='gallery',code='gallery_not_available')
        def step():
            return case.bridge.call(case.id,'binding_status',{})['binding']['gallery_step']
        for _ in range(2):
            self.assertEqual(case.bridge.call(case.id,'candidate_failure',failure)['failure']['decision'],'retry')
        case.bridge.close()
        case.bridge=build_bridge(case.id,case.client,case.store,'unused',ledger_path_override=case.path)
        self.addCleanup(case.bridge.close)
        self.assertEqual(step()['identity'],first)
        self.assertTrue(step()['gallery_retry'])
        self.assertEqual(case.bridge.call(case.id,'candidate_failure',failure)['failure']['decision'],'skipped')
        self.assertEqual(step()['identity'],'shein-us:12347')
        self.assertFalse(step().get('gallery_retry'))
        pending=case.store.inspect(case.id)['collector_pending']
        self.assertEqual(len(pending['gallery_failures'][first]),2)
        self.assertEqual(pending['gallery_skips'],[dict(identity=first,reason='retry_exhausted')])

    def test_quick_gallery(self):
        from optimization_worker import ranked_pool
        case=self.quick_gallery_case()
        rec=case.store.inspect(case.id)
        pending=rec['collector_pending']
        proof=pending['data']['v3_observations']
        self.assertFalse(proof['photos'] or proof['visual'])
        result=pending['result']
        m=result['ranking_manifest']
        self.assertEqual(len(m['rounds']),1)
        self.assertEqual([r[5] for r in m['order']],['12346','12347'])
        self.assertTrue(hp.valid_manifest(m,7,case.claim['id'],case.claim['snapshot_id'],1))
        self.assertTrue(hp.check_proof(m,proof['homepage_proof'],candidates=result['candidates']))
        winner=result['candidates'][0]
        self.assertTrue(hp.bound_item(m,winner))
        case.bridge.poll_progress()
        reports=[call.args[2] for call in case.client.research_progress.call_args_list
                 if call.args[2].get('ranking_progress',{}).get('phase')=='gallery']
        self.assertTrue(reports)
        self.assertEqual(reports[-1]['card_filter']['visual_reviewed'],0)
        self.assertEqual(reports[-1]['card_v3']['visual_threshold_passed'],0)
        self.assertEqual(reports[-1]['qualified'],1)
        from optimization_worker.domain import canonical_hash
        forged=dict(m,source={})
        forged['pool_digest']=hp.global_pool.digest(forged,m['rounds'],m['stop_reason'])
        forged['score_digest']=canonical_hash([forged['pool_digest'],m['decisions']])
        forged['digest']=canonical_hash({k:v for k,v in forged.items() if k!='digest'})
        self.assertFalse(hp.valid_manifest(forged,7,case.claim['id'],case.claim['snapshot_id'],1))
        observations=pending['data']['v3_observations']
        identity=winner['platform']+':'+winner['item_id']
        import json
        variant=json.dumps([winner['raw_url'],[],['Color: Black']])
        hp.verify_card_gallery(observations,identity,variant,[winner['image_url']])
        for bad in ('[null,[]]',json.dumps([winner['raw_url'].replace(winner['item_id'][-3:],'999'),[],['Black']]),
                    json.dumps([winner['raw_url'],[],[None]])):
            with self.assertRaises(ValueError):
                hp.verify_card_gallery(observations,identity,bad,[winner['image_url']])
        with self.assertRaises(ValueError):
            hp.verify_card_gallery(observations,identity,variant,['https://evil.example/large.jpg'])
        self.assertFalse(hp.valid_manifest(dict(m,selection_mode='visual'),7,case.claim['id'],case.claim['snapshot_id'],1))
        self.assertFalse(hp.bound_item(m,dict(winner,position=99)))
        step=case.bridge.call(case.id,'binding_status',{})['binding']['gallery_step']
        self.assertEqual(step['primary_source'],winner['image_url'])
        from optimization_worker.direct_gallery import gallery_event
        from optimization_worker.candidate_image_upload import bind_gallery_v2
        from optimization_worker.domain import ranked_history, validate_result
        validate_result('research.bestseller',result)
        self.assertEqual(ranked_history.replay(m,[])['next'],identity)
        from optimization_worker.direct_gallery import verify_reviewed_gallery
        event=gallery_event(identity,dict(identity=identity,detail_url=winner['raw_url'],variant=variant,
            photos=[dict(order=0,thumbnail='https://img.ltwebstatic.com/thumbs/27.jpg',
                         source='https://img.sheincdn.com/large/99.webp')]))
        verify_reviewed_gallery(rec,event)
        self.assertTrue(bind_gallery_v2(case.store,case.id,case.claim,event,lambda:None)['ok'])
        self.assertNotIn('visual',winner['ranking'])
        self.assertEqual(hp.decision_page(result,0)['rows'][0]['score'],winner['ranking']['total']/10000)
        self.assertFalse(hp.bound_item(m,dict(winner,title='forged')))
        self.assertFalse(hp.bound_item(m,dict(winner,image_url='forged')))
        key=(case.id,rec['collector_plan']['digest'],case.claim['lease_epoch'])
        progress=ranked_pool.ranking_progress(case.db,key)
        self.assertEqual(progress['pool_limit'],2)
        self.assertTrue(hp.valid_progress(progress,1,m))

    def test_visual_set_manifest_recomputes_unknown_and_conflicting_counts(self):
        from optimization_worker.domain import canonical_hash
        from test_homepage_profiles import SKIRT
        case = self.make()
        self.send(case, self.send(case, case.step(), 1500), 1500)
        with patch('optimization_worker.gallery_download.fetch_verified_source', return_value=self.jpeg):
            batch = case.bridge.call(case.id, 'visual_batch_next', {})['visual']
            item, = batch['items']
            item.pop('path')
            item.update(features=dict(DRESS, length='long'), differences=[])
            case.bridge.call(case.id, 'visual_batch_save', batch)
        self.assertEqual(case.step()['round_submission'], 'gallery')
        result = case.store.inspect(case.id)['collector_pending']['result']
        m = result['ranking_manifest']
        m.update(profile='skirt_set.v1', profiles=['skirt_set.v1'])
        decision, = m['decisions'].values()
        for before, after, expected in [(None, None, True), ('two', None, True), (None, 'two', True),
                                        ('one', None, False), (None, 'three', False)]:
            with self.subTest(source=before, candidate=after):
                m['source'] = hp.profiles.normalize_observation(m['profile'], dict(SKIRT, piece_count=before))
                decision['features'] = dict(SKIRT, piece_count=after)
                m['digest'] = canonical_hash({k:v for k,v in m.items() if k != 'digest'})
                self.assertEqual(hp.valid_manifest(m, 7, case.claim['id'], case.claim['snapshot_id'], 1), expected)

    def test_full_flow(self):
        case=self.make()
        step=self.send(case,self.send(case,case.step(),1500),1500)
        self.assertEqual(step['stage'],'visual_batch')
        with patch('optimization_worker.gallery_download.fetch_verified_source',return_value=self.jpeg):
            batch=case.bridge.call(case.id,'visual_batch_next',{})['visual']
            item,=batch['items']
            item.pop('path')
            item.update(features=dict(DRESS,length='long'),differences=[])
            case.bridge.call(case.id,'visual_batch_save',batch)
        self.assertEqual(case.step()['round_submission'],'gallery')
        result=case.store.inspect(case.id)['collector_pending']['result']
        self.assertEqual(result['candidates'][0]['ranking']['visual'],1000000)
        manifest=result['ranking_manifest']
        self.assertTrue(hp.valid_manifest(manifest,7,case.claim['id'],case.claim['snapshot_id'],1))
        from optimization_worker.domain import canonical_hash
        self.assertTrue(hp.bound_item(manifest,result['candidates'][0]))
        self.assertFalse(hp.bound_item(manifest,dict(result['candidates'][0],sort_code='recommend')))
        import copy
        from optimization_worker.research_result_candidates import result_without_gallery_skips
        pending = case.store.inspect(case.id)['collector_pending']
        proof = pending['data']['v3_observations'].get('homepage_proof')
        self.assertTrue(proof)
        self.assertTrue(hp.check_proof(manifest, proof))
        compact = result_without_gallery_skips(pending)
        self.assertEqual(compact['ranking_manifest'], hp.reference(manifest))
        for mode in ('removed', 'unavailable', 'end'):
            altered=copy.deepcopy(manifest)
            r=altered['rounds'][0]
            if mode=='removed':
                r.update(audit=[],expected=[])
                altered['decisions']={}
            elif mode=='unavailable':
                altered['decisions'][r['expected'][0]]={'unavailable':'thumbnail_failed_twice'}
            else:
                r['pages'][1]['end']='0'*64
            r['order']=[]
            altered['order']=[]
            altered['digest']=canonical_hash({k:v for k,v in altered.items() if k!='digest'})
            self.assertFalse(hp.check_proof(altered,proof))
        page = hp.decision_page(result,0)
        self.assertTrue(page['rows'][0]['selected'])
        self.assertNotIn('photo',page['rows'][0])
        self.assertEqual(page['rows'][0]['score'],100)
        manifest['rounds'][0]['pages'][0]['shots'] = ['bad']
        manifest['digest']=canonical_hash({k:v for k,v in manifest.items() if k!='digest'})
        self.assertFalse(hp.valid_manifest(manifest,7,case.claim['id'],case.claim['snapshot_id'],1))
        manifest['rounds'][0]['order'].clear()
        self.assertFalse(hp.valid_manifest(manifest,7,case.claim['id'],case.claim['snapshot_id'],1))

    def test_last_empty_round_uses_prior_reserves(self):
        import copy
        case = self.make(hp.shortlist.VERSION, limit=3)
        for i,changes in enumerate([dict(closure='zip',silhouette='straight',style='casual',belt='tie'),
                                    dict(closure='zip',texture='satin',waist='low',style='casual',cutout='no'),
                                    dict(collar='v neck',texture='satin',waist='low',style='casual',belt='tie')]):
            self.send(case,self.send(case,case.step(),1500),1500)
            with patch('optimization_worker.gallery_download.fetch_verified_source',return_value=self.jpeg):
                batch=case.bridge.call(case.id,'visual_batch_next',{})['visual']
                item,=batch['items']
                item.pop('path')
                item.update(features=dict(DRESS,length='long',**changes),differences=[])
                case.bridge.call(case.id,'visual_batch_save',batch)
            self.assertEqual(case.step()['round_submission'],'continue',i)
        last=self.send(case,self.send(case,case.step(),None),None)
        self.assertEqual(last['round_submission'],'gallery')
        pending=case.store.inspect(case.id)['collector_pending']
        result=pending['result']
        m=result['ranking_manifest']
        self.assertEqual(hp.decision_page(result,0)['rows'][0]['reason'],'择优递补入库')
        self.assertEqual(m['reserve_ids'],['12346','12345','12347'])
        self.assertTrue(hp.valid_manifest(m,7,case.claim['id'],case.claim['snapshot_id'],3))
        self.assertTrue(all(hp.bound_item(m,row) for row in result['candidates']))
        proof=pending['data']['v3_observations']['homepage_proof']
        terms=[g[0]['query'] for g in proof]
        self.assertTrue(hp.check_proof(m,proof,terms=terms,candidates=result['candidates']))
        self.assertFalse(hp.check_proof(m,proof,terms=terms[::-1]))
        self.assertFalse(hp.check_proof(m,proof,candidates=[dict(result['candidates'][0],title='changed')]))
        from optimization_worker.domain import canonical_hash
        modified=copy.deepcopy(proof)
        modified[0][0]['batches'][0][1][0][5]='1 sold'
        bad=copy.deepcopy(m)
        bad['rounds'][0]['cards_digest']=canonical_hash(modified[0])
        self.assertFalse(hp.check_proof(bad,modified))
        from optimization_worker.search_term_metrics import live_groups
        rec=case.store.inspect(case.id)
        key=(case.id,rec['collector_plan']['digest'],case.claim['lease_epoch'])
        selection=dict(queries=terms,search_digest='test',groups=[
            dict(query_index=i,group=str(i),text=q,score=None,reason=None) for i,q in enumerate(terms)])
        progress=live_groups(case.db,key,selection,dict(platform='shein-us'),[1]*4,True,True)
        self.assertEqual(progress['owners'],{'shein-us:'+str(12345+i):i for i in range(3)})
        forged=copy.deepcopy(m)
        forged['rounds'][0]['picks'][0][4]='page'
        self.assertFalse(hp.check_proof(forged,proof))
        forged=copy.deepcopy(m)
        forged['reserve_ids'].reverse()
        from optimization_worker.domain import canonical_hash
        forged['digest']=canonical_hash({k:v for k,v in forged.items() if k!='digest'})
        self.assertFalse(hp.valid_manifest(forged,7,case.claim['id'],case.claim['snapshot_id'],3))

    def test_zero_import_cannot_complete(self):
        case=self.make(hp.shortlist.VERSION)
        for i in range(4):
            last=self.send(case,self.send(case,case.step(),None),None)
        self.assertNotEqual(last.get('round_submission'),'complete')
        self.assertEqual(case.store.inspect(case.id)['state'],'waiting')


    def test_set_manifest_roundtrip(self):
        from optimization_worker import ranked_pool
        from test_homepage_profiles import SKIRT, set_policy
        original = ranked_pool.freeze_policy
        def freeze(*args):
            # Reuse the sealed four-query fixture and replace only the scoring template.
            policy = original(*args)
            source = dict(SKIRT, piece_count=None, waist=None, skirt_length=None, sleeve_length=None)
            policy.update(set_policy(), source=hp.profiles.normalize_observation('skirt_set.v1', source))
            policy['k'] = 1
            policy.pop('design')
            return policy

        with patch.object(ranked_pool, 'freeze_policy', side_effect=freeze):
            case, key = self.global_case([1,1,1,1])
        with patch('optimization_worker.gallery_download.fetch_verified_source',return_value=self.jpeg):
            for index in range(4):
                batch=case.bridge.call(case.id,'visual_batch_next',{})['visual']
                self.assertEqual(batch.pop('rules')['profile'],'skirt_set.v1')
                item,=batch['items']
                item.pop('path')
                features=dict(SKIRT,category='set',piece_count=None,waist=None,top_length=None)
                del features['skirt_length'],features['sleeve_length']
                item.update(features=features,differences=[])
                saved=case.bridge.call(case.id,'visual_batch_save',batch)
                if index==0:
                    self.assertEqual(case.bridge.call(case.id,'visual_batch_save',batch),saved)
                    self.assertNotIn('skirt_length',features)
                step=case.step()
        self.assertEqual(step['round_submission'],'gallery')
        result=case.store.inspect(case.id)['collector_pending']['result']
        m=result['ranking_manifest']
        self.assertTrue(hp.valid_manifest(m,7,case.claim['id'],case.claim['snapshot_id'],1))
        self.assertTrue(all(hp.bound_item(m, i) for i in result['candidates']))
        row=hp.decision_page(result,0)['rows'][0]
        self.assertEqual((row['raw_category'],row['effective_category']),('set','womens_skirt_set'))
        self.assertFalse(set(row['missing']+row['differences']) & {'skirt_length','sleeve_length'})
