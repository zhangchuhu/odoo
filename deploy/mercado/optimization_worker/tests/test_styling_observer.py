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

    def test_nine_sources_eight_targets_repair_last_target_batch_only(self):
        sources = [{'id': str(i)} for i in range(11, 20)]
        targets = [{'id': str(i)} for i in range(1, 9)]
        calls = []

        def reader(batch, prompt):
            ids = [item['id'] for item in batch]
            calls.append(ids)
            if ids[0] == '11':
                self.assertTrue(all(name in prompt for name in rules.SLOTS))
                return dict(category='set', lengths=['short', 'maxi'],
                            locked=['top', 'trousers'] if len(calls) == 1 else ['handbag'])
            if len(calls) == 4:
                return {'scenes': [scene('1')]}
            if len(calls) == 5:
                self.assertIn('corrected JSON', prompt)
            return {'scenes': [scene(i) for i in ids]}

        result = vision.observe_gallery(targets, sources, reader=reader)
        self.assertEqual(calls, [['11', '12', '13', '14', '15'], ['11', '16', '17', '18', '19'],
                                 ['1', '2', '3', '4', '5'], ['1', '6', '7', '8'], ['1', '6', '7', '8']])
        self.assertEqual(result['product'], dict(category='set', length=['short', 'maxi'], locked=['bag']))
        self.assertEqual([s['target_id'] for s in result['scenes']], [r['id'] for r in targets])
        self.assertEqual(rules.make_look('restyle', False, result, [])['model_policy'], 'replace')

    def test_unrecognized_sale_risk_never_grants_permission(self):
        for token in ('unknown', 'set with accessories', 'unspecified accessory'):
            product = vision._product([{}], lambda *args: dict(PRODUCT, locked=[token]))
            self.assertEqual(set(product['locked']), set(rules.SLOTS))
        product = vision._product([{}], lambda *args: dict(PRODUCT, locked_slots=['footwear', 'jewellery', 'identity']))
        self.assertEqual(product['locked'], ['jewelry', 'model', 'shoes'])

    def test_source_identity_and_per_piece_lengths_are_required(self):
        for info in (dict(locked=[]), dict(PRODUCT, locked=[], category='unknown'),
                     dict(PRODUCT, locked=[], length=['unknown']), dict(PRODUCT, locked=[], category='set')):
            with self.assertRaisesRegex(vision.ObservationFailure, 'source_unverified'):
                vision._product([{}], lambda *args: info)
        answers = iter([dict(PRODUCT, locked=[])] + [dict(PRODUCT, length=['mini'], locked=[])] * 3)
        with self.assertRaisesRegex(vision.ObservationFailure, 'source_unverified'):
            vision._product([{}] * 6, lambda *args: next(answers))

    def test_null_slots_do_not_create_permissions_or_fake_details(self):
        target = scene(slots=dict(model=None, jewelry=None, shoes=slot(attributes=['toe'],
                       details=dict(toe='open', heel=None, color=None, shape=None, material=None))))
        result = vision.observe_gallery([{'id': '1'}], reader=lambda *args: observation(target))
        look = rules.make_look('restyle', False, result, [])
        self.assertEqual(look['by_target']['1'][0]['allowed'], ['shoes'])
        self.assertEqual(look['model_policy'], 'keep')
        self.assertEqual(result['scenes'][0]['slots']['shoes']['details'], {'toe': 'open'})

    def test_repeated_anchor_merchandise_warning_is_not_discarded(self):
        targets = [{'id': str(i)} for i in range(1, 7)]
        answers = iter([observation(*(scene(str(i)) for i in range(1, 6))),
                        observation(scene(slots={'bag': slot(owner='product')}), scene('6'))])
        result = vision.observe_gallery(targets, reader=lambda *args: next(answers))
        self.assertEqual(result['product']['locked'], ['bag'])

    def test_repairs_never_erase_sale_warnings(self):
        replies = iter([dict(PRODUCT, locked=['footwear'], length=['unknown']), dict(PRODUCT, locked=[]),
                        {'scenes': [scene('999', slots={'bag': slot(owner='product')})]},
                        {'scenes': [scene(slots={'jewelry': slot(owner='unknown', attributes=['density'])})]}])
        result = vision.observe_gallery([{'id': '1'}], [{'id': '2'}], reader=lambda *args: next(replies))
        self.assertEqual(result['product']['locked'], ['bag', 'jewelry', 'shoes'])
        self.assertEqual(rules.make_look('restyle', False, result, [])['by_target']['1'][0]['allowed'], [])

    def test_null_and_unseen_details_cannot_create_evidence(self):
        target = scene(slots=dict(shoes=slot(attributes=['toe'], details={'heel': 'high'})))
        with self.assertRaisesRegex(vision.ObservationFailure, 'scene_invalid'):
            vision.observe_gallery([{'id': '1'}], [{'id': '2'}],
                                   reader=lambda b, p: dict(PRODUCT, locked=[]) if b[0]['id'] == '2'
                                   else {'scenes': [target]})

    def test_duplicate_json_fields_are_rejected(self):
        with self.assertRaises(ValueError):
            vision._unique_object([('locked', ['shoes']), ('locked', [])])
