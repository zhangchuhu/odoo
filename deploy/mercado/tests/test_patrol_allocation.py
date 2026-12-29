from collections import Counter
import importlib
from pathlib import Path
import sys
import unittest

import test_optimization_domain  # isolated addon namespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from optimization_worker.visual_profile import CATEGORY_CODES

allocation = importlib.import_module('optimization_unit.domain.patrol_allocation')


def group(index, category='dress', **kw):
    return dict(dict(group_key=f'group{index}', category=category, library_id=index,
                     digests=[f'{index:064x}', f'{1000 + index:064x}']), **kw)


class TestPatrolAllocation(unittest.TestCase):
    def test_balanced_reservation(self):
        groups = [group(i) for i in range(1, 31)]
        mixed = groups + [group(31, 'formal_gown', sold=1000000), group(32, 'set')]
        counts = Counter()
        for _ in range(100):
            ranked = allocation.rank_groups(mixed, dict(category='dress', current=counts))
            self.assertEqual({r['library_id'] for r in ranked}, set(range(1, 31)))
            counts[ranked[0]['group_key']] += 1
        self.assertEqual(sorted(counts.values()), [3] * 20 + [4] * 10)
        self.assertEqual(sum(counts.values()), 100)

    def test_history_and_reimports(self):
        rows = [group(1), group(2), group(3), group(4, digests=group(3)['digests'][::-1]),
                group(5, digests=[]), group(6, digests=['a' * 64] * 2),
                group(7, digests=[f'{i:064x}' for i in range(101)]), group(8, digests=['invalid'])]
        history = dict(category='dress', groups=['group1'], digests=group(2)['digests'][:1])
        self.assertEqual(allocation.rank_groups(rows, history), [group(3)])
        self.assertFalse(allocation.rank_groups(rows, dict(history, unresolved=True)))
        self.assertFalse(allocation.rank_groups(rows, dict(category='set')))

    def test_reimports_share_counts(self):
        rows = [group(1, sold=80), group(2, sold=90, digests=group(1)['digests'][::-1]), group(3, sold=5)]
        counts = Counter()
        for _ in range(20):
            choice = allocation.rank_groups(rows, dict(category='dress', current=counts))[0]
            counts[choice['group_key']] += 1
        self.assertEqual(counts['group3'], 10)

    def test_rank_keys(self):
        rows = [group(1, sold=5000), group(2, sold=600), group(3), group(4, sold=0),
                group(5, sold=50, rating=4), group(6, sold=50, rating=5), group(7, sold=50)]
        history = dict(category='dress', current=dict(group1=1), recent=dict(group2=1))
        self.assertEqual([r['library_id'] for r in allocation.rank_groups(rows, history)], [6, 5, 7, 4, 3, 2, 1])

    def test_concrete_categories(self):
        self.assertEqual(allocation.CATEGORY_CODES, CATEGORY_CODES)
        for label, code in [('连衣裙', 'dress'), ('裙装套装', 'womens_skirt_set'),
                            ('shorts set', 'womens_shorts_set'), ('PANTS_SET', 'womens_pants_set'),
                            ('set', None), ('dress with long sleeves', None)]:
            self.assertEqual(allocation.category_code(label), code)
