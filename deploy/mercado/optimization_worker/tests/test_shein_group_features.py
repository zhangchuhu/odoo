import unittest
from optimization_worker.shein_group_features import normalize_group_features


def features(category='dress', audience='women', codes=(), facts=(), style='casual', garment=''):
    return normalize_group_features(
        snapshot={'search_audience': audience, 'garment': garment},
        profile={'category_code': category, 'style_codes': [style], 'selling_point_codes': codes},
        facts={'facts': [dict(name=k, value=v, category='visual', evidence_ids=['image:1']) for k, v in facts]},
        keywords={})


class Features(unittest.TestCase):
    def test_axes(self):
        result = features(codes=['shirt_collar','long_sleeve','mini_length','button_front'],
                          facts=[('服装类别','衬衫裙'), ('袖型','长袖'), ('长度','迷你裙')])
        self.assertEqual(result['core']['phrase'], 'shirt')
        self.assertEqual({r['code'] for r in result['features']}, {'long_sleeve','mini_length','button_front'})
        conflict = features(codes=['long_sleeve'], facts=[('袖型','短袖')])
        self.assertFalse(conflict['features'])
        self.assertFalse(features(facts=[('可见装饰','无腰带')])['features'])

    def test_audience(self):
        self.assertIsNone(features(audience=None)['audience'])
        pants = features('womens_pants_set', None)
        self.assertEqual((pants['category'], pants['audience']), ('pants set','women'))
        with self.assertRaises(ValueError):
            features('womens_pants_set','boys')

    def test_unknown_style(self):
        self.assertIsNone(features()['style'])
        self.assertIsNone(features(style='sexy', audience='girls', garment='sexy')['style'])
        self.assertEqual(features(garment='女士休闲衬衫裙')['style'], 'casual')

    def test_conflicting_category(self):
        with self.assertRaises(ValueError):
            features(facts=[('服装类别','裤套装')])
