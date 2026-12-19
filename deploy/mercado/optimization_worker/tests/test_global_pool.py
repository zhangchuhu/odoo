import unittest
from test_homepage_shortlist import cards
from test_visual_ranking import DRESS
from optimization_worker.domain import global_pool as gp, homepage_selection as hp


def policy(mx=False):
    cfg = hp.settings('mercado-libre-mx' if mx else 'shein-us',
                      dict(mx='dress.v1', shein='dress', shortlist=gp.VERSION).get)
    return dict(cfg, k=3, profile='dress.v1', source=dict(DRESS, length='long'))


class Pool(unittest.TestCase):
    def test_balanced_overlap(self):
        rows = cards('popular', range(50)) + cards('rated', range(25))
        result = gp.select_term(policy(), rows, [])
        self.assertEqual(result['counts']['by_sort'], dict.fromkeys(('popular','rated'),dict(text=20,page=5)))
        self.assertEqual(result, gp.select_term(policy(), rows[::-1], []))
        self.assertEqual(result['picks'][0][0], '25')

    def test_fill_from_other_sort(self):
        result = gp.select_term(policy(), cards('popular',range(18))+cards('rated',range(62)), [])
        self.assertEqual(sum(row[1]=='rated' for row in result['picks']),32)

    def test_prior_and_odd_gap(self):
        for n in (36,49):
            prior = gp.select_term(policy(),cards('popular',range(n)),[])['picks']
            result = gp.select_term(policy(),cards('rated',range(100)),prior)
            self.assertEqual(len(set(r[0] for r in prior+result['picks'])),50)
            self.assertEqual(sum(r[4]=='page' for r in prior+result['picks']),10)
            self.assertEqual(result['remaining'],0)

    def test_mx_unique(self):
        rows = cards('default',[0, *range(80)])
        rows[0].update(usable=False,excluded='unknown_sales')
        picks = gp.select_term(policy(True),rows,[])['picks']
        self.assertEqual([p[0] for p in picks],list(map(str,range(50))))
        self.assertEqual(sum(p[4]=='text' for p in picks),40)

    def test_all_sort_overlaps(self):
        import random
        rng=random.Random(865)
        for p in (0,1,18,25,32,50,80):
            for t in (0,1,18,25,32,50,80):
                for offset in {0,p//2,p}:
                    rows=cards('popular',range(p))+cards('rated',range(offset,offset+t))
                    result=gp.select_term(policy(),rows,[])
                    picks=result['picks']
                    self.assertEqual(len(picks),min(50,max(p,offset+t)))
                    self.assertEqual(len(set(x[0] for x in picks)),len(picks))
                    self.assertEqual(sum(x[4]=='page' for x in picks),len(picks)//5)
                    rng.shuffle(rows)
                    self.assertEqual(result,gp.select_term(policy(),rows,[]))

    def test_reconcile_before_replace(self):
        from optimization_worker.ranked_gallery import route
        ids = list('abcde')
        receipts = dict(a='confirmed',b='unknown')
        self.assertEqual(route(ids,3,receipts),dict(stage='reconcile',identity='b'))
        receipts.update(b='failed',c='confirmed')
        self.assertEqual(route(ids,3,receipts),dict(stage='next',identity='d'))
        receipts.update(d='confirmed')
        self.assertEqual(route(ids,3,receipts)['success_ids'],list('acd'))

    def test_structure_weights_sum_100(self):
        for weights in gp.STRUCTURE.values():
            self.assertEqual(sum(weights.values()),100)
        def grade(**changes):
            return hp.score('dress.v1',DRESS,dict(DRESS,**changes),'competitor',weights_version=gp.WEIGHTS)
        self.assertEqual(grade(silhouette='straight')['matched_weight'],84)
        self.assertEqual(grade(length='mini')['eligibility'],'reject')
        self.assertEqual(grade(silhouette=None,fit=None)['eligibility'],'review')
        self.assertEqual(hp.score('dress.v1',DRESS,dict(DRESS,silhouette='straight'),'competitor')['matched_weight'],88)
