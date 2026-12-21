import unittest
from optimization_worker import ranked_pool as p
from test_ranked_pool import setup,SCOPE,LIVE

def row(i,score):
    return dict(identity=str(i),first_seen=i,metrics={},score=dict(eligibility='qualified',
                visual=score*10000,total=score*8000,comparable_weight=100))

class Rounds(unittest.TestCase):
    def test_late_winner_and_stop(self):
        rows=[row(i,95) for i in range(9)]+[row(9,76)]
        data=dict(policy=dict(k=10),rows=rows,elapsed=12)
        self.assertEqual(p.decide_next(data,None)['stage'],'search')
        self.assertEqual(p.decide_next(dict(data,stale=2),None)['reason'],'ranked_stable')
        self.assertEqual(p.decide_next(dict(data,rows=rows[:9],stale=2),None)['stage'],'search')
        rows.append(row(10,96))
        win,reserve=p.rank_pool(rows,10)
        self.assertEqual(reserve[0]['identity'],'9')
        self.assertEqual(win[0]['identity'],'10')
        self.assertEqual(p.decide_next(data,None)['reason'],'ranked_high')
        self.assertEqual(p.decide_next(dict(data,rows=[row(i,76) for i in range(100)]),None)['reason'],'visual_limit_reached')

    def test_active_budget(self):
        db=setup()
        self.addCleanup(db.close)
        for tick in [100,110,120]:
            p.tick(db,SCOPE,tick,fence=LIVE)
        self.assertEqual(p.state(db,SCOPE)['elapsed'],20)
        p.tick(db,SCOPE,130,fence=LIVE,waiting=True)
        p.tick(db,SCOPE,5100,fence=LIVE)
        self.assertEqual(p.state(db,SCOPE)['elapsed'],30)
        data=dict(policy={'k':10},rows=[],elapsed=1500)
        self.assertEqual(p.decide_next(data,None)['stage'],'freeze')
        self.assertEqual(p.decide_next(dict(data,frozen=True,elapsed=1800),None)['stage'],'paused')
