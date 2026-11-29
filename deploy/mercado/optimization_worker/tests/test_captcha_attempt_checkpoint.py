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
        with self.assertRaises(ValueError):reserve_attempt(self.db,self.task,self.challenge,'action-c',fence=lambda:True)
        self.assertEqual(attempts(self.db,self.task,self.challenge),2)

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
