import unittest
from optimization_worker.research_result_candidates import all_candidates

class ResultCandidateTests(unittest.TestCase):
    def test_gallery_failure_retries_once_then_skips_without_losing_receipts(self):
        from pathlib import Path
        import tempfile
        from optimization_worker.host_session import SessionStore
        from optimization_worker.research_result_candidates import record_candidate_failure, gallery_candidates
        with tempfile.TemporaryDirectory() as tmp:
            store=SessionStore(Path(tmp)/'host.sqlite','test')
            a={'platform':'shein-us','item_id':'1','url':'https://example.test/1'}
            b={'platform':'shein-us','item_id':'2','url':'https://example.test/2'}
            pending={'result':{'candidates':[a,b]}, 'candidate_uploads':{'shein-us:1:0':{'state':'confirmed','artifact_id':'1'}}}
            record={'request_id':'r','state':'candidate_images_pending','retired':False,'collector_pending':pending}
            with store._db() as db:store._put(db,record)
            self.assertEqual(record_candidate_failure(store,'r','shein-us:1','gallery','gallery_navigation_failed','attempt-1'),'retry')
            self.assertEqual(record_candidate_failure(store,'r','shein-us:1','gallery','gallery_navigation_failed','attempt-1'),'retry')
            self.assertEqual(record_candidate_failure(store,'r','shein-us:1','gallery','gallery_navigation_failed','attempt-2'),'skipped')
            saved=store.inspect('r')['collector_pending']
            self.assertEqual(gallery_candidates(saved),[b])
            self.assertEqual(len(saved['gallery_failures']['shein-us:1']),2)
            self.assertEqual(saved['candidate_uploads']['shein-us:1:0']['artifact_id'],'1')

    def test_gallery_honors_retry_already_used_during_visual_review(self):
        from pathlib import Path
        import tempfile
        from optimization_worker.host_session import SessionStore
        from optimization_worker.research_result_candidates import record_candidate_failure,gallery_candidates
        with tempfile.TemporaryDirectory() as tmp:
            store=SessionStore(Path(tmp)/'host.sqlite','test')
            identity='shein-us:1'
            pending={'result':{'candidates':[{'platform':'shein-us','item_id':'1','url':'https://example.test/1'}]},
                     'gallery_failures':{identity:[dict(attempt_id='visual-1',stage='visual',code='visual_invalid_input')]}}
            with store._db() as db:
                store._put(db,dict(request_id='r',state='candidate_images_pending',retired=False,collector_pending=pending))
            for _ in range(2):
                self.assertEqual(record_candidate_failure(store,'r',identity,'gallery','gallery_not_available','gallery-1'),'skipped')
            saved=store.inspect('r')['collector_pending']
            self.assertEqual(len(saved['gallery_failures'][identity]),2)
            self.assertEqual(gallery_candidates(saved),[])

    def test_gallery_failure_rejects_unknown_outcome_or_system_error(self):
        from pathlib import Path
        import tempfile
        from optimization_worker.host_session import SessionStore
        from optimization_worker.research_result_candidates import record_candidate_failure
        with tempfile.TemporaryDirectory() as tmp:
            store=SessionStore(Path(tmp)/'host.sqlite','test')
            p={'result':{'candidates':[{'platform':'shein-us','item_id':'1','url':'https://example.test/1'}]},'candidate_uploads':{'shein-us:1:0':{'state':'unknown'}}}
            with store._db() as db:store._put(db,{'request_id':'r','state':'candidate_images_pending','retired':False,'collector_pending':p})
            for code in ('browser_unavailable','gallery_navigation_failed'):
                with self.assertRaises(ValueError):record_candidate_failure(store,'r','shein-us:1','gallery',code,'attempt-1')

    def test_final_result_keeps_skip_audit_and_handles_all_primary_skipped(self):
        from optimization_worker.research_result_candidates import result_without_gallery_skips
        a={'platform':'shein-us','item_id':'1'}
        pending={'result':{'status':'complete','candidates':[a],'supplemental_candidates':[]},
                 'gallery_skips':[{'identity':'shein-us:1','reason':'retry_exhausted'}],
                 'gallery_failures':{'shein-us:1':[{'stage':'gallery','code':'gallery_navigation_failed','attempt_id':'a','timestamp':'2026-01-01T00:00:00+00:00'}]}}
        result=result_without_gallery_skips(pending)
        self.assertEqual(result['status'],'empty')
        self.assertTrue(result['reason'])
        self.assertEqual(result['gallery_skips'][0]['identity'],'shein-us:1')
        self.assertEqual(result['gallery_skips'][0]['failures'][0]['code'],'gallery_navigation_failed')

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
