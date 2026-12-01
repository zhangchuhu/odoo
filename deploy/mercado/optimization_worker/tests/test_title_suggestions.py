import json
import subprocess
import unittest
from unittest.mock import patch

from optimization_worker.title_suggestions import read_suggestions


class BrowserSuggestionsTests(unittest.TestCase):
    def setUp(self):
        self.action = {'task_type': 'research.keywords', 'request_id': 'request',
                       'context': {'title_claim': {'id': 11, 'company_id': 1, 'snapshot_id': 293,
                                   'lease_epoch': 1, 'input_hash': 'digest', 'task_type': 'research.keywords'}}}

    @patch('optimization_worker.title_suggestions.subprocess.run')
    def test_reads_only_matching_terms(self, run):
        run.return_value.stdout = json.dumps({'state': 'observed', 'suggestions': [
            {'text': 'conjunto mujer falda', 'position': 2}, {'text': 'zapatos mujer', 'position': 3}]})
        result = read_suggestions(self.action, ['conjunto mujer'], fence=lambda: True)
        self.assertEqual([r['position'] for r in result['observations']], [2])
        self.assertEqual(result['fallback_reason'], '')

    @patch('optimization_worker.title_suggestions.subprocess.run')
    def test_stale_response_discarded(self, run):
        run.return_value.stdout = '{"state":"unavailable","suggestions":[]}'
        checks = iter([True, True])
        with self.assertRaises(StopIteration):
            read_suggestions(self.action, ['conjunto mujer'], fence=lambda: next(checks))

    @patch('optimization_worker.title_suggestions.subprocess.run')
    def test_timeout_offline_and_unavailable(self, run):
        for error, reason in [(subprocess.TimeoutExpired('chrome', 1), 'browser_timeout'),
                              (FileNotFoundError(), 'browser_unavailable')]:
            run.side_effect = error
            result = read_suggestions(self.action, ['vestido'], fence=lambda: True)
            self.assertEqual(result['observations'], [])
            self.assertEqual(result['fallback_reason'], reason)
            self.assertEqual(result['reads'][0]['state'], reason)

    @patch('optimization_worker.title_suggestions.subprocess.run')
    def test_rendered_empty_and_inner_playwright_timeout_remain_distinct(self, run):
        for state in ('no_suggestions', 'browser_timeout', 'page_unavailable'):
            run.return_value.stdout = json.dumps({'state': state, 'suggestions': []})
            result = read_suggestions(self.action, ['vestido'], fence=lambda: True)
            self.assertEqual(result['reads'][0]['state'], state)
            self.assertEqual(result['fallback_reason'], state)
