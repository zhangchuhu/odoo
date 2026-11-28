import unittest
from optimization_worker.research_result_candidates import all_candidates

class ResultCandidateTests(unittest.TestCase):
    def test_combines_distinct_tiers_and_rejects_duplicate_identity(self):
        main={'platform':'mercado-libre-mx','item_id':'MLM1'}
        extra={'platform':'mercado-libre-mx','item_id':'MLM2'}
        self.assertEqual(all_candidates({'candidates':[main],'supplemental_candidates':[extra]}),[main,extra])
        self.assertEqual(all_candidates({'candidates':[main]}),[main])
        with self.assertRaises(ValueError):all_candidates({'candidates':[main],'supplemental_candidates':[main]})

    def test_skip_excludes_only_explicit_candidate_without_changing_evidence(self):
        from optimization_worker.research_result_candidates import gallery_candidates, result_without_gallery_skips
        a={'platform':'shein-us','item_id':'1'};b={'platform':'shein-us','item_id':'2'};c={'platform':'shein-us','item_id':'3'}
        result={'candidates':[a,b],'supplemental_candidates':[c],'evidence':[{'source':'original'}]}
        pending={'result':result,'gallery_skips':[{'identity':'shein-us:2','reason':'operator_requested'}]}
        self.assertEqual(gallery_candidates(pending),[a,c])
        output=result_without_gallery_skips(pending)
        self.assertEqual(output['candidates'],[a]);self.assertEqual(output['supplemental_candidates'],[c]);self.assertEqual(output['evidence'],result['evidence'])
        self.assertEqual(result['candidates'],[a,b])
        with self.assertRaises(ValueError):gallery_candidates(dict(pending,gallery_skips=[{'identity':'shein-us:unknown','reason':'operator_requested'}]))

    def test_operator_skip_requires_retired_request_and_no_image_receipts(self):
        from pathlib import Path
        import tempfile
        from optimization_worker.host_session import SessionStore
        from optimization_worker.research_result_candidates import record_gallery_skip
        with tempfile.TemporaryDirectory() as tmp:
            store=SessionStore(Path(tmp)/'host.sqlite','test')
            pending={'result':{'candidates':[{'platform':'shein-us','item_id':'2'}]}}
            record={'request_id':'r','state':'unknown','retired':True,'resume_state':'candidate_images_pending','collector_pending':pending}
            with store._db() as db:store._put(db,record)
            record_gallery_skip(store,'r','shein-us:2')
            self.assertEqual(store.inspect('r')['collector_pending']['gallery_skips'],[{'identity':'shein-us:2','reason':'operator_requested'}])
            with self.assertRaises(ValueError):record_gallery_skip(store,'r','shein-us:2')
            record['collector_pending']['candidate_uploads']={'shein-us:2:0':{'state':'unknown'}}
            with store._db() as db:store._put(db,record)
            with self.assertRaises(ValueError):record_gallery_skip(store,'r','shein-us:2')
