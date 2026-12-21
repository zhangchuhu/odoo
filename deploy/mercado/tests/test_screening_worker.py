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

    def test_registry_reloaded_before_each_transaction(self):
        from unittest.mock import MagicMock, patch
        fake = MagicMock()
        registry = MagicMock()
        fake.orm.registry.Registry.return_value = registry
        registry.check_signaling.return_value = registry
        with patch.dict(sys.modules, {'odoo':fake, 'odoo.orm.registry':fake.orm.registry}), \
             patch.object(screening_worker,'ConfigParser',MagicMock()), \
             patch.object(screening_worker,'db_target',MagicMock()), \
             patch.object(sys,'argv',['worker','--once']), patch.object(sys,'path',list(sys.path)):
            screening_worker.main()
        self.assertEqual(registry.check_signaling.call_count,2)
