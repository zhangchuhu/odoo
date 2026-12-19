import unittest
from test_visual_ranking import DRESS
from optimization_worker.domain import homepage_selection as hp


def policy(mx=False):
    platform = 'mercado-libre-mx' if mx else 'shein-us'
    cfg = hp.settings(platform, dict(mx='dress.v1', shein='dress', shortlist='title-rank-v1').get)
    return dict(cfg, profile='dress.v1', source=dict(DRESS, length='long'))


def cards(code, ids, high=()):
    return [dict(card=dict(product_id=str(n), title='Vestido largo' if n in high else 'Sale', is_ad=False),
                 sort_code=code, batch_index=i//6, position=i%6, usable=True)
            for i,n in enumerate(ids)]


class Shortlist(unittest.TestCase):
    def test_words(self):
        score = lambda title: hp.shortlist.text_score('dress.v1', policy()['source'], title)[0]
        for title, expected in [
            ('Vestido largo de encaje, manga corta, cuello camisero',75),
            ('DRESS',30),('Dresser',0),('',0),('sin encaje',0),('sin mangas',0),
            ('long sleeve mini dress',30),('skirt set',0),('A-line lace lace',30),
            ('Línea A vestido sin encaje',50),('Short sleeve sleeveless dress',30)]:
            self.assertEqual(score(title), expected, title)
        self.assertEqual(hp.shortlist.text_score('pants_set.v1',dict(category='womens_pants_set',
            top_type='blouse', bottom_type='pants'), 'Conjunto de blusa y pantalón')[0],50)

    def test_reserved(self):
        p=policy()
        self.assertEqual(p['admission'],'fill-to-k-v1')
        rows=cards('popular',range(1,13),range(5,13))+cards('rated',range(1,25),range(15,25))
        result=hp.shortlist.select(p,rows,set())
        self.assertEqual([int(r[0]) for r in result['picks'] if r[4]=='page'],[1,2,3,4])
        self.assertEqual(result['counts']['eligible'],24)
        self.assertEqual(len(result['selected']),20)
        self.assertEqual(len(set(r[0] for r in result['picks'])),20)
        p['shortlist']['by_sort']['rated']['page']=3
        with self.assertRaises(ValueError):
            hp.shortlist.select(p,rows,set())

    def test_mx(self):
        rows=cards('default',range(1,32),range(16,32))
        rows[1]['card']['is_ad']=True
        result=hp.shortlist.select(policy(True),rows,{'1'})
        self.assertEqual([int(r[0]) for r in result['picks']],[3,4,5,6,*range(16,32)])

    def test_quotas_one_to_four_terms(self):
        for mx in (False, True):
            p=policy(mx)
            for terms in range(1,5):
                ids=set()
                for i in range(terms):
                    exposures=[]
                    for code in p['sorts']:
                        exposures.extend(cards(code,range(100*i,100*i+60)))
                    picked=hp.shortlist.select(p,exposures,ids)['picks']
                    ids.update(row[0] for row in picked)
                self.assertEqual(len(ids),20*terms)

    def test_terminal_receipts(self):
        for n in range(1,5):
            m=dict(k=3,term_count=n,rounds=[{}])
            self.assertFalse(hp.can_finish(m,0))
            self.assertEqual(hp.can_finish(m,1),n==1)
            self.assertTrue(hp.can_finish(m,3))
            m['rounds']=[{}]*n
            self.assertTrue(hp.can_finish(m,2))

    def test_no_borrow(self):
        for n in range(11):
            rows=cards('popular',range(n))+cards('rated',range(40))
            out=hp.shortlist.select(policy(),rows,set())
            self.assertEqual([int(r[0]) for r in out['picks']],list(range(n+10)))
