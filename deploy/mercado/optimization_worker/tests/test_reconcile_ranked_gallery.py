import unittest
from unittest.mock import Mock
from scripts import reconcile_ranked_gallery as cli


class Planner(unittest.TestCase):
    def test_881_dry_run_no_writes(self):
        api=Mock()
        plan={'status':'wait_budget','task':881}
        self.assertEqual(cli.execute(plan,{},None,api),plan)
        self.assertFalse(api.mock_calls)

    def test_new_receipt_invalidates_plan(self):
        with self.assertRaises(ValueError):
            cli.execute(dict(status='ready',plan_digest='changed'),{},'old',Mock())

    def test_no_transfer_on_ambiguous_post(self):
        for reason in ['receipt_unknown','timeout',None]:
            with self.assertRaises(ValueError):
                cli.rejected(dict(reason=reason,state='unknown',attempts=552))

    def test_apply_twice_is_idempotent(self):
        api=Mock()
        plan={'status':'already_done','task':881}
        self.assertEqual(cli.execute(plan,{},'same',api),plan)
        self.assertFalse(api.mock_calls)

    def test_budget_not_reset(self):
        self.assertEqual(cli.status(8395,3600,False),'wait_budget')
        self.assertEqual(cli.status(8395,3600,True),'ready')
