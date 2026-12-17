from pathlib import Path
import plistlib
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from optimization_worker import screening_launchd, screening_worker


class WorkerTests(unittest.TestCase):
    def test_launch_agent(self):
        plist = plistlib.loads(screening_launchd.build_plist(Path('/test')))
        self.assertEqual(plist['Label'], 'local.odoo.mercado-screening')
        self.assertTrue(plist['KeepAlive'])
        self.assertEqual(plist['ProgramArguments'][-1], '--serve')
        self.assertEqual(screening_worker.IDLE, 5)
