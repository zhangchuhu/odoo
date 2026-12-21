import os
import plistlib
import unittest
from unittest.mock import patch
from optimization_worker.research_launchd import plist_bytes, service_environment


class RankedReport(unittest.TestCase):
    def test_missing_is_not_zero(self):
        from scripts.report_ranked_dresses import report_runs
        result=report_runs([], [dict(style='a',executed=False),
                                dict(style='b',selected=0,hits=0,qualified=0,k=2)])
        self.assertIsNone(result['by_style']['a']['trial'])
        self.assertEqual(result['trial']['zero_selected'],['b'])
        self.assertIsNone(result['trial']['macro_precision'])
        self.assertEqual(result['trial']['full_rate'],0)
        self.assertFalse(result['comparable'])

    def test_macro_precision(self):
        from scripts.report_ranked_dresses import report_runs
        rows=[dict(style='a',selected=10,hits=8,qualified=12,k=10,elapsed=120),
              dict(style='b',selected=2,hits=1,qualified=2,k=10,elapsed=60)]
        result=report_runs(rows,rows)
        self.assertEqual(result['trial']['macro_precision'],0.65)
        self.assertEqual(result['trial']['full_rate'],0.5)
        self.assertEqual(result['trial']['qualified'],14)
        self.assertEqual(result['trial']['hits_per_minute'],3)
        with self.assertRaises(ValueError):
            report_runs([], [dict(rows[0],hits=11)])

    def test_scoped_gates(self):
        settings=dict(SHEIN_RANKED_SNAPSHOTS='12,14',SHEIN_RANKED_SORTS='triple',SHEIN_RANKED_BATCH='5')
        with patch.dict(os.environ,settings,clear=True):
            env=plistlib.loads(plist_bytes('/repo','/private',scoped=True))['EnvironmentVariables']
            self.assertNotIn('SHEIN_RANKED_SORTS',plistlib.loads(plist_bytes('/repo','/private'))['EnvironmentVariables'])
        values=dict(ODOO_API_KEY='test',ODOO_OPTIMIZATION_URL='http://127.0.0.1:8069',
                    OPTIMIZATION_JOURNAL='j',OPTIMIZATION_HOST_SESSION='s')
        with patch.dict(os.environ,env,clear=True):
            forwarded=service_environment(values,'/repo','/private','/home',scoped=True)
        self.assertEqual({k:forwarded[k] for k in settings},settings)
