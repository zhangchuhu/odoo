import sqlite3
import unittest

from optimization_worker.captcha_attempt_checkpoint import initialize, reserve_attempt, attempts


class CaptchaAttemptCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:');initialize(self.db);self.addCleanup(self.db.close)
        self.task=(4,7,9);self.challenge='a'*64

    def test_attempt_reservation_is_idempotent_and_survives_lease_change(self):
        self.assertEqual(reserve_attempt(self.db,self.task,self.challenge,'action-a',fence=lambda:True),1)
        self.assertEqual(reserve_attempt(self.db,self.task,self.challenge,'action-a',fence=lambda:True),1)
        self.assertEqual(reserve_attempt(self.db,self.task,self.challenge,'action-b',fence=lambda:True),2)
        self.assertEqual(reserve_attempt(self.db,self.task,self.challenge,'action-c',fence=lambda:True),3)
        with self.assertRaises(ValueError):reserve_attempt(self.db,self.task,self.challenge,'action-d',fence=lambda:True)
        self.assertEqual(attempts(self.db,self.task,self.challenge),3)

    def test_control_failure_is_reported_separately_from_sent_and_unknown_actions(self):
        from optimization_worker.captcha_attempt_checkpoint import record_attempt_diagnostic, request_attempt_counts
        for action, outcome in [('first','action_not_started_control_unavailable'),('second','action_started'),('third','action_not_started_unknown')]:
            reserve_attempt(self.db,self.task,self.challenge,action,fence=lambda:True)
            for event in ('attempt_reserved',outcome):
                record_attempt_diagnostic(self.db,self.task,self.challenge,action,event,fence=lambda:True,request_id='request',lease_epoch=1)
        self.assertEqual(request_attempt_counts(self.db,'request',1),dict(reserved=3,started=1,not_started=1,unknown=1))

    def test_new_event_requires_verified_clear_and_durable_progress(self):
        from optimization_worker.captcha_attempt_checkpoint import current_challenge, mark_verified
        first=current_challenge(self.db,self.task,'{"imports":1}',fence=lambda:True)
        reserve_attempt(self.db,self.task,first,'a',fence=lambda:True)
        self.assertEqual(current_challenge(self.db,self.task,'{"imports":2}',fence=lambda:True),first)
        mark_verified(self.db,self.task,fence=lambda:True)
        self.assertEqual(current_challenge(self.db,self.task,'{"imports":1}',fence=lambda:True),first)
        self.assertEqual(current_challenge(self.db,self.task,'{"imports":0}',fence=lambda:True),first)
        second=current_challenge(self.db,self.task,'{"imports":2}',fence=lambda:True)
        self.assertNotEqual(first,second)
        self.assertEqual(reserve_attempt(self.db,self.task,second,'b',fence=lambda:True),1)
        self.assertEqual(attempts(self.db,self.task,first),1)
        with self.assertRaises(ValueError):reserve_attempt(self.db,self.task,second,'a',fence=lambda:True)

    def test_legacy_attempts_are_preserved_without_claiming_they_belong_to_event(self):
        import hashlib
        from optimization_worker.captcha_attempt_checkpoint import current_challenge
        legacy=hashlib.sha256(('home-captcha:'+':'.join(map(str,self.task))).encode()).hexdigest()
        reserve_attempt(self.db,self.task,legacy,'old-1',fence=lambda:True)
        reserve_attempt(self.db,self.task,legacy,'old-2',fence=lambda:True)
        current=current_challenge(self.db,self.task,'checkpoint',fence=lambda:True)
        self.assertEqual(self.db.execute('SELECT legacy_unattributed FROM captcha_challenge_events WHERE challenge_id=?',(current,)).fetchone()[0],2)
        self.assertEqual(attempts(self.db,self.task,legacy),2)
        self.assertEqual(attempts(self.db,self.task,current),0)

    def test_consumed_verified_watch_marks_only_active_event(self):
        from optimization_worker.captcha_attempt_checkpoint import current_challenge
        from optimization_worker.home_verification_watch import initialize as initialize_watch,arm,observe,consume
        initialize_watch(self.db)
        challenge=current_challenge(self.db,self.task,'{"imports":0}',fence=lambda:True)
        scope=(*self.task,1);binding={'tab_id':1,'window_id':2,'session_id':'a'*32}
        arm(self.db,'request',scope,'gallery',{'product_id':'123','platform':'shein-us','checkpoint':'a'*64},binding,fence=lambda:True)
        observe(self.db,'request',scope,binding,{'url':'https://us.shein.com/x-p-123.html','product_id':'123','blocked':False,
            'gallery':{'version':1,'checkpoint':'a'*64,'area':'viewer','width':800,'height':1000}},authorize=lambda:True)
        consume(self.db,'request',scope)
        self.assertIsNotNone(self.db.execute('SELECT verified_at FROM captcha_challenge_events WHERE challenge_id=?',(challenge,)).fetchone()[0])
        self.assertNotEqual(current_challenge(self.db,self.task,'{"imports":1}',fence=lambda:True),challenge)

    def test_repeated_reservation_under_concurrency_never_exceeds_three(self):
        import tempfile
        from concurrent.futures import ThreadPoolExecutor
        with tempfile.NamedTemporaryFile() as file:
            with sqlite3.connect(file.name) as db:initialize(db)
            def reserve(n):
                try:
                    with sqlite3.connect(file.name,timeout=10) as db:
                        db.execute('BEGIN IMMEDIATE')
                        return reserve_attempt(db,self.task,self.challenge,'action-'+str(n),fence=lambda:True)
                except ValueError:return None
            with ThreadPoolExecutor(max_workers=8) as pool:results=list(pool.map(reserve,range(8)))
            self.assertEqual(sorted(x for x in results if x is not None),[1,2,3])

    def test_attempts_are_isolated_and_fenced(self):
        with self.assertRaises(ValueError):reserve_attempt(self.db,self.task,self.challenge,'action-a',fence=lambda:False)
        self.assertEqual(attempts(self.db,self.task,self.challenge),0)
        self.assertEqual(reserve_attempt(self.db,self.task,'b'*64,'action-a',fence=lambda:True),1)
        self.assertEqual(attempts(self.db,(4,8,9),'b'*64),0)
        with self.assertRaises(ValueError):reserve_attempt(self.db,self.task,'123456','action-a',fence=lambda:True)

    def test_diagnostics_are_scoped_fenced_and_do_not_store_page_content(self):
        from optimization_worker.captcha_attempt_checkpoint import record_attempt_diagnostic
        reserve_attempt(self.db,self.task,self.challenge,'action-a',fence=lambda:True)
        with self.assertRaises(ValueError):record_attempt_diagnostic(self.db,self.task,self.challenge,'missing','action_started',fence=lambda:True)
        with self.assertRaises(ValueError):record_attempt_diagnostic(self.db,self.task,self.challenge,'action-a','private captcha text',fence=lambda:True)
        with self.assertRaises(ValueError):record_attempt_diagnostic(self.db,self.task,self.challenge,'action-a','tool_succeeded',fence=lambda:True)
        for event in ('action_started','tool_succeeded','page_blocked'):
            self.assertTrue(record_attempt_diagnostic(self.db,self.task,self.challenge,'action-a',event,fence=lambda:True))
        self.assertTrue(record_attempt_diagnostic(self.db,self.task,self.challenge,'action-a','page_blocked',fence=lambda:True))
        rows=self.db.execute('select event,source from captcha_attempt_diagnostics order by rowid').fetchall()
        self.assertEqual(rows,[(e,'host_report') for e in ('action_started','tool_succeeded','page_blocked')])
        with self.assertRaises(ValueError):record_attempt_diagnostic(self.db,self.task,self.challenge,'action-a','tool_failed',fence=lambda:True)
        with self.assertRaises(ValueError):record_attempt_diagnostic(self.db,self.task,self.challenge,'action-a','tab_closed',fence=lambda:False)

    def test_unstarted_attempt_reason_is_recorded_without_guessing(self):
        from optimization_worker.captcha_attempt_checkpoint import record_attempt_diagnostic, finalize_unstarted_attempts
        request='12345678-1234-4234-8234-123456789abc'
        reserve_attempt(self.db,self.task,self.challenge,'unstarted',fence=lambda:True)
        record_attempt_diagnostic(self.db,self.task,self.challenge,'unstarted','attempt_reserved',fence=lambda:True,request_id=request,lease_epoch=1)
        self.assertEqual(finalize_unstarted_attempts(self.db,self.task,request,1,fence=lambda:True),1)
        self.assertEqual(finalize_unstarted_attempts(self.db,self.task,request,1,fence=lambda:True),0)
        events=[r[0] for r in self.db.execute('SELECT event FROM captcha_attempt_diagnostics ORDER BY rowid')]
        self.assertEqual(events,['attempt_reserved','action_not_started_unknown'])

    def test_reported_no_action_and_started_action_are_distinct(self):
        from optimization_worker.captcha_attempt_checkpoint import record_attempt_diagnostic,finalize_unstarted_attempts
        request='12345678-1234-4234-8234-123456789abc'
        for action in ('human','started'):
            reserve_attempt(self.db,self.task,self.challenge,action,fence=lambda:True)
            record_attempt_diagnostic(self.db,self.task,self.challenge,action,'attempt_reserved',fence=lambda:True,request_id=request,lease_epoch=1)
        record_attempt_diagnostic(self.db,self.task,self.challenge,'human','action_not_started_human_required',fence=lambda:True,request_id=request,lease_epoch=1)
        record_attempt_diagnostic(self.db,self.task,self.challenge,'started','action_started',fence=lambda:True,request_id=request,lease_epoch=1)
        self.assertEqual(finalize_unstarted_attempts(self.db,self.task,request,1,fence=lambda:True),0)
        with self.assertRaises(ValueError):record_attempt_diagnostic(self.db,self.task,self.challenge,'human','action_started',fence=lambda:True,request_id=request,lease_epoch=1)
        with self.assertRaises(ValueError):record_attempt_diagnostic(self.db,self.task,self.challenge,'started','action_not_started_uncertain',fence=lambda:True,request_id=request,lease_epoch=1)
