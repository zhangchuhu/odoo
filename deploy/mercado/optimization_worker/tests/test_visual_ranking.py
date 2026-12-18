import unittest
from optimization_worker.domain import visual_ranking as vr

DRESS = dict(category='dress', garment_kind='single_dress', silhouette='a-line', fit='regular',
             collar='shirt collar', length='midi', sleeve_length='short', sleeve_shape='puff',
             closure='button_front', texture='lace', cutout='yes', belt='none', waist='high',
             pattern='solid', decoration='none', style='romantic')
METRICS = dict(sold_lower_bound=1250, review_lower_bound=250, rating=4.5)

class Scores(unittest.TestCase):
    def test_score_boundaries(self):
        score = vr.score_dress(DRESS, dict(DRESS, closure='zip'), METRICS, 'competitor')
        self.assertEqual((score['visual'],score['total']), (900000,840000))
        self.assertEqual(vr.grade(74999,100000),'record')
        self.assertEqual(vr.grade(75,100),'similar')
        self.assertEqual(vr.score_dress(DRESS,DRESS,{},'review')['eligibility'],'review')

    def test_missing_and_conflict(self):
        for patch in [dict(collar=None),dict(garment_kind=None),dict(closure=None,fit=None,pattern=None)]:
            self.assertEqual(vr.score_dress(DRESS,dict(DRESS,**patch),{},'competitor')['eligibility'],'review')
        for patch in [dict(length='mini'),dict(sleeve_length='long'),dict(category='top')]:
            self.assertEqual(vr.score_dress(DRESS,dict(DRESS,**patch),{},'competitor')['eligibility'],'reject')
        weak = dict(DRESS,silhouette=None,closure=None,belt=None,pattern=None)
        self.assertEqual(vr.score_dress(weak,DRESS,{},'competitor')['eligibility'],'review')

    def test_deterministic_ties(self):
        score = vr.score_dress(DRESS,DRESS,{},'highly_similar')
        self.assertEqual(score['market'],0)
        self.assertLess(vr.rank_key(dict(score,first_seen=1,identity='A')),vr.rank_key(dict(score,first_seen=2,identity='B')))

    def test_display_lower_bound(self):
        bounds = vr.metric_bounds(dict(sales_text='1.2k+ sold',card_metrics=dict(reviews_display='500+')))
        self.assertEqual((bounds['sold_lower_bound'], bounds['review_lower_bound'],bounds['review_count']),(1200,500,None))
        self.assertIsNone(vr.metric_bounds({'sales_text':'-1'})['sold_lower_bound'])
