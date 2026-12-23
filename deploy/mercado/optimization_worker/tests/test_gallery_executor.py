import time
from unittest.mock import patch

from test_quick_gallery import GalleryCase, quick
from optimization_worker.interactive_dispatcher import research_prompt


class ExecutorCase(GalleryCase):
    mode = 'worker'

    def setUp(self):
        super().setUp()
        self.record['collector_pending'].update(candidate_import_v1=True,
            gallery_manifests={self.identity: dict(images=['img'+str(n) for n in range(5)], variant='grey')})
        self.save()
        self.uploads = []
        self.imports = []
        self.enterContext(patch('optimization_worker.visual_candidate.VisualCandidate.reuse_first_photo', return_value=None))
        self.enterContext(patch('optimization_worker.gallery_download.fetch_gallery_original', return_value=b'data'))
        self.enterContext(patch('optimization_worker.candidate_image_upload.send', side_effect=self.send))
        self.enterContext(patch('optimization_worker.candidate_image_upload.import_candidate', side_effect=self.commit))
        self.enterContext(patch('optimization_worker.candidate_image_upload.finish', side_effect=self.complete))

    def send(self, store, request, claim, identity, path, screenshot, client, renew, *, order, source):
        self.assertEqual(path.read_bytes(), b'data')
        self.assertEqual(source, 'img'+str(order))
        self.uploads.append((identity, order))
        self.receipt(identity, order)

    def receipt(self, identity, order, state='confirmed'):
        self.record = self.store.inspect(self.request)
        uploads = self.record['collector_pending'].setdefault('candidate_uploads', {})
        uploads[identity+':'+str(order)] = dict(state=state, artifact_id=str(order+1))
        self.save()

    def commit(self, store, request, claim, identity, client, renew, **kw):
        self.record = store.inspect(request)
        self.imports.append(identity)
        self.record['collector_pending'].setdefault('candidate_imports', {})[identity] = dict(
            state='confirmed', library_id=len(self.imports))
        self.save()
        return {'library_id': len(self.imports)}

    def complete(self, *args, **kw):
        self.record = self.store.inspect(self.request)
        self.record['state'] = 'resolved'
        self.save()


