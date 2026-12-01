import sqlite3
import unittest


class VerificationWatchTests(unittest.TestCase):
    def setUp(self):
        from optimization_worker.home_verification_watch import initialize
        self.db=sqlite3.connect(':memory:');self.addCleanup(self.db.close);initialize(self.db)
        self.task=(2,42,3,1);self.binding={'tab_id':7,'window_id':8,'session_id':'a'*32}

    def test_search_only_becomes_ready_after_same_page_is_verified(self):
        from optimization_worker.home_verification_watch import arm,observe,ready,armed_info
        arm(self.db,'request',self.task,'search',{'query':'conjunto mujer falda'},self.binding,fence=lambda:True)
        self.assertEqual(armed_info(self.db,'request',self.binding)['task'],self.task)
        with self.assertRaises(ValueError):armed_info(self.db,'request',dict(self.binding,tab_id=4))
        wrong={'url':'https://listado.mercadolibre.com.mx/conjunto','query':'otro','blocked':False}
        with self.assertRaises(ValueError):observe(self.db,'request',self.task,self.binding,wrong,authorize=lambda:True)
        right=dict(wrong,query='conjunto mujer falda')
        with self.assertRaises(ValueError):observe(self.db,'request',self.task,dict(self.binding,tab_id=9),right,authorize=lambda:True)
        with self.assertRaises(ValueError):observe(self.db,'request',self.task,self.binding,dict(right,blocked=True),authorize=lambda:True)
        self.assertTrue(observe(self.db,'request',self.task,self.binding,right,authorize=lambda:True))
        self.assertTrue(observe(self.db,'request',self.task,self.binding,right,authorize=lambda:True))
        self.assertEqual(ready(self.db,'request',self.task)['stage'],'search')

    def test_stale_or_unauthorized_watcher_cannot_resume(self):
        from optimization_worker.home_verification_watch import arm,observe
        arm(self.db,'request',self.task,'search',{'query':'vestido'},self.binding,fence=lambda:True)
        page={'url':'https://listado.mercadolibre.com.mx/vestido','query':'vestido','blocked':False}
        with self.assertRaises(ValueError):observe(self.db,'request',self.task,self.binding,page,authorize=lambda:False)
        with self.assertRaises(ValueError):observe(self.db,'request',(2,42,3,2),self.binding,page,authorize=lambda:True)

    def test_old_readable_page_evidence_expires(self):
        from optimization_worker.home_verification_watch import arm,observe,ready
        arm(self.db,'request',self.task,'search',{'query':'vestido'},self.binding,fence=lambda:True)
        observe(self.db,'request',self.task,self.binding,{'url':'https://listado.mercadolibre.com.mx/vestido','query':'vestido','blocked':False},authorize=lambda:True)
        self.db.execute('UPDATE home_verification_watch SET verified_at=verified_at-601')
        self.assertIsNone(ready(self.db,'request',self.task))

    def test_gallery_events_preserve_consumed_history_and_bind_current_product(self):
        from optimization_worker.home_verification_watch import arm,observe,consume,armed_info
        first={'product_id':'123','platform':'shein-us','checkpoint':'b'*64}
        second={'product_id':'456','platform':'shein-us','checkpoint':'c'*64}
        arm(self.db,'request',self.task,'gallery',first,self.binding,fence=lambda:True)
        observe(self.db,'request',self.task,self.binding,{'url':'https://us.shein.com/x-p-123.html','product_id':'123','blocked':False,'gallery':{'version':1,'checkpoint':'b'*64,'area':'viewer','width':800,'height':800}},authorize=lambda:True)
        consume(self.db,'request',self.task)
        arm(self.db,'request',self.task,'gallery',second,self.binding,fence=lambda:True)
        self.assertEqual(armed_info(self.db,'request',self.binding)['expected'],second)
        with self.assertRaises(ValueError):
            observe(self.db,'request',self.task,self.binding,{'url':'https://us.shein.com/x-p-123.html','product_id':'123','blocked':False,'gallery':{'version':1,'checkpoint':'b'*64,'area':'viewer','width':800,'height':800}},authorize=lambda:True)
        self.assertEqual(self.db.execute('select status from home_verification_watch order by created').fetchall(),[('consumed',),('armed',)])

    def test_old_shein_gallery_receipt_cannot_confirm_clearance(self):
        from optimization_worker.home_verification_watch import arm, observe, ready
        arm(self.db, 'request', self.task, 'gallery', {'product_id':'123','platform':'shein-us'},
            self.binding, fence=lambda:True)
        with self.assertRaises(ValueError):
            observe(self.db, 'request', self.task, self.binding,
                {'url':'https://us.shein.com/x-p-123.html','product_id':'123','blocked':False},
                authorize=lambda:True)
        self.assertIsNone(ready(self.db, 'request', self.task))

    def test_legacy_migration_preserves_record_and_is_idempotent(self):
        from optimization_worker.home_verification_watch import initialize
        db=sqlite3.connect(':memory:');self.addCleanup(db.close)
        db.execute('''CREATE TABLE home_verification_watch(request_id TEXT,company_id INTEGER,task_id INTEGER,snapshot_id INTEGER,lease_epoch INTEGER,stage TEXT,expected TEXT,binding TEXT,created REAL,status TEXT,verified_at REAL,PRIMARY KEY(request_id,company_id,task_id,snapshot_id,lease_epoch))''')
        db.execute("INSERT INTO home_verification_watch VALUES ('request',2,42,3,1,'detail','{}','{}',1,'consumed',2)")
        initialize(db);initialize(db)
        self.assertEqual(db.execute('select request_id,status,verified_at from home_verification_watch').fetchall(), [('request','consumed',2.0)])

    def test_superseding_previous_candidate_preserves_old_evidence(self):
        from optimization_worker.home_verification_watch import arm,observe,armed_info
        old={'product_id':'123','platform':'shein-us'};new={'product_id':'456','platform':'shein-us'}
        arm(self.db,'request',self.task,'detail',old,self.binding,fence=lambda:True)
        observe(self.db,'request',self.task,self.binding,{'url':'https://us.shein.com/x-p-123.html','product_id':'123','blocked':False},authorize=lambda:True)
        with self.assertRaises(ValueError):arm(self.db,'request',self.task,'gallery',new,self.binding,fence=lambda:True)
        arm(self.db,'request',self.task,'gallery',new,self.binding,fence=lambda:True,supersede=True)
        self.assertEqual(armed_info(self.db,'request',self.binding)['expected'],new)
        self.assertEqual(self.db.execute('select status from home_verification_watch order by event_id').fetchall(),[('superseded',),('armed',)])

    def test_watch_diagnostics_are_event_scoped_and_allowlisted(self):
        from optimization_worker.home_verification_watch import arm,armed_info,record_watch_diagnostic
        arm(self.db,'request',self.task,'detail',{'product_id':'123','platform':'shein-us'},self.binding,fence=lambda:True)
        event=armed_info(self.db,'request',self.binding)['event_id']
        for code in ('watch_started','page_blocked','page_cleared','tab_closed'):
            self.assertTrue(record_watch_diagnostic(self.db,'request',self.task,self.binding,event,code,authorize=lambda:True))
        with self.assertRaises(ValueError):record_watch_diagnostic(self.db,'request',self.task,self.binding,event,'secret page text',authorize=lambda:True)
        with self.assertRaises(ValueError):record_watch_diagnostic(self.db,'request',self.task,self.binding,event+1,'tab_closed',authorize=lambda:True)
        with self.assertRaises(ValueError):record_watch_diagnostic(self.db,'request',self.task,self.binding,event,'page_blocked',authorize=lambda:False)
        self.assertEqual([x[0] for x in self.db.execute('select code from verification_watch_diagnostics order by id')],['watch_started','page_blocked','page_cleared','tab_closed'])
