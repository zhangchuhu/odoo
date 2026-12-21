import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from test_shein_four_groups import v5case
from optimization_worker.shein_four_groups import enabled, verify_binding
from scripts.replay_shein_four_groups import main


class Rollout(unittest.TestCase):
    def test_rollout(self):
        case=v5case(self)
        record=case.store.inspect(case.id)
        with patch.dict(os.environ,SHEIN_DRESS_V4_SNAPSHOTS='all'):
            self.assertTrue(enabled(record))
            self.assertEqual(case.seal()['search_term_version'],5)
            case.bind(case.store.inspect(case.id)['suggestion_selection'])
        saved=case.store.inspect(case.id)
        for gate in ('off','junk','5',''):
            with patch.dict(os.environ,SHEIN_FOUR_GROUP_SNAPSHOTS=gate):
                self.assertFalse(enabled(record))
                verify_binding(saved,case.claim)
        snapshot=record['context']['snapshot']['payload']
        snapshot.pop('search_group_schema')
        self.assertFalse(enabled(record))
        snapshot.update(search_group_schema=5,site_id='MLM')
        self.assertFalse(enabled(record))

    def test_replay_without_network(self):
        with tempfile.TemporaryDirectory() as directory, patch('socket.socket',side_effect=AssertionError):
            path=Path(directory)/'replay.json'
            main(['--offline','--fixtures',str(Path(__file__).parent/'fixtures'),'--output',str(path)])
            rows={case['id']:case for case in json.loads(path.read_text())}
            self.assertEqual(rows['847']['count'],2)
            self.assertIn('long sleeve',rows['847']['groups'][0]['text'])
            self.assertEqual(rows['847-with-audience']['count'],4)
            self.assertEqual(rows['conflict']['status'],'waiting')
            self.assertEqual(rows['girls']['count'],1)
            self.assertEqual(rows['missing']['count'],0)
            self.assertIsNone(rows['847']['seconds'])

    def test_triple_resume_max_twelve(self):
        from test_ranked_sort_recovery import Sorts, rr, SCOPE, LIVE
        from optimization_worker.search_term_metrics import live_groups
        case=Sorts()
        case.setUp()
        self.addCleanup(case.doCleanups)
        selection=v5case(self).seal()
        terms=[q['text'] for q in selection['queries']]
        case.cfg.update(search_term_version=5, auto_round=True)
        case.step=lambda data=None: rr.run(case.db,SCOPE,terms,case.cfg,data,LIVE,lambda raw:'photo.jpg',tiers=terms)
        step=case.step()
        for i in range(4):
            for sort in rr.LABELS:
                self.assertEqual((step['query_index'],step['sort_code']),(i,sort))
                if (i,sort)==(1,'rated'):
                    self.assertEqual(step['term_id'],case.step()['term_id'])
                self.assertIsNone(case.db.execute("SELECT 1 FROM sqlite_master WHERE name='shein_round_ready'").fetchone())
                step=case.send(step)
        self.assertEqual(step['stage'],'round_end')
        self.assertEqual(case.db.execute('SELECT count(*) FROM shein_round_ready').fetchone()[0],1)
        progress=live_groups(case.db,SCOPE,selection,case.cfg,[0]*4,True,True)
        self.assertEqual([r['sorts'] for r in progress['rows']],[3]*4)

    def test_bridge_to_report(self):
        from unittest.mock import Mock
        from optimization_worker.research_return_bridge import build_bridge
        from optimization_worker.term_search import run_term
        for audience,style in [('women','elegant'),('women',''),(None,'')]:
            case=v5case(self,audience,style)
            selection=case.seal()
            scope=(case.id,case.bind(selection),1)
            terms=case.plan['queries']
            config=dict(case.context['snapshot']['payload']['collection_config'],card_only=True,search_term_version=5)
            run_term(case.db,scope,terms,config,None,lambda:True,lambda raw:None,tiers=terms)
            client=Mock()
            with patch('optimization_worker.host_session.worker_records',return_value=[dict(request_id=case.id,claim=case.claim)]):
                bridge=build_bridge(case.id,client,case.store,'journal',ledger_path_override=case.path,progress_only=True)
                self.addCleanup(bridge.close)
                bridge.poll_progress()
                report=client.research_progress.call_args.args[2]
                self.assertEqual(report['search_terms'],selection['queries'])
                self.assertEqual(len(report['card_v3']['completed_pages']),len(terms))
                self.assertEqual(report['search_groups_v5']['rows'][0]['status'],'active')

    def test_handoff_before_search(self):
        from unittest.mock import Mock
        from optimization_worker.prepared_search_recovery import restore_search_checkpoint
        from optimization_worker.tab_receipt_store import TabReceiptStore
        for bound in (False,True):
            with self.subTest(bound=bound):
                case=v5case(self)
                selection=case.seal()
                if bound:
                    case.bind(selection)
                incoming='c'+case.id[1:]
                claim=dict(case.claim,lease_epoch=2,lease_token='active')
                case.store.enqueue(incoming,'research.bestseller',claim['payload'],case.context)
                runs=[dict(claim=case.claim,done=True,request_id=case.id)]
                client=Mock()
                def permit(method,path,params):
                    params.pop('lease_token')
                    return dict(params,allowed=True,snapshot_id=claim['snapshot_id'],input_hash=claim['input_hash'])
                client.request.side_effect=permit
                with patch.dict(os.environ,SHEIN_FOUR_GROUP_SNAPSHOTS='off'):
                    self.assertTrue(restore_search_checkpoint(TabReceiptStore(str(case.path)),case.store,
                        runs,client,incoming,claim,lambda:True))
                current=case.store.inspect(incoming)
                self.assertEqual(current['suggestion_selection'],selection)
                self.assertEqual(bool(current.get('collector_plan')),bound)

    def test_conflicting_categories(self):
        from test_shein_group_features import features
        for code,category in [('dress','女装上衣'),('womens_pants_set','女士半身裙套装')]:
            with self.assertRaises(ValueError):
                features(category=code,facts=[('服装类别',category)])

    def test_observed_plural(self):
        from optimization_worker.shein_four_groups import observed_texts, concepts
        text='long sleeves button-down shirt dresses'
        self.assertEqual([concepts(s) for s in observed_texts(v5case(self).profile,[dict(text=text,position=1)])],
                         [concepts('long sleeve button front shirt dress')])
