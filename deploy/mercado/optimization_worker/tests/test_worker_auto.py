import os
from unittest.mock import patch
from test_quick_gallery import GalleryCase, quick
from optimization_worker.direct_collection_mode import gallery_mode
from optimization_worker.frozen_gallery import local_only
from optimization_worker.interactive_dispatcher import research_prompt

AUTO = 'worker_auto'
KEY = 'OPTIMIZATION_SHEIN_GALLERY_MODE'


class AutoCase(GalleryCase):
    mode = AUTO

    def setUp(self):
        super().setUp()
        self.pending = self.record['collector_pending']
        self.pending.update(candidate_import_v1=True)
        self.pending['result']['ranking_manifest'] = {'k': 1}
        self.save()
        self.bridge.close()
        self.bridge = self.reopen()


class AutoRouting(AutoCase):
    def test_mode_matrix(self):
        for mode in ('legacy', 'compact', 'worker', AUTO, 'invalid'):
            with patch.dict(os.environ, {KEY: mode}):
                self.assertEqual(gallery_mode(self.record), mode if mode != 'invalid' else 'legacy')
        for change in ({'selection_mode':'visual'}, {'platform':'mercado-libre-mx'}):
            other = quick()
            payload = other['context']['snapshot']['payload']
            payload['homepage_selection' if 'selection_mode' in change else 'collection_config'].update(change)
            self.assertEqual(gallery_mode(other),'legacy')
        self.pending.pop('candidate_import_v1')
        self.assertEqual(gallery_mode(self.record),'worker')

    def test_local_before_probe(self):
        self.assertFalse(local_only(self.record))
        self.pending['gallery_manifests'] = {self.identity:dict(images=['source'])}
        self.assertTrue(local_only(self.record))
        self.save()
        self.assertEqual(self.socket()['binding']['gallery_step']['stage'],'worker')
        self.pending['candidate_uploads'] = {self.identity+':0':dict(state='unknown')}
        self.assertTrue(local_only(self.record))
        self.pending.pop('gallery_manifests')
        self.pending.pop('candidate_uploads')
        self.pending['gallery_failure_intent'] = dict(identity=self.identity)
        self.assertTrue(local_only(self.record))


class AutoHandoff(AutoCase):
    def setUp(self):
        from optimization_worker import host_session
        self.original_records = host_session.worker_records
        self.original_fence = host_session.fence
        super().setUp()

    def test_search_seal_then_exit(self):
        for rounds in (False,True):
            action = dict(quick(), state='prepared', action='browse_research')
            action['context']['snapshot']['payload']['collection_config']['homepage_rounds'] = rounds
            prompt = research_prompt(action)
            self.assertIn('round_submission=gallery',prompt)
            self.assertNotIn('导出图库清单',prompt)

    def test_manifest_ack_then_exit(self):
        prompts = [research_prompt(quick(n)) for n in (0,8,100)]
        self.assertEqual(len(set(prompts)),1)
        self.assertLessEqual(len(prompts[0]),4000)
        self.assertIn('清单确认后立即结束',prompts[0])
        self.assertIn('--attempt-id', prompts[0])
        for op in ('gallery_advance','direct_gallery_image','HISTORY','调用 finish'):
            self.assertNotIn(op,prompts[0])

    def test_socket_cannot_force_advance(self):
        self.pending['gallery_manifests'] = {self.identity:dict(images=['source'],variant='blue')}
        self.save()
        with patch('optimization_worker.gallery_executor.advance_gallery_step',return_value={'stage':'worker'}) as advance:
            self.assertFalse(self.socket('gallery_advance')['accepted'])
            advance.assert_not_called()

    def test_lost_ack_after_commit(self):
        import json
        from test_homepage_flow import Flow
        from optimization_worker.research_return_bridge import build_bridge
        from optimization_worker.interactive_dispatcher import gallery_advanced
        flow = Flow()
        self.addCleanup(flow.doCleanups)
        with patch('optimization_worker.host_session.worker_records', self.original_records), \
             patch('optimization_worker.host_session.fence', self.original_fence):
            case = flow.quick_gallery_case()
            case.claim['lease_token'] = 'test'
            first = case.store.inspect(case.id)
            winner = first['collector_pending']['result']['candidates'][0]
            ident = 'shein-us:'+winner['item_id']
            variant = json.dumps([winner['raw_url'],[],['Color: Black']])
            photo = dict(order=0,thumbnail='https://img.ltwebstatic.com/thumbs/27.jpg',
                         source='https://img.sheincdn.com/large/99.webp')
            data = dict(identity=ident,observation=dict(identity=ident,detail_url=winner['raw_url'],
                                                    variant=variant,photos=[photo]))
            with self.assertRaises(ValueError):
                case.bridge.call(case.id,'direct_gallery_manifest',data)
            bridge = build_bridge(case.id,case.client,case.store,'unused',ledger_path_override=case.path)
            self.addCleanup(bridge.close)
            bridge.call(case.id,'direct_gallery_manifest',data)
            self.assertTrue(gallery_advanced(case.id,first,case.store.inspect(case.id)))
            with self.assertRaises(ValueError):
                bridge.call(case.id,'gallery_advance',{})


