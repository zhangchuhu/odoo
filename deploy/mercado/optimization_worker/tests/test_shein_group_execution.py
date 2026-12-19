import os
import unittest
from unittest.mock import patch
from test_shein_four_groups import v5case
from optimization_worker.home_suggestion_bootstrap import restore_home_suggestions, available_expansion
from optimization_worker.research_bridge_protocol import _valid_plan_input
from optimization_worker.direct_search import run_term
from optimization_worker.tab_receipt_store import TabReceiptStore


class Execution(unittest.TestCase):
    def test_plan_lengths(self):
        for audience,style,n in [('women','elegant',4),('women','',3),(None,'',2)]:
            with self.subTest(n=n):
                case=v5case(self,audience,style)
                selection=case.seal()
                self.assertEqual(len(selection['queries']),n)
                digest=case.bind(selection)
                self.assertTrue(_valid_plan_input(case.plan))
                scope=case.id,digest,1
                binding=case.store.inspect(case.id)['collector_plan']
                config=dict(binding['collection_config'],card_only=True,search_term_version=5)
                queries=case.plan['queries']
                state=TabReceiptStore(str(case.path)).card_home_state(*scope,queries,lambda:True,
                        platform='shein-us',homepage_rounds=True,threshold=1000,verified_v5=True)
                self.assertEqual(state['queries'],queries)
                step=run_term(case.db,scope,queries,config,None,lambda:True,lambda b:None,tiers=queries)
                self.assertEqual(step['query_index'],0)
                self.assertEqual(step['query'],queries[0])

    def test_resume(self):
        case=v5case(self,style='')
        selection=case.seal()
        case.bind(selection)
        new_id='b'+case.id[1:]
        claim=dict(case.claim,lease_epoch=2)
        case.store.enqueue(new_id,'research.bestseller',claim['payload'],case.context)
        with patch.dict(os.environ,SHEIN_FOUR_GROUP_SNAPSHOTS='off'):
            restore_home_suggestions(case.store,case.id,new_id,case.claim,claim,case.db,case.plan,
                                     authorize=lambda:True,fence=lambda:True)
        saved=case.store.inspect(new_id)['suggestion_selection']
        self.assertEqual(saved,selection)
        self.assertEqual(saved['groups'][3]['query_index'],2)
        self.assertEqual(available_expansion(case.store,new_id,claim,case.db,case.plan['queries'],fence=lambda:True),[])

    def test_no_append(self):
        case=v5case(self)
        selection=case.seal()
        selection['queries'].pop()
        with self.assertRaises(ValueError):
            case.bind(selection)

    def test_only_fallback(self):
        from optimization_worker.domain import canonical_hash
        case=v5case(self,style='')
        case.profile.update(query_seeds=['dress','short sleeve dress','outdoor dress'],subtype='plain dress',silhouette='straight',selling_point_codes=['short_sleeve','belted'],
                            selling_points=['short sleeve','belted'], construction=['short sleeve'],
                            defining_features=['short sleeve','belt'])
        with case.store._db() as db:
            record=case.store._get(db,case.id)
            record.pop('suggestion_bootstrap')
            facts=record['context']['artifacts']['2']
            facts['payload']['facts']=facts['payload']['facts'][:1]
            facts['digest']=canonical_hash(facts['payload'])
            case.store._put(db,record)
        from optimization_worker.home_suggestion_bootstrap import bind_bootstrap
        case.draft=bind_bootstrap(case.store,case.id,case.claim,'1',case.sha,'dress','dress',fence=lambda:True)
        selection=case.seal()
        self.assertEqual([q['text'] for q in selection['queries']],['dress women'])
        digest=case.bind(selection)
        self.assertTrue(_valid_plan_input(case.plan))
        config=dict(case.context['snapshot']['payload']['collection_config'],card_only=True,search_term_version=5)
        step=run_term(case.db,(case.id,digest,1),['dress women'],config,None,lambda:True,lambda b:None,tiers=['dress women'])
        self.assertEqual(step['query'],'dress women')

    def test_old_plan(self):
        from test_home_suggestion_bootstrap import ShirtDressPilotTests
        case=ShirtDressPilotTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        with patch.dict(os.environ,SHEIN_FOUR_GROUP_SNAPSHOTS='all'):
            selection=case.seal()
        self.assertEqual(selection['search_term_version'],4)
        selection['queries'].pop()
        with self.assertRaises(ValueError):
            case.bind(selection)

    def test_rank_gate(self):
        from optimization_worker.ranked_pool import freeze_policy
        from test_visual_ranking import DRESS
        case=v5case(self)
        case.bind(case.seal())
        record=case.store.inspect(case.id)
        record['ranked_source']=DRESS
        record['collector_plan']['plan']['design_profile']['primary']=dict(DRESS,components=['dress'])
        self.assertIsNone(freeze_policy(record,case.claim,{}))
        self.assertTrue(freeze_policy(record,case.claim,{'SHEIN_RANKED_SNAPSHOTS':'5'}))
