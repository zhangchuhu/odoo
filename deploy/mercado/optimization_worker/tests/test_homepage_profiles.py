import unittest
from optimization_worker.domain import homepage_selection as hp
from optimization_worker.visual_batch import observations
from optimization_worker.card_sales_v3 import assess_visual

COMMON = dict(texture='smooth', pattern='solid', style='casual')
SET = dict(COMMON, category='womens_pants_set', top_type='shirt', piece_count='two',
           bottom_type='pants', top_shape='straight', collar='shirt_collar', sleeve_length='short',
           pants_shape='wide_leg', pants_length='long', waist='high')
SKIRT = dict({k:v for k,v in SET.items() if not k.startswith('pants_')},
             category='womens_skirt_set', bottom_type='skirt', skirt_shape='a_line', skirt_length='midi')
TOP = dict(COMMON,category='shirt',silhouette='straight',collar='shirt_collar',sleeve_length='short',
           sleeve_shape='straight',top_length='regular',closure='button_front')
BOTTOM = dict(COMMON,category='pants',bottom_shape='wide_leg',bottom_length='long',waist='high',
              fit='loose',closure='zip')


class Profiles(unittest.TestCase):
    def test_category_matrix(self):
        for key, source in [('pants_set.v1',SET),('skirt_set.v1',SKIRT),('top.v1',TOP),('bottom.v1',BOTTOM)]:
            with self.subTest(profile=key):
                result=hp.score(key,source,source,'competitor')
                self.assertEqual((result['matched_weight'],result['eligibility']),(100,'qualified'))
                policy=dict(profile=key,source=source,version=hp.VERSION)
                data=observations(policy,source)
                self.assertNotIn(assess_visual(*data,homepage_rounds=True)['level'],('reject','review'))
        for profile,source,change,status in [
            ('pants_set.v1',SET,dict(bottom_type=None),'review'),
            ('pants_set.v1',SET,dict(bottom_type='shorts'),'reject'),
            ('pants_set.v1',SET,dict(piece_count='three'),'reject'),
            ('skirt_set.v1',SKIRT,dict(category='dress'),'reject'),
            ('skirt_set.v1',SKIRT,dict(skirt_length='mini'),'reject'),
            ('top.v1',TOP,dict(category='vest'),'reject'),
            ('bottom.v1',BOTTOM,dict(bottom_length='short'),'reject')]:
            self.assertEqual(hp.score(profile,source,dict(source,**change),'competitor')['eligibility'],status)
        self.assertEqual(hp.score('pants_set.v1',SET,dict(SET,pants_shape='straight'),'competitor')['matched_weight'],80)
        with self.assertRaises(ValueError):
            hp.score('bottom.v1',BOTTOM,dict(BOTTOM,collar='v_neck'),'competitor')

    def test_shein_set_count_in_visual_scoring_and_item_replay(self):
        for profile, sample in [('pants_set.v1', SET), ('skirt_set.v1', SKIRT),
                                ('pants_set.v1', dict(SET, category='womens_shorts_set',
                                                      bottom_type='shorts', pants_length='short'))]:
            policy = hp.settings('shein-us', dict(shein='apparel', profiles=profile, shortlist='global-pool-v2').get)
            policy.update(profile=profile, selection_mode='visual')
            for before, after in [(None, None), (None, 'two'), ('two', None),
                                  ('one', None), (None, 'three'), ('three', 'two'), ('two', 'one')]:
                with self.subTest(category=sample['category'], before=before, after=after):
                    source = hp.profiles.normalize_observation(profile, dict(sample, piece_count=before))
                    candidate = dict(sample, piece_count=after)
                    ranking = hp.score_for(policy, source, candidate, 'competitor')
                    if {before, after} & {'one', 'three'}:
                        self.assertEqual(ranking['eligibility'], 'reject')
                        self.assertIn('piece_count', ranking['reasons'])
                    else:
                        self.assertEqual(ranking['parts']['piece_count']['status'], 'unknown')
                        self.assertEqual(ranking['eligibility'], 'qualified')
                        self.assertTrue(hp.valid_ranked_item(dict(platform='shein-us', sort_code='popular',
                            ranking=ranking, selection_reason='competitor')))
            unknown = dict(sample, piece_count=None)
            for candidate, status in [(dict(unknown, top_type=None), 'review'),
                                      (dict(unknown, category='dress'), 'reject'),
                                      (dict(unknown, piece_count='four'), 'review')]:
                self.assertEqual(hp.score_for(policy, unknown, candidate, 'competitor')['eligibility'], status)
            mx = dict(policy, platform='mercado-libre-mx')
            self.assertEqual(hp.score_for(mx, unknown, unknown, 'competitor')['eligibility'], 'review')

    def test_shein_skirt_comparison_keeps_unknown_count_out_of_structure(self):
        from optimization_worker.skirt_set_visual import VERSION
        for count, other, components in [(None, 'two', None), (None, None, 'top and skirt'),
                                         ('two', None, ['top', 'skirt'])]:
            with self.subTest(source=count, candidate=other):
                source = dict(SKIRT, piece_count=count, top_type='top')
                profile = 'skirt_set.v1'
                primary = dict(category=SKIRT['category'], components=components, length='midi',
                               sleeve_length='short', shoulders=None, silhouette='a_line', fit=None,
                               structure='two_piece' if count else 'button front')
                policy = dict(platform='shein-us', profile=profile, version=hp.VERSION, rules_version=VERSION,
                              source=hp.profiles.normalize_observation(profile, source),
                              design=dict(primary=primary, secondary=[], styles=[], occasions=[]))
                candidate = dict(source, piece_count=other)
                def level(features):
                    return assess_visual(*observations(policy, features), homepage_rounds=True,
                                         rules_version=VERSION)['level']
                self.assertEqual(level(candidate), 'competitor')
                self.assertEqual(level(dict(candidate, skirt_length='mini')), 'reject')
                self.assertEqual(level(dict(candidate, bottom_type='pants')), 'reject')

    def test_opt_in(self):
        cfg=hp.settings('shein-us',{'shein':'apparel','profiles':'pants_set.v1,top.v1,bogus'}.get)
        self.assertEqual(cfg['profiles'],['dress.v1','pants_set.v1','top.v1'])
        self.assertIsNone(hp.settings('shein-us',{'shein':'off'}.get))