from test_gallery_executor import ExecutorCase
from optimization_worker.research_service import run_local_gallery


class AutoRecovery(ExecutorCase):
    mode = AUTO

    def setUp(self):
        super().setUp()
        self.pending = self.record['collector_pending']
        self.pending['result'].update(ranking_manifest=dict(k=1,proof_version=2),evidence=[dict(source='archive')])
        self.save()

    def advance(self, dispatcher=None):
        return run_local_gallery(self.store,self.client,self.tmp/'journal',self.request,dispatcher=dispatcher)

    def test_host_only_until_import(self):
        self.assertTrue(self.advance())
        self.assertEqual(len(self.uploads),5)
        self.assertEqual(self.imports,[self.identity])
        self.assertFalse(self.advance())

    def test_restart_after_second_photo(self):
        for n in range(2):
            self.receipt(self.identity,n)
        self.advance()
        self.assertEqual(self.uploads,[(self.identity,n) for n in [2,3,4]])

    def test_timeout_after_server_commit(self):
        from contextlib import closing
        import sqlite3
        from optimization_worker.interactive_dispatcher import Dispatcher
        self.pending['result']['ranking_manifest']['k'] = 2
        self.pending['result']['candidates'].append(dict(self.candidate,item_id='456'))
        self.save()
        for n in range(3):
            self.receipt(self.identity,n,'unknown' if n==2 else 'confirmed')
        path = self.tmp/'dispatch'
        d = Dispatcher(path,self.store)
        with closing(sqlite3.connect(path)) as db, db:
            for checkpoint in ('unrelated','prior'):
                db.execute("INSERT INTO invocations VALUES(?,?,'unknown')",(self.request,checkpoint))
        with patch('optimization_worker.candidate_image_upload.reconcile',
                   side_effect=lambda *a,**kw:self.receipt(self.identity,kw['order'])) as reconcile:
            self.assertTrue(self.advance(d))
            reconcile.assert_called_once()
        self.assertEqual(self.uploads,[(self.identity,3),(self.identity,4)])
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM invocations WHERE status='unknown'").fetchone()[0],2)
            d.acknowledge_gallery_checkpoint(self.request,'prior')
            self.assertEqual(db.execute("SELECT checkpoint FROM invocations WHERE status='unknown'").fetchall(),[('unrelated',)])

    def test_finish_rechecks_budget(self):
        import time
        from optimization_worker.gallery_executor import advance_gallery_step
        def budget(record):
            if self.imports:
                raise ValueError('budget')
        with self.assertRaisesRegex(ValueError,'budget'):
            advance_gallery_step(self.store,self.client,self.tmp/'journal',self.request,
                                 deadline=time.monotonic()+60,claim=self.claim,ledger=self.tmp/'ledger',
                                 renew=self.fence,check_budget=budget)
        self.assertEqual(self.imports,[self.identity])
        self.assertEqual(self.store.inspect(self.request)['state'],'candidate_images_pending')

    def test_automatic_diagnostic_allowed(self):
        from optimization_worker.research_return_bridge import _auto_browser_handlers
        handlers = _auto_browser_handlers({'captcha_attempt_diagnostic':lambda *a:None},self.store,self.request)
        self.assertIn('captcha_attempt_diagnostic',handlers)

    def test_pending_failure_across_leases(self):
        self.pending.pop('gallery_manifests')
        self.pending['result']['candidates'].append(dict(self.candidate,item_id='456'))
        self.save()
        self.bridge=self.reopen()
        step=self.socket()['binding']['gallery_step']
        failure=dict(identity=self.identity,stage='gallery',code='gallery_not_available',attempt_id=step['attempt_id'])
        self.client.request.side_effect=TimeoutError()
        self.assertFalse(self.socket('candidate_failure',**failure)['accepted'])
        self.assertEqual(self.socket()['binding']['gallery_step']['stage'],'worker')
        from optimization_worker.research_service import pending_auto_failure
        self.assertTrue(pending_auto_failure(self.store.inspect(self.request)))
        self.claim.update(lease_epoch=2,lease_token='rotated')
        self.client.request.side_effect=lambda m,p,b:{k:b['failure'][k] for k in ('identity','attempt_id')}
        self.advance()
        self.assertEqual([c.args[2]['failure']['attempt_id'] for c in self.client.request.call_args_list],
                         [step['attempt_id']]*2)
        self.bridge=self.reopen()
        self.assertEqual(self.client.request.call_args.args[2]['lease_epoch'],2)
        self.assertFalse(pending_auto_failure(self.store.inspect(self.request)))
        retry=self.socket()['binding']['gallery_step']
        self.assertNotEqual(retry['attempt_id'],step['attempt_id'])
        self.assertEqual(self.socket('candidate_failure',**dict(failure,attempt_id=retry['attempt_id']))['failure']['decision'],'skipped')
        self.assertEqual(self.socket()['binding']['gallery_step']['stage'],'worker')
        self.bridge=self.reopen()
        self.assertEqual(self.socket()['binding']['gallery_step']['identity'],'shein-us:456')

    def test_budget_during_upload(self):
        from optimization_worker.ranked_import import park
        def stop(*args, **kw):
            self.send(*args,**kw)
            park(self.record,'ranked_budget_exhausted',self.identity)
            self.save()
        with patch('optimization_worker.candidate_image_upload.send',side_effect=stop):
            self.advance()
        self.assertEqual(self.uploads,[(self.identity,0)])
        self.assertFalse(self.advance())

