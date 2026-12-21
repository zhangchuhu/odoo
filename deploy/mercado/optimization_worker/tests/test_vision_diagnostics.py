import io
import json
import subprocess
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from optimization_worker.multimodal_probe import probe_multimodal
from optimization_worker.research_capability_probe import check_research_capabilities
from optimization_worker.research_service import build_live_adapters

PROXY = 'http://127.0.0.1:7897'


class VisionDiagnosticsTests(unittest.TestCase):
    def test_repeated_live_timeouts_show_last_event_and_duration_without_cli_data(self):
        def stall(args, **kwargs):
            output = (b'{"type":"turn.started","id":"secret"}\n'
                      b'{"type":"error","message":"secret"}\n{"type":"secret"}\n{"ty')
            raise subprocess.TimeoutExpired(args, kwargs['timeout'], output=output, stderr=b'secret')
        vision = build_live_adapters({'home':'/tmp', 'proxy':PROXY}, None, {'vision':120})['vision']
        logs = io.StringIO()
        with patch.dict('os.environ', PATH='/nonexistent'), redirect_stderr(logs), patch('subprocess.run', side_effect=stall), \
                patch('optimization_worker.multimodal_probe.time.monotonic', side_effect=[1,2,122,123]*2):
            for _ in range(2):
                self.assertFalse(vision('secret')['ok'])
        self.assertNotIn('secret', logs.getvalue())
        events = [json.loads(line) for line in logs.getvalue().splitlines()]
        self.assertEqual(len(events), 2)
        for row in events:
            self.assertEqual(row['event'], 'vision_probe')
            self.assertEqual(row['reason'], 'process_timeout')
            self.assertEqual(row['timeout_ms'], 120000)
            self.assertEqual(row['process_ms'], 120000)
            self.assertEqual(row['elapsed_ms'], 122000)
            self.assertEqual(row['last_event'], 'turn.started')
            self.assertEqual(row['error_events'], 1)
            self.assertIn('utc', row)

    def test_real_timeout_retains_only_safe_cli_progress(self):
        def runner(args, **kwargs):
            child = ('import time; print(\'{"type":"turn.started","id":"secret"}\', flush=True); '
                     'print(\'{"type":"error","message":"Reconnecting... 1/5 secret"}\', flush=True); '
                     'time.sleep(10)')
            return subprocess.run([sys.executable, '-c', child], **kwargs)
        events = []
        self.assertFalse(probe_multimodal('/tmp', PROXY, timeout=1, runner=runner, diagnostic=events.append))
        self.assertEqual(events[0]['reason'], 'process_timeout')
        self.assertEqual(events[0]['last_event'], 'turn.started')
        self.assertEqual(events[0]['reconnect_events'], 1)
        self.assertNotIn('secret', str(events))

    def test_process_and_answer_failures_are_distinct_and_redacted(self):
        for code, body, reason in [(9, None, 'process_exit'), (0, None, 'answer_missing'),
                                   (0, b'', 'answer_empty'), (0, b'secret', 'answer_mismatch'),
                                   (0, b'x'*201, 'answer_oversize'), (0, b'\xff', 'answer_encoding')]:
            def runner(args, **kwargs):
                if body is not None:
                    Path(args[args.index('--output-last-message')+1]).write_bytes(body)
                return subprocess.CompletedProcess(args, code, 'secret', 'secret')
            with self.subTest(reason=reason):
                logs = []
                self.assertFalse(probe_multimodal('/tmp', PROXY, runner=runner, diagnostic=logs.append))
                self.assertEqual(logs[0]['reason'], reason)
                self.assertEqual(logs[0]['exit_code'], code)
                self.assertNotIn('secret', str(logs))

    def test_diagnostic_sink_failure_cannot_reject_a_good_answer(self):
        def runner(args, **kwargs):
            Path(args[args.index('--output-last-message')+1]).write_text('RED RED RED RED RED RED')
            return subprocess.CompletedProcess(args, 0, '{"type":"turn.completed"}')
        def broken(row):
            raise OSError('log full')
        with patch('optimization_worker.multimodal_probe.secrets.choice', return_value='RED'):
            events = []
            self.assertTrue(probe_multimodal('/tmp', PROXY, runner=runner, diagnostic=events.append))
            self.assertEqual(events[0]['reason'], 'ok')
            self.assertTrue(probe_multimodal('/tmp', PROXY, runner=runner, diagnostic=broken))

    def test_gate_reports_proof_expiry_and_serial_refresh_separately(self):
        clock = [0]
        def fast(nonce):
            return dict(nonce=nonce, observed_at=clock[0], ok=True)
        def callback(nonce):
            clock[0] += 31
            return fast(nonce)
        events = []
        result = check_research_capabilities(dict(chrome=fast, vision=fast, callback=callback),
                                             now=lambda:clock[0], diagnostic=events.append)
        self.assertTrue(result.ready)
        self.assertEqual(events[0]['expired'], ['chrome','vision'])
        self.assertEqual(events[0]['duration_ms']['callback'], 31000)
        self.assertEqual(events[0]['age_ms']['vision'], 31000)
        self.assertEqual(events[1]['round'], 2)
        self.assertEqual(events[1]['expired'], [])

    def test_gate_reports_adapter_overrun_even_if_answer_passed(self):
        clock = [0]
        def fast(nonce):
            return dict(nonce=nonce, observed_at=clock[0], ok=True)
        def slow(nonce):
            clock[0] += 121
            return fast(nonce)
        events = []
        result = check_research_capabilities(dict(chrome=fast, vision=slow, callback=fast),
                                             now=lambda:clock[0], diagnostic=events.append)
        self.assertEqual(result.failed, ('vision',))
        self.assertEqual(events[0]['overrun'], ['vision'])
        self.assertEqual(events[0]['duration_ms']['vision'], 121000)
