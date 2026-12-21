import base64
import io
import sqlite3
import unittest

from PIL import Image
from optimization_worker.direct_search import run_term


class TermSearchTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.terms = ['strict', 'mid', 'broad']
        self.config = dict(min_sold=500, sales_known_target=2, visual_limit=15)
        self.live = True
        buffer = io.BytesIO()
        Image.new('RGB', (120, 120)).save(buffer,'JPEG')
        self.jpeg = base64.b64encode(buffer.getvalue()).decode()

    def run_term(self, packet=None):
        return run_term(self.db, ('task','digest',1), self.terms,self.config,packet,
                        lambda: self.live, lambda _: 'photo.jpg',tiers=self.terms)

    def packet(self, step, groups, reason, first=None):
        query, token = step['query'], step['term_id']
        first = step['start_batch'] if first is None else first
        batches = []
        for group in groups:
            obs = dict(operation_id=token,search_query=query,page_url='https://us.shein.com/pdsearch/'+query+'/',
                       observations=[dict(query=query,product_id=str(pid),rank=i+1,bbox=[0,0,10,10],is_ad=False,
                                          title='Dress',sales_text='600 sold',url=f'https://us.shein.com/Dress-p-{pid}.html')
                                     for i,pid in enumerate(group)])
            batches.append(dict(observation=obs,screenshot=self.jpeg))
        return dict(term_id=token,first_batch=first,final_count=first+len(groups),reason=reason,batches=batches)

    def test_mercado_read_failure_keeps_viewport_diagnostic(self):
        self.config.update(platform='mercado-libre-mx', full_homepage=True,
                           homepage_rounds=True, card_only=True, result_limit=2)
        packet = self.packet(self.run_term(), [], 'read_failure')
        packet['diagnostic'] = dict(code='empty_viewport', batch_index=0, next_y=665, card_count=0)
        response = self.run_term(packet)
        self.assertEqual(response['receipt']['diagnostic'], packet['diagnostic'])
        self.assertEqual(response['stage'], 'search')

    def test_mercado_retry_uses_anchor_then_seals_partial(self):
        self.config.update(platform='mercado-libre-mx', full_homepage=True,
                           homepage_rounds=True, card_only=True, result_limit=2, min_reviews=0)
        step = self.run_term()
        packet = self.packet(step, [[1]], 'read_failure')
        obs = packet['batches'][0]['observation']
        obs.update(page_url='https://listado.mercadolibre.com.mx/strict', next_y=640)
        obs['observations'][0].update(product_id='MLM123456789', sales_text='+600 vendidos',
                                      url='https://articulo.mercadolibre.com.mx/MLM-123456789-dress')
        retry = self.run_term(packet)
        self.assertIn('~viewport=640~homepage~anchor=MLM123456789', retry['fragment'])
        retry = self.run_term(self.packet(retry, [], 'read_failure'))
        result = self.run_term(self.packet(retry, [], 'timeout'))
        self.assertEqual(result['end_reason'], 'homepage_partial')
        self.assertEqual(self.run_term()['end_reason'], 'homepage_partial')

    def test_homepage_single_viewport_and_interruption(self):
        self.config.update(homepage_rounds=True, card_only=True, platform='shein-us', result_limit=2, min_sold=1000)
        step = self.run_term()
        self.assertTrue(step['fragment'].endswith('~viewport=0'))
        packet = self.packet(step,[[1,2]],'batch_ready')
        packet['batches'][0]['observation']['next_y'] = 640
        for reason in ('more','target','no_progress','end'):
            with self.assertRaises(ValueError):
                self.run_term(dict(packet,reason=reason))
        second = self.run_term(packet)
        self.assertTrue(second['receipt']['terminal'])
        self.assertTrue(second['fragment'].endswith('~viewport=640'))
        self.assertEqual(self.run_term(packet),second)
        failure = self.packet(second,[],'read_failure')
        retry = self.run_term(failure)
        self.assertEqual((retry['stage'],retry['batch_index']),('search',1))
        self.assertNotEqual(retry['term_id'],second['term_id'])
        self.assertTrue(retry['fragment'].endswith('~viewport=640'))
        self.assertEqual(self.run_term(failure),retry)
        stop = self.run_term(self.packet(retry,[],'timeout'))
        self.assertEqual(self.run_term(failure)['stage'],'interrupted')
        self.assertEqual(stop['stage'],'interrupted')
        self.assertEqual(self.run_term()['confirmed'],1)
        self.assertEqual(self.db.execute('SELECT count(*) FROM card_v3_pages').fetchone(),(0,))

    def test_unfilled_target_continues_through_last_homepage(self):
        from optimization_worker.card_only import advance_homepage_round
        from optimization_worker.homepage_gallery import checkpoint

        scope = ('task', 'digest', 1)
        self.config.pop('visual_limit')
        self.config.update(full_homepage=True, homepage_rounds=True, card_only=True,
                           platform='shein-us', min_reviews=0, min_sold=1000, result_limit=2)
        for index, term in enumerate(self.terms):
            step = self.run_term()
            self.assertEqual(step['query'], term)
            packet = self.packet(step, [[1]], 'end')
            packet['batches'][0]['observation'].update(end=True, checkpoint=dict(pagination_visible=True,last_card_visible=True))
            self.assertEqual(self.run_term(packet)['stage'], 'round_end')
            sealed = checkpoint(self.db, scope, self.terms, self.config, lambda: True)
            self.assertEqual(sealed['final'], index + 1 == len(self.terms))
            if not sealed['final']:
                advance_homepage_round(self.db, scope, self.terms, self.config, index, 1, lambda: True)
                self.db.commit()
        self.assertEqual(self.db.execute('SELECT reason FROM home_collection_end').fetchone()[0],
                         'terms_exhausted')

    def test_whole_homepage_waits_for_boundary_before_visual(self):
        self.config.update(full_homepage=True,homepage_rounds=True,card_only=True,platform='shein-us',
                           min_reviews=0,min_sold=100,result_limit=2)
        step = self.run_term()
        self.assertEqual(step['protocol'],'homepage-continuous-v1')
        self.assertTrue(step['fragment'].endswith('~homepage'))
        packet=self.packet(step, [[1],[2]],'more')
        for b in packet['batches']:
            b['observation']['observations'][0]['thumbnail_url']='https://img.ltwebstatic.com/a.jpg'
        for reason in ('target','batch_ready','end'):
            with self.assertRaises(ValueError):
                self.run_term(dict(packet,reason=reason))
        self.assertEqual(self.run_term(packet)['stage'],'search')
        self.assertEqual(self.db.execute('SELECT count(*) FROM card_v3_queue').fetchone()[0],0)
        finish=self.packet(step,[[]],'end',first=2)
        finish['batches'][0]['observation']['end']=True
        with self.assertRaisesRegex(ValueError, 'Missing homepage pagination'):
            self.run_term(finish)
        finish['batches'][0]['observation']['checkpoint'] = dict(pagination_visible=True,last_card_visible=True)
        self.assertEqual(self.run_term(finish)['stage'],'visual')
        self.assertTrue(self.run_term(finish)['receipt']['terminal'])

    def test_full_homepage_resumes_after_progress_and_rejects_replay(self):
        self.config.update(full_homepage=True, homepage_rounds=True, card_only=True,
                           platform='shein-us', result_limit=2, min_sold=1000)
        first = self.run_term()
        packet = self.packet(first, [[1, 2]], 'read_failure')
        packet['batches'][0]['observation']['next_y'] = 640
        second = self.run_term(packet)
        self.assertTrue(second['fragment'].endswith('~viewport=640~homepage~anchor=1,2'))
        repeated = self.packet(second, [[1, 2]], 'more')
        repeated['batches'][0]['observation']['next_y'] = 640
        with self.assertRaisesRegex(ValueError, 'Duplicate homepage viewport'):
            self.run_term(repeated)
        failure = self.packet(second, [], 'read_failure')
        with self.assertRaisesRegex(ValueError, 'Invalid viewport diagnostic'):
            self.run_term(dict(failure, diagnostic={'code': 'unreadable', 'url': 'private'}))
        failure['diagnostic'] = dict(code='anchor_mismatch', batch_index=1, scroll_y=640, card_count=8)
        third = self.run_term(failure)
        self.assertEqual(third['receipt']['diagnostic'], failure['diagnostic'])
        self.assertEqual((third['stage'], third['start_batch']), ('search', 1))
        self.assertNotEqual(second['term_id'], third['term_id'])
        self.assertEqual(self.run_term(self.packet(third, [], 'timeout'))['stage'], 'interrupted')

    def test_inherited_failures_leave_new_lease_free_to_verify_last_row(self):
        from optimization_worker.domain import canonical_hash

        self.config.update(full_homepage=True, homepage_rounds=True, card_only=True,
                           platform='shein-us', result_limit=2, min_sold=1000)
        first = self.run_term()
        packet = self.packet(first, [[1, 2, 3]], 'read_failure')
        observation = packet['batches'][0]['observation']
        observation['next_y'] = 640
        observation['observations'][1]['bbox'][1] = 40
        observation['observations'][2]['bbox'][1] = 40
        second = self.run_term(packet)
        third = self.run_term(self.packet(second, [], 'read_failure'))
        self.assertEqual(self.run_term(self.packet(third, [], 'read_failure'))['stage'], 'interrupted')
        self.db.execute('UPDATE shein_term_runs SET term_id=? WHERE term_id=?',
                        (canonical_hash(['term', 'inherited', 'digest', 0, 0, 1]), second['term_id']))
        self.db.execute('UPDATE shein_term_runs SET term_id=? WHERE term_id=?',
                        (canonical_hash(['viewport-retry', 'inherited']), third['term_id']))
        self.db.commit()
        resumed = self.run_term()
        self.assertEqual(resumed['stage'], 'search')
        self.assertTrue(resumed['fragment'].endswith('~anchor=2,3'))

    def test_successful_viewport_retry_does_not_block_later_batch(self):
        self.config.update(homepage_rounds=True, card_only=True, platform='shein-us', result_limit=2, min_sold=1000)
        first = self.run_term()
        failure = self.packet(first,[],'timeout')
        retry = self.run_term(failure)
        self.assertEqual(self.run_term()['term_id'],retry['term_id'])
        packet = self.packet(retry,[[1]],'batch_ready')
        packet['batches'][0]['observation']['next_y'] = 640
        next_batch = self.run_term(packet)
        self.assertEqual((next_batch['stage'],next_batch['batch_index']),('search',1))
        self.assertEqual(self.run_term(failure)['term_id'],next_batch['term_id'])
        self.assertEqual(self.run_term(self.packet(next_batch,[],'timeout'))['stage'],'search')

    def test_retry_token_validates_for_checkpoint_recovery(self):
        from optimization_worker.card_sales_v3_recovery import validate_direct_reads
        self.config.update(homepage_rounds=True, card_only=True, platform='shein-us', result_limit=2, min_sold=1000)
        first = self.run_term()
        retry = self.run_term(self.packet(first,[],'timeout'))
        tail = self.packet(retry,[[]],'no_results')
        tail['batches'][0]['observation'].update(next_y=640,no_results=True)
        self.assertEqual(self.run_term(tail)['stage'],'round_end')
        validate_direct_reads(self.db,('task','digest',1),lambda name,sha: None)

    def test_target_crossed_in_middle_of_shard_and_replay(self):
        step = self.run_term()
        first = self.packet(step, [[1,2]], 'more')
        ack = self.run_term(first)
        self.assertEqual((ack['stage'], ack['receipt']['confirmed']), ('search',1))
        tail = self.packet(step,[[3],[4]],'target',first=1)
        with self.assertRaises(ValueError):
            self.run_term(dict(tail,first_batch=2,final_count=4))
        result = self.run_term(tail)
        self.assertEqual((result['stage'],result['known_products']),('detail',4))
        self.assertEqual(self.run_term(tail), result)
        self.assertEqual(self.run_term(first)['receipt'], ack['receipt'])
        self.assertEqual(self.run_term(first)['stage'], 'detail')
        self.assertEqual(self.db.execute('SELECT count(*) FROM card_v3_queue').fetchone(),(4,))
        with self.assertRaises(ValueError):
            self.run_term(self.packet(step,[[5]],'more'))
        self.live = False
        with self.assertRaises(ValueError):
            self.run_term(tail)

    def test_conflict_rollback_and_estimated_target_shortfall(self):
        step = self.run_term()
        self.run_term(self.packet(step,[[1]],'more'))
        with self.assertRaises(ValueError):
            self.run_term(self.packet(step,[[2],[3]],'target'))
        next_step = self.run_term(self.packet(step,[[1]],'target',first=1))
        self.assertEqual((next_step['query'],next_step['start_batch']),('strict',2))
        self.assertNotEqual(step['term_id'],next_step['term_id'])
        self.assertTrue(next_step['fragment'].endswith('~remaining=1~seen=1'))
        result=self.run_term(self.packet(next_step,[],'read_failure'))
        self.assertEqual(result['stage'],'detail')

    def test_fractional_zoom_one_pixel_edge_keeps_original_packet_replayable(self):
        import json
        step=self.run_term()
        packet=self.packet(step,[[1]],'read_failure')
        row=packet['batches'][0]['observation']['observations'][0]
        row['bbox']=[100,100,20,22]
        with self.assertRaisesRegex(ValueError,'Invalid viewport card'):
            self.run_term(packet)
        row['bbox']=[100,100,20,21]
        first=self.run_term(packet)
        self.assertEqual(self.run_term(packet),first)
        cards=json.loads(self.db.execute('SELECT body FROM card_v3_batches').fetchone()[0])
        self.assertEqual(cards[0]['bbox'],[100,100,20,20])
        self.assertEqual(row['bbox'],[100,100,20,21])

    def test_operator_stage_between_card_only_terms_requires_final_receipt(self):
        from optimization_worker.collector_progress import shein_operator_progress
        self.config.update(platform='shein-us',card_only=True,min_reviews=20,min_rating=0)
        step=self.run_term()
        for index in range(len(self.terms)):
            step=self.run_term(self.packet(step,[],'no_progress'))
            report=shein_operator_progress(self.db,('task','digest',1),'scope',{},'search','','browser')
            expected='search' if index+1<len(self.terms) else 'finished'
            self.assertEqual((step['stage'],report['stage']),(expected,expected))

    def test_zero_manifest_advances_without_photo_or_fake_end(self):
        step=self.run_term()
        for query in self.terms:
            self.assertEqual(query,step['query'])
            step=self.run_term(self.packet(step,[],'read_failure'))
        self.assertEqual(step['stage'],'finished')
        self.assertEqual(self.db.execute('SELECT count(*) FROM card_v3_page_evidence').fetchone(),(0,))
        self.assertEqual(self.db.execute('SELECT DISTINCT status FROM card_v3_pages').fetchall(),[('shein_partial',)])

    def test_pending_recovery_prevents_advancing_and_handles_suffix(self):
        step=self.run_term()
        self.assertEqual(self.run_term(self.packet(step,[],'pending_recovery'))['stage'],'awaiting_term')
        partial=self.run_term(self.packet(step,[[1]],'more'))
        self.assertEqual(partial['stage'],'detail')
        self.assertEqual(self.run_term()['pending_term_id'],step['term_id'])
        final=self.run_term(self.packet(step,[[2]],'read_failure',first=1))
        self.assertNotIn('pending_term_id',final)
        self.assertEqual(self.db.execute('SELECT count(*) FROM card_v3_queue').fetchone(),(2,))
        from optimization_worker.collector_progress import shein_operator_progress
        progress = shein_operator_progress(self.db,('task','digest',1),'scope',{},'search','','active')
        self.assertEqual(progress['items']['search'],{'1':None})

    def test_final_suffix_reclassifies_processed_provisional_candidate(self):
        import json
        from uuid import uuid4
        from optimization_worker.direct_detail import process
        self.config.update(min_reviews=16,min_rating=4.1)
        step=self.run_term()
        first=self.packet(step,[[1]],'more')
        first['batches'][0]['observation']['observations'][0]['sales_text']='200+ sold'
        self.run_term(first)
        self.run_term(self.packet(step,[],'pending_recovery',first=1))
        scope=('task','digest',1)
        action=process(self.db,scope,self.config,None,lambda:True)
        obs=dict(read_id=str(uuid4()),status='ok',product_id='1',detail_url=action['url'].split('#')[0],
                 title='Dress',reviews_display='16',rating_display='4.6',price_observation=None,listed_at=None)
        process(self.db,scope,self.config,dict(operation_id=action['operation_id'],observation=obs),lambda:True)
        def tier():
            return json.loads(self.db.execute('SELECT body FROM card_v3_details').fetchone()[0])['status']
        self.assertEqual(tier(),'supplemental')
        self.assertEqual(process(self.db,scope,self.config,None,lambda:True)['stage'],'awaiting_term')
        self.run_term(self.packet(step,[[1,2]],'read_failure',first=1))
        self.assertEqual(tier(),'threshold_met')
        self.assertEqual(process(self.db,scope,self.config,None,lambda:True)['stage'],'visual')
        self.assertEqual(self.db.execute('SELECT count(*) FROM card_v3_details').fetchone(),(1,))

    def test_authorized_recovery_overlapping_prefix_checks_original_digest(self):
        from optimization_worker.card_sales_v3_recovery import restore_scope, validate_direct_reads
        import hashlib
        source=('task','digest',1)
        target=('recovered','new-digest',2)
        filename=hashlib.sha256(base64.b64decode(self.jpeg)).hexdigest()+'.jpg'
        def run(scope,packet=None):
            return run_term(self.db,scope,self.terms,self.config,packet,lambda:True,lambda _:filename,tiers=self.terms)
        step=run(source)
        run(source,self.packet(step,[[1]],'more'))
        restore_scope(self.db,source,target,'same-plan','same-plan',authorize=lambda:True,fence=lambda:True,direct=True)
        self.db.commit()
        with self.assertRaisesRegex(ValueError,'replay conflict'):
            run(target,self.packet(step,[[9],[2]],'read_failure'))
        result=run(target,self.packet(step,[[1],[2]],'read_failure'))
        self.assertEqual(result['receipt'],dict(term_id=step['term_id'],confirmed=2,terminal=True))
        validate_direct_reads(self.db,target,lambda name,sha:self.assertEqual(name,filename))
        unrelated=('unrelated','new-digest',2)
        run(unrelated)
        with self.assertRaisesRegex(ValueError,'expired'):
            run(unrelated,self.packet(step,[[1],[2]],'read_failure'))