import json
import unittest
import tempfile
from pathlib import Path
from optimization_worker import research_bridge_socket as cli


class AutoExport(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.sock = root/'bridge'
        self.sock.touch()
        self.download = root/'Downloads'
        self.download.mkdir()
        home = patch.object(Path,'home',return_value=root)
        home.start()
        self.addCleanup(home.stop)
        self.stem = 'shein-gallery-123-' + 'a'*32
        self.step = dict(stage='manifest',identity='shein-us:123',export_prefix='shein-gallery-123-')
        self.msg = dict(operation='direct_gallery_manifest',data=dict(identity=self.step['identity'],
                        observation=dict(identity=self.step['identity'],variant='current')))
        sender = patch.object(cli,'send',return_value=dict(accepted=True,binding=dict(gallery_step=self.step)))
        self.send = sender.start()
        self.addCleanup(sender.stop)

    def test_current_numbered_file(self):
        for suffix in ('',' (1)',' (12)'):
            name = self.stem+suffix+'.json'
            (self.download/name).write_text(json.dumps(self.msg))
            self.assertEqual(cli._gallery_export(self.sock,name),self.msg)
            (self.download/name).write_text('stale')
        self.assertIn('--gallery-export', cli_prompt())

    def test_wrong_variant_or_stale_download(self):
        path = self.download/(self.stem+'.json')
        for msg in (dict(self.msg,operation='finish'),dict(self.msg,data=dict(self.msg['data'],identity='shein-us:2'))):
            path.write_text(json.dumps(msg))
            with self.assertRaises(ValueError):
                cli._gallery_export(self.sock,path.name)
        path.write_text(json.dumps(self.msg))
        os.utime(path,(1,1))
        with self.assertRaises(ValueError):
            cli._gallery_export(self.sock,path.name)
        with path.open('wb') as f:
            f.truncate(cli._MAX+1)
        with self.assertRaises(ValueError):
            cli._gallery_export(self.sock,path.name)
        path.unlink()
        path.symlink_to(self.sock)
        with self.assertRaises((OSError,ValueError)):
            cli._gallery_export(self.sock,path.name)
        path.unlink()
        os.mkfifo(path)
        with self.assertRaises(ValueError):
            cli._gallery_export(self.sock,path.name)

    def test_no_directory_scan(self):
        with patch.object(os,'open') as op,patch.object(os,'listdir') as ls,patch.object(os,'scandir') as scan:
            for name in ('../'+self.stem+'.json',self.stem.replace('123','124')+'.json',
                         self.stem+' (0).json',self.stem+'.json.crdownload',self.stem+' (01).json'):
                with self.assertRaises(ValueError):
                    cli._gallery_export(self.sock,name)
            self.step['stage']='worker'
            with self.assertRaises(ValueError):
                cli._gallery_export(self.sock,self.stem+'.json')
            op.assert_not_called()
            ls.assert_not_called()
            scan.assert_not_called()


def cli_prompt():
    with patch.dict(os.environ,{KEY:AUTO}):
        return research_prompt(quick())


class AutoMetrics(unittest.TestCase):
    def setUp(self):
        import sqlite3
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE invocation_telemetry(id INTEGER PRIMARY KEY,request_id,stage,code,timestamp)')
        self.log('one',('process','started'),('gallery_mode',AUTO),('gallery_stage','not_gallery'),
                 ('usage_tokens','99:50:1'),('usage_tokens','120:60:8'),('codex_event','turn_completed'),('process','ok'))

    def log(self,req,*events):
        self.db.executemany('INSERT INTO invocation_telemetry(request_id,stage,code) VALUES(?,?,?)',
                            [(req,*e) for e in events])

    def test_timeout_usage_incomplete(self):
        from optimization_worker.gallery_diagnostics import usage_summary
        self.log('one',('process','started'),('process','timeout'))
        result = usage_summary(self.db,'one',1)
        self.assertEqual(result['known_total_tokens'],128)
        self.assertTrue(result['incomplete'])
        self.assertIsNone(result['tokens_per_item'])
        self.assertEqual(result['timeouts'],1)

    def test_two_leases_one_task(self):
        from optimization_worker.gallery_diagnostics import usage_summary
        self.log('two',('process','started'),('gallery_stage','manifest'),('bridge','binding_status:ok'),
                 ('usage_tokens','10:2:4'),('codex_event','turn_completed'),('process','ok'))
        result = usage_summary(self.db,['one','two'],1)
        self.assertEqual(result['tokens_per_item'],142)
        self.assertEqual(result['uncached_input_tokens'],68)
        self.assertEqual(result['gallery_launches'],1)
        self.assertEqual(result['binding_queries'],1)
        self.assertEqual(result['modes'],[AUTO])

    def test_no_probe_for_local_steps(self):
        from unittest.mock import Mock
        from optimization_worker.research_service import gallery_dispatch_ready
        store = Mock()
        record = quick()
        record.update(collector_pending=dict(candidate_import_v1=True,result=dict(ranking_manifest={'k':1})))
        store.inspect.return_value = record
        probe = Mock(return_value=True)
        with patch.dict(os.environ,{KEY:AUTO}),patch('optimization_worker.frozen_gallery.local_only',return_value=True):
            self.assertFalse(gallery_dispatch_ready(record,probe,probe,store,None,'unused'))
        probe.assert_not_called()

    def test_timeout_before_plan(self):
        import sqlite3
        from contextlib import closing
        from scripts.report_gallery_diagnostics import all_epochs
        with tempfile.TemporaryDirectory() as d:
            def insert(kind,table,cols,values):
                with closing(sqlite3.connect(Path(d)/('research-scoped-'+kind+'.sqlite'))) as db,db:
                    db.execute('CREATE TABLE '+table+'('+cols+')')
                    db.executemany('INSERT INTO '+table+' VALUES('+','.join('?'*len(values[0]))+')',values)
            claim = dict(id=1,lease_epoch=1,company_id=3,input_hash='same',snapshot_id=5,payload={})
            insert('worker','runs','record',[(json.dumps(dict(request_id='a',claim=claim)),)])
            insert('host','requests','id,record',[('a',json.dumps(dict(request_id='a',payload={},state='unknown')))])
            insert('dispatch','invocation_telemetry','id,request_id,timestamp,stage,code,elapsed_ms',
                   [(1,'a','2026-12-23T07:01:00','process','started',0),
                    (2,'a','2026-12-23T07:31:00','process','timeout',1800000)])
            report = all_epochs(d,1)
            self.assertEqual(report['invocation_usage']['timeouts'],1)
            self.assertTrue(report['invocation_usage']['incomplete'])
            self.assertFalse(report['epochs'][0]['plan_bound'])

    def test_expired_probe_and_budget(self):
        from optimization_worker.research_capability_probe import SingleFlightReadiness
        from test_research_service import RankedDispatchBudgetTest
        clock=[0]
        seen=[]
        guard=SingleFlightReadiness(lambda: seen.append(clock[0]) is None,ttl=2,now=lambda:clock[0])
        for t in [1,2,3]:
            clock[0]=t
            self.assertTrue(guard.ready())
        self.assertEqual(seen,[1,3])
        RankedDispatchBudgetTest().test_gate_checks_before_and_after_browser_probe()
