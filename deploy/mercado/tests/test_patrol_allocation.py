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

    def test_legacy_visual_category_normalization(self):
        for code, labels in {
            'womens_pants_set': ['无袖马甲式上衣与阔腿裤两件套', '女式西装马甲搭配长裤的两件套',
                                  '女士两件套，短款衬衫式上衣搭配高腰长裤', '女士西装马甲与长裤两件套'],
            'womens_shorts_set': ['上衣和短裤两件套'],
            'womens_skirt_set': ['短款上衣与半身裙两件套', '女式套装，包括长袖上衣、吊带内搭和半身裙'],
            'dress': ['衬衫式连衣裙'], 'skirt': ['半身长裙'],
            None: ['不确定是否为连衣裙', '短裤或长裤套装', '上衣搭配长裤', '半身裙搭配衬衫',
                   '套装', '连衣裙和外套', '上衣与长裤套装，短裙可选', '上衣与长裤套装（疑似）', '女式上衣（Blusa）、裤子（Pantalón）'],
        }.items():
            for label in labels:
                with self.subTest(label=label):
                    actual = allocation.category_code(label)
                    self.assertEqual(actual, code)

    def test_size_chart_does_not_guess_set_from_one_measurement(self):
        fields = [('服装类别', '女式上衣（Blusa）、裤子（Pantalón）'), ('长度', '裤长：CH 102厘米、M 103厘米')]
        self.assertEqual(allocation.category_evidence(fields), ([], [None]))
        self.assertEqual(allocation.category_evidence(fields + [('title', 'Conjunto de pantalones cortos')]), ([], [None]))
        for length in ['裤长：CH 46厘米', '上衣衣长：CH 102厘米', '裤长无法确认，腰围 100厘米']:
            self.assertEqual(allocation.category_evidence([
                fields[0], ('title', 'Conjunto de chaleco y pantalones'), ('长度', length)]), ([], [None]))

    def test_explicit_bindings_win_before_category_but_never_before_history(self):
        auto = group(1, sold=99999)
        cross = group(2, 'skirt')
        unknown = group(3, None)
        groups = [auto, cross, unknown]
        h = dict(category='dress', preferred=['group2', 'group3'], current={'group2': 1, 'group3': 3})
        self.assertEqual(allocation.rank_groups(groups, h), [cross, unknown])
        self.assertEqual(allocation.rank_groups(groups, dict(h, category=None)), [cross, unknown])
        self.assertEqual(allocation.rank_groups(groups, dict(h, unresolved=True)), [])
        exhausted = dict(h, groups=['group2'], digests=unknown['digests'][:1])
        self.assertEqual(allocation.rank_groups(groups, exhausted), [auto])
        self.assertEqual(allocation.rank_groups(groups, dict(exhausted, category=None)), [])
        self.assertEqual(allocation.rank_groups(groups, dict(category='skirt')), [cross])
        self.assertEqual(allocation.rank_groups([auto, dict(cross, digests=[])], h), [auto])