class SetCategory(unittest.TestCase):
    def test_set_composition(self):
        for top in hp.profiles.TOPS.split():
            for bottom in ('skirt','pants','shorts'):
                raw = dict(category='set', top_type=top, bottom_type=bottom, piece_count=None)
                canon = hp.profiles.canonical_set_features(raw)
                self.assertEqual(canon, dict(raw, category=f'womens_{bottom}_set'))
                self.assertEqual(raw['category'], 'set')
                self.assertEqual(hp.profiles.canonical_set_features(canon), canon)
                alias = dict(raw, category=f'{bottom}_set')
                self.assertEqual(hp.profiles.canonical_set_features(alias), canon)
        normalized = hp.profiles.normalize_observation('skirt_set.v1',dict(SKIRT,category='set'))
        self.assertEqual(hp.profiles.canonical_set_features(normalized)['category'],
                         dict(value='womens_skirt_set',status='known'))

    def test_set_missing_components(self):
        for change in (dict(top_type=None),dict(bottom_type=None),dict(top_type='invalid')):
            raw = dict(SKIRT, category='set', **change)
            self.assertIsNone(hp.profiles.canonical_set_features(raw)['category'])

    def test_explicit_conflict_wins(self):
        for category in ('dress', 'skirt', 'womens_pants_set', 'pants_set', 'invalid', None):
            raw = dict(SKIRT, category=category)
            self.assertEqual(hp.profiles.canonical_set_features(raw), raw)

    def test_piece_count_preserved(self):
        for count in ('one','two','three',None):
            raw = dict(SKIRT, category='set', piece_count=count)
            self.assertEqual(hp.profiles.canonical_set_features(raw)['piece_count'], count)
