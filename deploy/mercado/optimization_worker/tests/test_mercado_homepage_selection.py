import unittest
import test_term_search
from optimization_worker.domain import homepage_selection as hp
from optimization_worker.card_only import sales_parser
from optimization_worker.ranked_pool import items
from test_visual_ranking import DRESS

MX = 'mercado-libre-mx'


class MercadoHomepage(unittest.TestCase):
    def setUp(self):
        case = self.case = test_term_search.TermSearchTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.terms = ['vestido', 'vestido largo', 'vestido mujer']
        policy = dict(version=hp.VERSION, platform=MX, profile='dress.v1', sorts=['default'],
                      source=DRESS, k=1, min_sold=500, batch=1, soft=1500, budget=1800)
        case.config.update(platform=MX, full_homepage=True, homepage_rounds=True, card_only=True,
                           result_limit=1, min_reviews=0, min_rating=0, ranked_policy=policy)

    def test_settings_and_sales(self):
        self.assertIsNone(hp.settings(MX, {'shein':'dress'}.get))
        self.assertEqual(hp.settings(MX, {'mx':'dress.v1'}.get)['sorts'], ['default'])
        for label, bound in [('1,200 vendidos',1200),('1.200 vendidos',1200),(None,None),('muchos',None)]:
            self.assertEqual(sales_parser(MX)(label),bound)

    def test_mercado_partial_never_scores(self):
        c = self.case
        step = c.run_term()
        for reason in ('read_failure', 'timeout'):
            step = c.run_term(c.packet(step, [], reason))
        for _ in range(2):
            self.assertEqual(step['stage'], 'interrupted')
            step = c.run_term()
        self.assertEqual(c.db.execute('SELECT count(*) FROM card_v3_queue').fetchone()[0],0)

    def test_catalog_is_not_an_item(self):
        from optimization_worker.mercado_homepage import valid_item
        base = dict(product_id='MLM123456789',url='https://articulo.mercadolibre.com.mx/MLM-123456789-vestido?tracking_id=x')
        self.assertTrue(valid_item(base))
        self.assertFalse(valid_item(dict(base,product_id='MLM12')))
        self.assertFalse(valid_item(dict(base,url='https://www.mercadolibre.com.mx/vestido/p/MLM123456789')))
        self.assertFalse(valid_item(dict(base,product_id='MLMU123456789',url='https://www.mercadolibre.com.mx/up/MLMU123456789')))

    def test_complete_page(self):
        c = self.case
        step = c.run_term()
        packet = c.packet(step, [[1,2,3]], 'end')
        obs = packet['batches'][0]['observation']
        obs.update(page_url='https://listado.mercadolibre.com.mx/vestido',end=True,
                   checkpoint=dict(scroll_y=60,step=500,bottom_checks=2))
        for i, card in enumerate(obs['observations']):
            pid = str(123456789+min(i,1))
            card.update(product_id='MLM'+pid, sales_text='1,200 vendidos',
                        url='https://articulo.mercadolibre.com.mx/MLM-'+pid+'-vestido',
                        thumbnail_url='https://http2.mlstatic.com/abc.jpg')
        obs['checkpoint']['bottom_checks']=1
        with self.assertRaisesRegex(ValueError,'Mercado'):
            c.run_term(packet)
        obs['checkpoint']['bottom_checks']=2
        self.assertEqual(c.run_term(packet)['stage'],'visual_batch')
        rows = items(c.db,('task','digest',1))
        self.assertEqual([r['metrics']['sold_lower_bound'] for r in rows],[1200,1200])

    def test_bridge(self):
        self.run_bridge(v5=False)

    def test_four_group_bridge(self):
        self.run_bridge(v5=True)

    def test_four_groups_without_visual_ranking_and_new_lease(self):
        self.run_bridge(v5=True, ranked=False)

    def test_shortlist_bridge(self):
        self.run_bridge(v5=True, limited=True)

    def test_global_pool_bridge(self):
        self.run_bridge(v5=True, limited=True, shared=True)

    def test_quick_bridge(self):
        self.run_bridge(v5=True, limited=True, shared=True, quick=True)

    def run_bridge(self, v5, ranked=True, limited=False, shared=False, quick=False):
        from pathlib import Path
        import re, json, base64
        from unittest.mock import patch
        from optimization_worker import collector_cli
        from optimization_worker.home_suggestion_bootstrap import bind_bootstrap
        from test_home_suggestion_bootstrap import ShirtDressPilotTests
        from test_shein_round_submit import round_case
        def setup(test):
            case = ShirtDressPilotTests()
            case.setUp()
            test.addCleanup(case.doCleanups)
            doc = (Path(__file__).resolve().parents[1]/'RESEARCH_BRIDGE.md').read_text()
            case.profile = json.loads(re.findall(r'```json\n(.*?)\n```',doc,re.S)[-1])['visual_profile']
            case.claim['payload']['site_id'] = 'MLM'
            with case.store._db() as db:
                rec = case.store._get(db,case.id)
                rec.pop('suggestion_bootstrap')
                rec['payload'] = case.claim['payload']
                payload = rec['context']['snapshot']['payload']
                payload.update(site_id='MLM',search_mode='continuous-v1',
                               homepage_selection=hp.settings(MX,{'mx':'dress.v1','shortlist':hp.shortlist.VERSION if limited else None}.get))
                if shared:
                    payload['homepage_selection'] = dict(hp.settings(MX,dict(mx='dress.v1',shortlist='global-pool-v2').get),k=1)
                if quick:
                    hp.global_pool.configure_text_sales(payload['homepage_selection'])
                if not ranked:
                    payload.pop('homepage_selection')
                if v5:
                    payload.update(search_group_schema=5, search_audience='women', garment='派对风')
                payload['collection_config'].update(platform=MX,strategy='card-home-v4',sales_known_target=100)
                case.store._put(db,rec)
            case.draft = bind_bootstrap(case.store,case.id,case.claim,'1',case.sha,'dress',
                                        case.profile['query_seeds'][0],fence=lambda:True)
            return case
        original = collector_cli.bind_plan
        def bind(store, rid, claim, plan):
            mx_plan = dict(plan, platform=MX, strategy='card-home-v4')
            if ranked:
                mx_plan.update(ranked_source=dict(DRESS,length='long'))
            return original(store,rid,claim,mx_plan)
        with patch.object(collector_cli,'bind_plan',side_effect=bind), patch('test_shein_round_submit.v5case',setup):
            case = round_case(self,limit=1,gate='off')
        if v5:
            from optimization_worker.research_bridge_protocol import _valid_plan_input
            from optimization_worker.mercado_homepage import validate_search
            from optimization_worker.home_suggestion_bootstrap import available_expansion
            record = case.store.inspect(case.id)
            plan = record['collector_plan']['plan']
            if ranked:
                policy = record['collector_plan']['ranked_policy']
                self.assertEqual((policy['soft'], policy['budget']), (1500, 1800))
            self.assertEqual(record['suggestion_selection'].get('search_term_version'), 5)
            self.assertEqual(len(plan['queries']), 4)
            self.assertEqual(plan['queries'][2:], ['vestido mujer fiesta', 'vestido mujer'])
            self.assertTrue(_valid_plan_input(plan))
            self.assertEqual(available_expansion(case.store,case.id,case.claim,case.db,plan['queries'],fence=lambda:True), [])
            if not ranked:
                from optimization_worker.home_suggestion_bootstrap import restore_home_suggestions
                step = case.step()
                self.assertEqual(step['query'], plan['queries'][0])
                case.bridge.poll_progress()
                progress = case.client.research_progress.call_args.args[2]
                self.assertEqual(progress['search_terms'],record['suggestion_selection']['queries'])
                self.assertEqual(progress['search_groups_v5']['rows'][0]['status'],'active')
                target = 'b' + case.id[1:]
                claim = dict(case.claim,lease_epoch=2)
                case.context['snapshot'] = record['context']['snapshot']
                case.store.enqueue(target,'research.bestseller',claim['payload'],case.context)
                restore_home_suggestions(case.store,case.id,target,case.claim,claim,case.db,plan,
                                         authorize=lambda:True,fence=lambda:True)
                self.assertEqual(case.store.inspect(target)['suggestion_selection'],record['suggestion_selection'])
                return
            plan['queries'].reverse()
            with self.assertRaises(ValueError):
                validate_search(record, case.claim)
        case.bridge.save_directory = case.root
        last = 3 if v5 else 1
        for index in range(last+1):
            step = case.step()
            self.assertEqual(step['query_index'],index)
            packet = case.page(step)
            obs = packet['batches'][0]['observation']
            import unicodedata
            slug = unicodedata.normalize('NFD',step['query']).encode('ascii','ignore').decode().replace(' ','-')
            obs.update(page_url='https://listado.mercadolibre.com.mx/'+slug,
                       checkpoint=dict(scroll_y=120,step=560,bottom_checks=2))
            pid = str(123456789 + index)
            obs['observations'][0].update(product_id='MLM'+pid, sales_text='1,200 vendidos' if index==last else '10 vendidos',
                        url='https://articulo.mercadolibre.com.mx/MLM-'+pid+'-vestido',
                        thumbnail_url='https://http2.mlstatic.com/abc.jpg')
            reply = case.step('search_term_save',packet)
            if index < last:
                if shared:
                    self.assertEqual(reply['stage'],'search')
                    case.client.create_research_artifact.assert_not_called()
                else:
                    self.assertEqual(reply['round_submission'],'continue')
        if quick:
            self.assertEqual(reply.get('round_submission'),'gallery',reply)
            pending=case.store.inspect(case.id)['collector_pending']
            result=pending['result']
            winner,=result['candidates']
            m=result['ranking_manifest']
            self.assertTrue(hp.valid_manifest(m,7,case.claim['id'],case.claim['snapshot_id'],1))
            self.assertTrue(hp.bound_item(m,winner))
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
                hp.verify_card_gallery(observations,identity,variant,[winner['image_url']+'.wrong'])
            self.assertFalse(hp.valid_manifest(dict(m,selection_mode='visual'),7,case.claim['id'],case.claim['snapshot_id'],1))
            self.assertFalse(hp.bound_item(m,dict(winner,position=99)))
            from optimization_worker.direct_gallery import gallery_event
            from optimization_worker.candidate_image_upload import bind_gallery_v2
            from optimization_worker.domain import ranked_history, validate_result
            validate_result('research.bestseller',result)
            self.assertEqual(ranked_history.replay(m,[])['next'],identity)
            event=gallery_event(identity,dict(identity=identity,detail_url=winner['raw_url'],variant=variant,
                photos=[dict(order=0,thumbnail=winner['image_url'],source=winner['image_url'])]))
            self.assertTrue(bind_gallery_v2(case.store,case.id,case.claim,event,lambda:None)['ok'])
            self.assertEqual(winner['selection_reason'],'text_sales')
            self.assertEqual(m['stop_reason'],'terms_exhausted')
            self.assertFalse(pending['data']['v3_observations']['photos'])
            return
        self.assertEqual(reply['stage'],'visual_batch')
        raw = base64.b64decode(packet['batches'][0]['screenshot'])
        with patch('optimization_worker.gallery_download.fetch_verified_source',return_value=raw):
            batch = case.bridge.call(case.id,'visual_batch_next',{})['visual']
            item, = batch['items']
            item.pop('path')
            item.update(features=dict(DRESS,length='long'),differences=[])
            case.bridge.call(case.id,'visual_batch_save',batch)
        self.assertEqual(case.step()['round_submission'],'gallery')
        result = case.store.inspect(case.id)['collector_pending']['result']
        winner, = result['candidates']
        self.assertEqual((winner['platform'],winner['ranking']['visual'],winner['sold_lower_bound']),(MX,1000000,1200))
        self.assertTrue(hp.bound_item(result['ranking_manifest'],winner))
        if limited:
            manifest = result['ranking_manifest']
            self.assertEqual(manifest['rounds'][-1]['shortlist_counts']['by_sort']['default'],dict(text=1,page=0))
            self.assertTrue(hp.valid_manifest(manifest,7,case.claim['id'],case.claim['snapshot_id'],1))

        if v5:
            from optimization_worker.search_term_metrics import live_groups
            record = case.store.inspect(case.id)
            binding = record['collector_plan']
            with case.db:
                report = live_groups(case.db,(case.id,binding['digest'],1),record['suggestion_selection'],
                                     binding['collection_config'],[1,1,1,1],binding['ranked_policy'],True)
            self.assertEqual(report['owners'], {'mercado-libre-mx:MLM123456792':3})
