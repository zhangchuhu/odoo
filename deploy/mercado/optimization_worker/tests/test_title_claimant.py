import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from optimization_worker.text_host import build_title_claimant


class TitleClaimantTest(unittest.TestCase):
    def test_title_only_queue_uses_its_own_journal_and_store(self):
        with tempfile.TemporaryDirectory() as root:
            worker, store = build_title_claimant(Mock(identity='local'), Path(root) / 'worker.sqlite')
            self.assertEqual(worker.capabilities, ('title.generate',))
            self.assertEqual(set(worker.providers), {'title.generate'})
            self.assertEqual(Path(worker.journal_path).name, 'title-worker.sqlite')
            self.assertEqual(Path(store.path).name, 'title-host.sqlite')
            from optimization_worker.host_session import worker_records
            self.assertEqual(worker_records(worker.journal_path), [])
