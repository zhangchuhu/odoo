"""Regression for a research worker losing its renewal loop during gallery collection."""
import sqlite3
import requests
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from optimization_worker.cooperative_research_host import ClaimGate, CooperativeResearchHost
from optimization_worker.host_session import SessionPending, SessionUnknown, worker_records
from optimization_worker.journal import Journal
from optimization_worker.runtime import Worker


class ResearchContentionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'runs.sqlite'
        self.claim = dict(id=832, task_type='research.bestseller', input_hash='hash',
                          lease_epoch=1, lease_token='fixture', heartbeat_seconds=30, payload={})
        self.run = dict(claim=self.claim, request_id='original', phase='host_pending', context={}, sequence=1)
        journal = Journal(self.path, 'fixture')
        journal.save(dict(self.run, claim=dict(self.claim, id=830), request_id='previous', done=True))
        journal.save(self.run)
        journal.close()

    def lock(self, mode):
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        db.execute('BEGIN ' + mode)
        db.execute('SELECT record FROM runs').fetchall()
        return db

    def test_pending_gallery_renews_without_writing_under_a_reader(self):
        self.lock('DEFERRED')
        client = Mock(identity='fixture', timeout=1)
        provider = Mock(durable_session=True)
        provider.run.side_effect = SessionPending()
        worker = Worker(client, self.path, providers={'research.bestseller': provider})
        connect = sqlite3.connect
        with patch('sqlite3.connect', lambda path: connect(path, timeout=.02)):
            self.assertEqual(worker.once(allow_claim=False), 'host_pending')
        client.heartbeat.assert_called_once_with(self.claim)
        client.submit.assert_not_called()
        self.assertEqual(worker_records(self.path, active_only=True), [self.run])
        self.assertEqual(len(worker_records(self.path)), 2)

    def test_locked_journal_open_releases_file_lock_and_worker_recovers(self):
        lock = self.lock('EXCLUSIVE')
        recovered = threading.Event()
        path = self.path

        class Reader:
            def once(self, **kwargs):
                journal = Journal(path, 'fixture')
                journal.close()
                recovered.set()
                return 'host_pending'

        connect = sqlite3.connect
        def fast_open(path):
            return connect(path, timeout=.02)

        host = CooperativeResearchHost(ClaimGate(lambda: True), Reader(), lambda: None, poll_seconds=.03)
        with patch('sqlite3.connect', fast_open), self.assertLogs('optimization_worker.cooperative_research_host', 'WARNING') as logs:
            try:
                host.tick()
                for _ in range(100):
                    if logs.output:
                        break
                    threading.Event().wait(.01)
                lock.rollback()
                self.assertTrue(recovered.wait(1), logs.output)
                self.assertFalse(host.worker_failed.is_set())
                self.assertTrue(host.gate.ready())
                self.assertIn('SQLITE_BUSY', logs.output[0])
            finally:
                host.stop_new_claims()
                host.worker_thread.join(1)

    def test_non_lock_operational_error_still_requires_reconciliation(self):
        worker = Mock()
        worker.once.side_effect = sqlite3.OperationalError('private path')
        host = CooperativeResearchHost(ClaimGate(lambda: True), worker, lambda: None)
        with self.assertLogs('optimization_worker.cooperative_research_host', 'ERROR') as logs:
            host.tick()
            host.worker_thread.join(1)
        self.assertEqual(host.tick(), 'reconciliation_required')
        self.assertNotIn('private path', logs.output[0])

    def test_waiting_still_has_the_archived_recovery_phase(self):
        client = Mock(identity='fixture', timeout=1)
        client.submit.return_value = {'state': 'waiting'}
        provider = Mock(durable_session=True)
        provider.run.side_effect = SessionUnknown()
        worker = Worker(client, self.path, providers={'research.bestseller': provider})
        self.assertEqual(worker.once(allow_claim=False), 'waiting')
        saved = next(r for r in worker_records(self.path) if r['request_id'] == 'original')
        self.assertEqual((saved['phase'], saved['outcome']), ('calling', 'waiting'))

    def test_busy_session_poll_preserves_request_instead_of_reporting_unknown(self):
        db = self.lock('IMMEDIATE')
        try:
            with sqlite3.connect(self.path, timeout=.01) as writer:
                writer.execute('DELETE FROM runs')
        except sqlite3.OperationalError as exc:
            busy = exc
        finally:
            db.rollback()
            writer.close()
        provider = Mock(durable_session=True)
        provider.run.side_effect = [busy, SessionPending()]
        client = Mock(identity='fixture', timeout=1)
        worker = Worker(client, self.path, providers={'research.bestseller': provider})
        with self.assertRaises(sqlite3.OperationalError):
            worker.once(allow_claim=False)
        self.assertEqual(worker.once(allow_claim=False), 'host_pending')
        self.assertEqual([call.args[-1] for call in provider.run.call_args_list], ['original'] * 2)
        client.submit.assert_not_called()
        client.claim.assert_not_called()


class GalleryTimeoutTests(unittest.TestCase):
    @patch('optimization_worker.gallery_download.requests.Session')
    def test_retry_only_the_original_get_after_renewal(self, session):
        from optimization_worker.gallery_download import fetch_gallery_original
        url = 'https://http2.mlstatic.com/verified.webp'
        get = session.return_value.__enter__.return_value.get
        get.side_effect = requests.Timeout()
        renew = Mock()
        with self.assertRaisesRegex(ValueError, '超时'):
            fetch_gallery_original(url, 'mercado-libre-mx', renew)
        renew.assert_called_once_with()
        self.assertEqual([c.args for c in get.call_args_list], [(url,), (url,)])
        self.assertTrue(all(not c.kwargs['allow_redirects'] for c in get.call_args_list))
        self.assertEqual(get.call_args_list[-1].kwargs["timeout"], (20, 20))

    def test_invalid_source_does_not_retry(self):
        from optimization_worker.gallery_download import fetch_gallery_original
        renew = Mock()
        with self.assertRaisesRegex(ValueError, '允许范围'):
            fetch_gallery_original('https://example.org/image.webp', 'mercado-libre-mx', renew)
        renew.assert_not_called()
