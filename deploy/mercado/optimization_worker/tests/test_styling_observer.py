import unittest

from optimization_worker.domain import replica_styling as rules
from optimization_worker import styling_observer as vision
from test_replica_styling import PRODUCT, scene, slot, observation


def example(i, shoes='ivory_pointed', **kw):
    return dict(dict(id=i, source=str(i), digests=[str(i)], observations=observation(
        scene(slots={'shoes': slot(shoes)}))), **kw)


class GalleryRules(unittest.TestCase):
    def test_score_and_missing_data(self):
        self.assertEqual(rules.similarity(PRODUCT, dict(PRODUCT, temperature='cool', market=.5)), 87.5)
        self.assertEqual(rules.similarity(PRODUCT, {}), 0)

    def test_dedupe_before_limit(self):
        rows = [example(i) for i in range(1, 31)]
        rows[1]['source'] = '1'
        rows[2]['digests'] = ['2']
        rows[3]['observations'] = dict(product=dict(category='dress'), scenes=[])
        chosen = rules.top_groups(dict(PRODUCT, digests=['5'], source='6'), rows[::-1])
        self.assertEqual([r['id'] for r in chosen], [2, *range(7, 26)])

    def test_market_ties_and_age_bucket(self):
        rows = [example(i, platform='p', age_days=31, sales=1, rating=5, reviews=10) for i in range(10)]
        self.assertEqual(rules.top_groups(PRODUCT, rows)[0]['score'], 95)
        rows[0]['age_days'] = 30
        self.assertEqual(rules.top_groups(PRODUCT, rows)[0]['score'], 90)

    def test_consensus_visibility_and_split(self):
        rows = [{'shoe': v} for v in ['ivory'] * 6 + ['black'] * 4 + ['off_frame'] * 10]
        for start, expected in [(0, ('ivory', 10, 'normal')), (5, ('black', 5, 'weak')),
                                (8, (None, 2, 'insufficient')), (2, (None, 8, 'split'))]:
            vote = rules.attribute_consensus(rows[start:], 'shoe')
            self.assertEqual((vote['value'], vote['total'], vote['strength']), expected)

    def test_batches_anchor_and_order(self):
        calls = []
        def reader(batch, prompt):
            ids = [item['id'] for item in batch]
            calls.append(ids)
            return observation(*(scene(i) for i in ids))
        rows = [{'id': str(i)} for i in range(1, 11)]
        result = vision.observe_gallery(rows, reader=reader)
        self.assertEqual([s['target_id'] for s in result['scenes']], [r['id'] for r in rows])
        self.assertEqual(calls, [['1','2','3','4','5'], ['1','6','7','8','9'], ['1','10']])

    def test_anchor_review_unknown_is_not_pass(self):
        def reader(batch, prompt):
            return {'items': {r['id']: 'unknown' if r['id'] == '3' else 'pass' for r in batch}}
        result = vision.check_gallery([{'id': str(i)} for i in range(1, 8)], {}, reader=reader)
        self.assertEqual(result['items']['3'], 'unknown')
        self.assertEqual(len(result['items']), 7)
        with self.assertRaises(ValueError):
            rules.validate_review({'items': {'1': 'pass'}}, ['1', '2'])

    def test_current_alias_cannot_resurrect_obsolete_source(self):
        rows = [example(1), example(2, source='1', digests=['current'])]
        self.assertEqual(rules.top_groups(dict(PRODUCT, digests=['current']), rows), [])

    def test_each_group_votes_once_and_attribute_denominators(self):
        rows = [example(i, 'ivory_pointed' if i < 7 else 'black_heel') for i in range(1, 11)]
        rows[0]['observations']['scenes'].append(scene('2', slots={'shoes':slot('ivory_pointed', evidence='2')}))
        current = observation(scene(slots={'shoes':slot('black_heel')}))
        choice = rules.make_look('coordinate', False, current, rows)
        vote = choice['votes']['shoes']
        self.assertEqual((vote['total'], vote['votes'], vote['strength']), (10, 6, 'normal'))
        self.assertEqual(choice['votes']['shoes.color']['value'], 'ivory')
        self.assertEqual(choice['votes']['shoes.heel']['total'], 0)
        self.assertEqual(choice['look']['shoes'], 'ivory_pointed')
