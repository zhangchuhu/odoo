import unittest
from optimization_worker import frozen_gallery as fg


class SealTest(unittest.TestCase):
    def test_first_final_ranking_wins(self):
        self.assertEqual(fg.history_source('first',['first'], 'second'),'first')
        self.assertEqual(fg.history_source(None,['first','first'], 'second'),'first')

    def test_conflicting_history_fails_closed(self):
        with self.assertRaises(ValueError):
            fg.history_source('first',['other'],'first')

    def test_same_ids_different_scores_blocked(self):
        a = dict(order=[1,2],decisions=[80,70])
        b = dict(a,decisions=[81,70])
        self.assertNotEqual(fg.fingerprint(a,{}),fg.fingerprint(b,{}))
        self.assertNotEqual(fg.fingerprint(a,{'design':1}),fg.fingerprint(a,{'design':2}))

    def test_unfinished_pool_not_frozen(self):
        self.assertFalse(fg.ready(dict(collector_pending=dict(homepage_round={'final':False}))))

    def test_completed_prefix_and_skip_survive(self):
        for platform in ('shein-us','mercado-libre-mx'):
            ids = [platform+':'+i for i in 'abcd']
            manifest = dict(k=3,platform=platform,order=[[0]*5+[i] for i in 'abcd'])
            history = [('candidate_import',dict(identity=i)) for i in ids[:2]]
            history.extend(('homepage_failure',dict(identity=ids[2],attempt_id=i)) for i in ('x','y'))
            self.assertEqual(fg.replay(manifest,history)['next'],ids[3])
            with self.assertRaises(ValueError):
                fg.replay(manifest,history+[history[-1]])
            manifest['order'][1],manifest['order'][3]=manifest['order'][3],manifest['order'][1]
            with self.assertRaises(ValueError):
                fg.replay(manifest,history)
