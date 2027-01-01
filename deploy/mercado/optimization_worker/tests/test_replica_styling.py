import unittest

from optimization_worker.domain import replica_styling as rules


def slot(value='unknown', owner='prop', evidence='1', **overrides):
    return dict(dict(value=value, owner=owner, visibility='visible', evidence=evidence,
                     attributes=['color']), **overrides)


def scene(target='1', display='person', **overrides):
    person = display == 'person'
    return dict(dict(target_id=target, panel=0, display=display, framing='full', focus='outfit',
                     role=int(person), matched=person, adult=person, clear_front=person,
                     slots={'model': slot(owner='person', evidence=target, attributes=['identity'])}
                     if person else {}), **overrides)


PRODUCT = dict(category='dress', material=['lace'], style=['romantic'], scene=['date'],
               length=['midi'], temperature='warm', brightness='light')


def observation(*scenes, **kw):
    return dict(product=PRODUCT, scenes=list(scenes), **kw)


class StylingRules(unittest.TestCase):
    def test_strict_has_no_edit_slots(self):
        self.assertEqual(rules.allowed_slots('strict', scene()), ())
        with self.assertRaises(ValueError):
            rules.parse_mode('Strict')

    def test_406_hanger_props_only(self):
        hanger = scene(display='hanger', slots={
            'shoes': slot('ivory_pointed'), 'bag': slot('black_clutch'),
            'hair': slot(owner='person', attributes=['style'])})
        choice = rules.make_look('coordinate', False, observation(hanger), [])
        self.assertEqual(choice['by_target']['1'][0]['allowed'], ['shoes', 'bag'])
        self.assertEqual(choice['look'], {'shoes': 'ivory_pointed', 'bag': 'light_beige_small'})
        self.assertIsNone(choice['anchor_target_id'])

    def test_279_chart_and_collage(self):
        for display in ('chart', 'detail', 'macro', 'mannequin', 'product'):
            self.assertFalse(rules.allowed_slots('restyle', scene(display=display, slots={'bag': slot()})))
        choice = rules.make_look('coordinate', False, observation(
            scene(slots={'bag': slot()}), scene(panel=1, display='chart')), [])
        self.assertEqual([p['allowed'] for p in choice['by_target']['1']], [['bag'], []])

    def test_603_set_hems(self):
        target = scene(slots={'shoes': slot(visibility='partial', attributes=['toe']),
                              'bag': slot(visibility='off_frame', attributes=[])})
        choice = rules.make_look('coordinate', False, observation(target), [])
        panel = choice['by_target']['1'][0]
        self.assertEqual(panel['allowed'], ['shoes'])
        self.assertEqual(panel['attributes']['shoes'], ['toe'])
        self.assertEqual(rules.similarity(dict(PRODUCT, length=['short', 'maxi']),
                                          dict(PRODUCT, length=['short', 'mini'])), 80)

    def test_merchandise_and_unknown_are_locked(self):
        for owner in ('unknown', 'product', 'person'):
            self.assertFalse(rules.allowed_slots('coordinate', scene(slots={'bag': slot(owner=owner)})))
        data = observation(scene(slots={'bag': slot()}))
        data['product'] = dict(PRODUCT, locked=['bag'])
        self.assertFalse(rules.make_look('coordinate', False, data, [])['look'])

    def test_multi_person_keeps_roles(self):
        data = observation(scene(), scene(role=2))
        choice = rules.make_look('restyle', False, data, [])
        self.assertEqual(choice['model_policy'], 'keep')
        self.assertEqual([p['role'] for p in choice['by_target']['1']], [1, 2])

    def test_auto_requires_full_evidence(self):
        data = observation(scene(framing='half'), scene('2', identity='different'),
                           conflict='series_identity_conflict', requires_uniformity=True, compatible_look=False)
        choice = rules.make_look('coordinate', True, data, [])
        self.assertEqual((choice['effective_mode'], choice['anchor_target_id']), ('restyle', '2'))
        self.assertEqual(rules.resolve_mode('coordinate', False, data)[0], 'coordinate')
        for changes in [dict(adult=False), dict(matched=False), dict(framing='partial'), dict(identity='unknown')]:
            other = dict(data, scenes=[data['scenes'][0], dict(data['scenes'][1], **changes)])
            self.assertEqual(rules.resolve_mode('coordinate', True, other)[0], 'coordinate')
        for changes in [dict(requires_uniformity=False), dict(compatible_look=True)]:
            self.assertEqual(rules.resolve_mode('coordinate', True, dict(data, **changes))[0], 'coordinate')
        self.assertEqual(rules.resolve_mode('strict', True, data)[0], 'strict')

    def test_reject_arbitrary_or_misdirected_observations(self):
        for invalid in [scene(display='arbitrary'), scene(role=True), scene(note='prompt'),
                        scene(slots={'bag': slot('text')}), scene(slots={'shoes': slot(evidence='2')})]:
            with self.assertRaises(ValueError):
                rules.validate_observations(observation(invalid), ['1'])
        with self.assertRaises(ValueError):
            rules.validate_observations(observation(scene(), scene()), ['1'])

    def test_group_merchandise_evidence_overrides_prop_label(self):
        data = observation(scene(slots={'bag': slot(owner='product')}),
                           scene('2', display='hanger', slots={'bag': slot(evidence='2')}))
        look = rules.make_look('coordinate', False, data, [])
        self.assertEqual(look['by_target']['2'][0]['allowed'], [])
        self.assertIn('bag_product', look['reasons'])

    def test_unknown_nonperson_does_not_unlock_automatic_replacement(self):
        data = observation(scene(thematic_face=True), scene('2', display='unknown'),
                           conflict='styling_role_conflict', requires_uniformity=True, compatible_look=False)
        self.assertEqual(rules.resolve_mode('coordinate', True, data)[0], 'coordinate')

    def test_thematic_conflict_requires_specific_evidence(self):
        data = observation(scene(thematic_face=True), conflict='styling_role_conflict',
                           requires_uniformity=True, compatible_look=False)
        self.assertEqual(rules.resolve_mode('coordinate', True, data), ('restyle', 'styling_role_conflict'))
        data['scenes'][0]['thematic_face'] = False
        self.assertEqual(rules.resolve_mode('coordinate', True, data)[0], 'coordinate')

    def test_six_occasions_and_original_priority(self):
        for occasion, expected in [('date', 'ivory_pointed'), ('evening', 'black_heel'),
                                   ('work', 'neutral_loafer'), ('daily', 'light_flat'),
                                   ('holiday', 'tan_sandal'), ('sport', 'muted_sneaker')]:
            data = observation(scene(slots={'shoes': slot()}))
            data['product'] = dict(PRODUCT, scene=[occasion])
            self.assertEqual(rules.make_look('coordinate', False, data, [])['look']['shoes'], expected)
        first = scene(slots={'shoes': slot('beige_strappy')})
        second = scene('2', slots={'shoes': slot('ivory_pointed', evidence='2')})
        choice = rules.make_look('coordinate', False, observation(first, second), [])
        self.assertEqual(choice['look']['shoes'], 'beige_strappy')

    def test_synthetic_six_occasions_four_targets_three_modes(self):
        for occasion in ('date', 'evening', 'work', 'daily', 'holiday', 'sport'):
            for mode in ('strict', 'coordinate', 'restyle'):
                with self.subTest(occasion=occasion, mode=mode):
                    full = scene()
                    full['slots']['shoes'] = slot()
                    half = scene('2', framing='half')
                    half['slots']['shoes'] = slot(evidence='2')
                    hanger = scene('3', display='hanger', slots={'shoes': slot(evidence='3')})
                    detail = scene('4', display='detail', focus='detail')
                    data = observation(full, half, hanger, detail)
                    data['product'] = dict(PRODUCT, scene=[occasion])
                    look = rules.make_look(mode, False, data, [])
                    self.assertEqual(look['effective_mode'], mode)
                    self.assertEqual(look['anchor_target_id'], '1' if mode == 'restyle' else None)
                    shoes = [] if mode == 'strict' else ['shoes']
                    model = ['model'] if mode == 'restyle' else []
                    self.assertEqual({key: panels[0]['allowed'] for key, panels in look['by_target'].items()},
                                     {'1': shoes + model, '2': model, '3': shoes, '4': []})
