from copy import deepcopy
import unittest

from scripts.replay_dress_components import replay


class DressReplayTests(unittest.TestCase):
    def setUp(self):
        self.primary = dict(category='dress', components=None, length='maxi', shoulders=None,
                            structure='shirt collar', silhouette='aline', fit='fitted', sleeve_length='short sleeve')
        self.source = dict(source=self.primary, secondary=[], style=[], homepage_rounds=True)
        self.result = dict(level='review', matches=['category', 'length', 'structure', 'silhouette',
                           'fit', 'sleeve_length'], differences=[], unknown=['components', 'shoulders'],
                           primary_matches=5, secondary_matches=0, style_matches=0, conflicts=0)
        self.entry = dict(candidate=self.primary.copy(), secondary=[], style=[], result=self.result)

    def test_dress_is_simulated_in_memory_only(self):
        original = deepcopy((self.source, self.entry))
        result = replay(self.source, [self.entry])
        self.assertEqual(result, dict(baseline={'review': 1}, changed={'competitor': 1},
                                      mismatches=0, structure_exact=1))
        self.assertEqual((self.source, self.entry), original)

    def test_length_conflict_and_unknown_sleeve_remain_blocked(self):
        other = deepcopy(self.entry)
        other['candidate']['length'] = 'mini'
        other['result']['matches'].remove('length')
        other['result'].update(level='reject', differences=['length'], primary_matches=4, conflicts=1)
        self.entry['candidate']['sleeve_length'] = None
        self.result['matches'].remove('sleeve_length')
        self.result['unknown'].append('sleeve_length')
        self.result['primary_matches'] = 4
        result = replay(self.source, [self.entry, other])
        self.assertEqual(result['changed'], {'reject': 1, 'review': 1})

    def test_mismatched_history_has_no_conclusion(self):
        self.result['level'] = 'competitor'
        out = replay(self.source, [self.entry])
        self.assertEqual(out['mismatches'], 1)
        self.assertIsNone(out['changed'])
        self.assertIsNone(out['structure_exact'])
        with self.assertRaises(ValueError):
            replay(self.source, [])

    def test_non_dress_and_already_marked_do_not_simulate(self):
        self.primary.update(category='womens_skirt_set')
        self.entry['candidate'].update(category='womens_skirt_set')
        self.assertIsNone(replay(self.source, [self.entry])['changed'])
        self.primary.update(category='dress', components={'status': 'not_applicable', 'value': None})
        self.entry['candidate']['category'] = 'dress'
        self.result.update(level='competitor', unknown=['shoulders'])
        result = replay(self.source, [self.entry])
        self.assertEqual(result['mismatches'], 0)
        self.assertIsNone(result['changed'])
