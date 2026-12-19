import unittest
from optimization_worker import homepage_pool as pages, ranked_pool as pool
from optimization_worker.domain import homepage_selection as hp
from test_ranked_pool import SCOPE, LIVE, setup, card, DRESS

class Complete(unittest.TestCase):
    def test_last_of_120_wins(self):
        db=setup(k=1,version=hp.VERSION,profile='dress.v1',soft=1500,budget=1800)
        self.addCleanup(db.close)
        for n in range(120):
            pool.record_exposure(db,SCOPE,card(str(n),position=n),fence=LIVE)
        state=pool.state(db,SCOPE)
        rows=pool.items(db,SCOPE)
        for row in rows[:-1]:
            row['score']=hp.score('dress.v1',DRESS,dict(DRESS,style='casual'),'competitor')
        state['expected']=[r['identity'] for r in rows]
        self.assertEqual(pages.decide(state,rows),'visual_batch')
        state['elapsed']=1500
        self.assertEqual(pages.decide(state,rows),'paused')
        rows[-1]['score']=hp.score('dress.v1',DRESS,DRESS,'competitor')
        self.assertEqual(pages.decide(state,rows),'round_end')
        self.assertEqual(hp.ordered_ids(rows)[0],'119')
        with self.assertRaises(ValueError):
            pages.decide(state,rows[:-1])
