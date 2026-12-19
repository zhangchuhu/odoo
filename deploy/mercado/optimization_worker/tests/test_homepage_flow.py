import base64
import hashlib
import unittest
from unittest.mock import patch
from test_shein_round_submit import round_case
from test_visual_ranking import DRESS
from optimization_worker import collector_cli
from optimization_worker.domain import homepage_selection as hp


class Flow(unittest.TestCase):
    def make(self):
        from test_shein_four_groups import v5case
        def setup(test):
            case=v5case(test)
            with case.store._db() as db:
                rec=case.store._get(db,case.id)
                payload=rec['context']['snapshot']['payload']
                payload['search_mode']='continuous-v1'
                payload['homepage_selection']=hp.settings('shein-us',{'shein':'dress'}.get)
                case.store._put(db,rec)
            return case
        original = collector_cli.bind_plan
        def bind(store, rid, claim, plan):
            return original(store,rid,claim,dict(plan,ranked_source=dict(DRESS,length='long')))
        with patch.object(collector_cli,'bind_plan',side_effect=bind), patch('test_shein_round_submit.v5case',setup):
            case=round_case(self,limit=1)
        case.bridge.save_directory=case.root
        return case

    def send(self,case,step,sold):
        packet=case.page(step,sold)
        batch=packet['batches'][0]
        self.jpeg=base64.b64decode(batch['screenshot'])
        batch['sort_proof']=dict(sort_code=step['sort_code'],sort_label=step['sort_label'],
            round_id=step['term_id'],query=step['query'],page=1,refresh='initial',
            screenshot_sha=hashlib.sha256(self.jpeg).hexdigest())
        return case.step('search_term_save',packet)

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
        page = hp.decision_page(result,0)
        self.assertTrue(page['rows'][0]['selected'])
        self.assertNotIn('photo',page['rows'][0])
        self.assertEqual(page['rows'][0]['score'],100)
        manifest['rounds'][0]['pages'][0]['shots'] = ['bad']
        manifest['digest']=canonical_hash({k:v for k,v in manifest.items() if k!='digest'})
        self.assertFalse(hp.valid_manifest(manifest,7,case.claim['id'],case.claim['snapshot_id'],1))
        manifest['rounds'][0]['order'].clear()
        self.assertFalse(hp.valid_manifest(manifest,7,case.claim['id'],case.claim['snapshot_id'],1))
