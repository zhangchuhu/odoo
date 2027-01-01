import unittest

from optimization_worker.library_vision import observe, reconcile


class TestLibraryVision(unittest.TestCase):
    def test_rejects_invalid_observations_and_maps_original_indices(self):
        refs = [dict(index=0), dict(index=7)]
        result = dict(category='dress', certainty='clear', evidence=[2])
        self.assertEqual(observe([], refs, lambda *a, **kw: result)['evidence'], [7])
        for update in (dict(category='unknown_class'), dict(certainty='yes'), dict(evidence=[]),
                       dict(evidence=[3]), dict(evidence=[True]), dict(evidence=[1, 1])):
            with self.assertRaises(ValueError):
                observe([], refs, lambda *a, **kw: dict(result, **update))

    def test_retry_needs_fresh_evidence_and_no_conflict(self):
        first = dict(category='dress', certainty='uncertain', evidence=[0])
        second = dict(first, certainty='clear', evidence=[0, 4])
        self.assertEqual(reconcile(first, second), second)
        self.assertEqual(reconcile(first, dict(second, evidence=[0])), first)
        self.assertEqual(reconcile(first, dict(second, category='pants'))['certainty'], 'conflicting')