class Executor(ExecutorCase):
    def test_advance_one_item(self):
        self.assertEqual(self.socket()['binding']['gallery_step'], dict(stage='worker', identity=self.identity))
        self.assertEqual(self.uploads, [])
        self.assertEqual(self.socket('gallery_advance'), {'accepted': True, 'gallery': {'stage': 'complete'}})
        self.assertEqual(self.uploads, [(self.identity, n) for n in range(5)])
        self.assertEqual(self.imports, [self.identity])
        self.assertFalse(self.socket('gallery_advance')['accepted'])

    def test_restart_uses_only_pending_order(self):
        self.receipt(self.identity, 0)
        self.receipt(self.identity, 1)
        self.bridge = self.reopen()
        self.call('gallery_advance')
        self.assertEqual(self.uploads, [(self.identity, n) for n in [2,3,4]])

    def test_unconfirmed_upload_reconciled_first(self):
        for n in range(3):
            self.receipt(self.identity, n, 'unknown' if n == 2 else 'confirmed')
        with patch('optimization_worker.candidate_image_upload.reconcile',
                   side_effect=lambda *a,**kw:self.receipt(self.identity, kw['order'])) as settle:
            self.call('gallery_advance')
            settle.assert_called_once()
        self.assertEqual(self.uploads, [(self.identity,3), (self.identity,4)])

    def test_unknown_cannot_advance(self):
        self.receipt(self.identity, 0, 'unknown')
        with patch('optimization_worker.candidate_image_upload.reconcile', side_effect=ValueError()):
            self.assertEqual(self.call('gallery_advance')['gallery']['stage'], 'paused')
        self.assertEqual(self.uploads, [])
        self.assertEqual(self.store.inspect(self.request)['state'], 'waiting')

    def test_no_unscoped_uploads(self):
        for data in [dict(order=1), dict(identity=self.identity)]:
            self.assertFalse(self.socket('gallery_advance', **data)['accepted'])
        self.assertFalse(self.socket('direct_gallery_image', identity=self.identity, order=0)['accepted'])
        self.fence.side_effect = ValueError('cancelled')
        self.assertFalse(self.socket('gallery_advance')['accepted'])
        self.assertFalse(self.uploads)

    def test_prompt_search_and_resume(self):
        for action in (quick(), dict(quick(), state='prepared', action='browse_research')):
            prompt = research_prompt(action)
            self.assertIn('--operation gallery_advance', prompt)
            self.assertNotIn('提交 direct_gallery_image', prompt)

    def test_pre_dispatch_resume_and_budget(self):
        from optimization_worker.research_service import run_local_gallery
        self.assertTrue(run_local_gallery(self.store, self.client, self.tmp/'journal', self.request))
        self.assertEqual(self.imports, [self.identity])
        self.assertFalse(run_local_gallery(self.store, self.client, self.tmp/'journal', self.request))

    def test_lost_import_does_not_repeat_images(self):
        for n in range(5):
            self.receipt(self.identity,n)
        self.record['collector_pending']['candidate_imports'] = {self.identity: {'state':'unknown'}}
        self.save()
        self.assertEqual(self.call('gallery_advance')['gallery']['stage'], 'complete')
        self.assertEqual(self.uploads, [])
        self.assertEqual(self.imports, [self.identity])

    def test_budget_stops_before_network(self):
        from optimization_worker.gallery_executor import advance_gallery_step
        with self.assertRaisesRegex(ValueError,'budget'):
            advance_gallery_step(self.store, self.client, self.tmp/'journal', self.request,
                                 deadline=time.monotonic()+60, claim=self.claim, ledger=self.tmp/'ledger',
                                 renew=self.fence, check_budget=lambda record: self.fail_budget())
        self.assertEqual(self.uploads, [])

    def fail_budget(self):
        raise ValueError('budget')

    def test_failed_download_parks_only_current_request(self):
        from optimization_worker.collector_progress import CollectorProgressError
        from optimization_worker.research_service import run_local_gallery
        with patch('optimization_worker.gallery_download.fetch_gallery_original',
                   side_effect=CollectorProgressError('visual_photo_source_timeout','timeout')):
            self.assertTrue(run_local_gallery(self.store, self.client, self.tmp/'journal', self.request))
        self.assertFalse(self.uploads)
        self.assertEqual(self.store.inspect(self.request)['state'], 'waiting')

    def test_existing_gallery_recovered_before_download(self):
        self.record['collector_pending']['ledger_v1'] = True
        self.save()
        def recover(*args):
            self.commit(self.store, self.request, self.claim, self.identity, self.client, self.fence)
            self.record['collector_pending']['gallery_recoveries'] = {self.identity:{}}
            self.save()
            return {'library_id':1}
        with patch('optimization_worker.gallery_recovery.recover_candidate', side_effect=recover):
            self.call('gallery_advance')
        self.assertEqual(self.uploads, [])

    def test_registered_budget_pause_returns_progress(self):
        from optimization_worker.research_service import run_local_gallery
        from optimization_worker.ranked_import import park, BUDGET
        def hit_limit(*args, **kwargs):
            park(self.record,BUDGET,self.identity)
            self.save()
            raise ValueError('Ranked gallery budget exhausted')
        with patch('optimization_worker.gallery_executor.send_current_image', side_effect=hit_limit):
            self.assertTrue(run_local_gallery(self.store,self.client,self.tmp/'journal',self.request))
        self.assertFalse(self.uploads)

    def test_unknown_invocation_acknowledged_after_confirmed_readback(self):
        import sqlite3
        from contextlib import closing
        from optimization_worker.research_service import run_local_gallery
        from optimization_worker.interactive_dispatcher import Dispatcher
        self.record['collector_pending']['result']['candidates'].append(dict(self.candidate,item_id='456'))
        self.save()
        self.receipt(self.identity,0,'unknown')
        path = self.tmp/'old'
        dispatcher = Dispatcher(path,self.store)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('INSERT INTO invocations VALUES (?,?,?)',(self.request,'old','unknown'))
        with patch('optimization_worker.candidate_image_upload.reconcile',
                   side_effect=lambda *a,**kw:self.receipt(self.identity, kw['order'])):
            self.assertTrue(run_local_gallery(self.store,self.client,self.tmp/'journal',self.request,dispatcher=dispatcher))
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT status FROM invocations").fetchone(),('reconciled',))

    def test_invalid_image_does_not_escape_to_host(self):
        from optimization_worker.research_service import run_local_gallery
        with patch('optimization_worker.candidate_image_upload.send',side_effect=OSError('image decode')):
            self.assertTrue(run_local_gallery(self.store,self.client,self.tmp/'journal',self.request))
        self.assertEqual(self.store.inspect(self.request)['state'],'waiting')
