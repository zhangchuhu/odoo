import unittest
from test_visual_ranking import DRESS
from optimization_worker.domain import homepage_selection as hp

class VisualFirst(unittest.TestCase):
    def row(self, pid, sold, **patch):
        return dict(identity=pid, first_seen=1, metrics={'sold_lower_bound':sold},
                    score=hp.score('dress.v1',DRESS,dict(DRESS,**patch),'competitor'))

    def test_visual_first(self):
        a,b=self.row('A',5000,closure='zip'),self.row('B',100)
        self.assertEqual(hp.ordered_ids([a,b]),['B','A'])
        self.assertEqual(hp.ordered_ids([b,self.row('C',500)]),['C','B'])
        self.assertEqual(hp.ordered_ids([self.row('Z',100),b]),['B','Z'])
        self.assertEqual(hp.ordered_ids([self.row('Z',100,collar=None),self.row('A',1,length='mini')]),[])
        self.assertEqual(hp.score('dress.v1',DRESS,DRESS,'reject')['eligibility'],'reject')
        self.assertEqual(hp.score('dress.v1',DRESS,dict(DRESS,closure='zip',collar='v_neck'),'competitor')['eligibility'],'qualified')
        self.assertNotEqual(hp.score('dress.v1',DRESS,dict(DRESS,closure='zip',collar='v_neck',belt='yes'),'competitor')['eligibility'],'qualified')
