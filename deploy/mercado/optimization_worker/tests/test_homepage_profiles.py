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

    def test_opt_in(self):
        cfg=hp.settings('shein-us',{'shein':'apparel','profiles':'pants_set.v1,top.v1,bogus'}.get)
        self.assertEqual(cfg['profiles'],['dress.v1','pants_set.v1','top.v1'])
        self.assertIsNone(hp.settings('shein-us',{'shein':'off'}.get))
