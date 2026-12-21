import unittest
from test_ranked_pool import setup, SCOPE, LIVE, card, pool, DRESS
from optimization_worker.visual_batch import reserve_batch,accept_batch


class Batch(unittest.TestCase):
    def setUp(self):
        self.db=setup(batch=5)
        self.addCleanup(self.db.close)
        for i,pid in enumerate('ABCDE'):
            pool.record_exposure(self.db,SCOPE,card(pid,position=i),fence=LIVE)
            row=pool.items(self.db,SCOPE)[-1]
            row.update(ordinal=i,receipt_id=str(i)*32,photo_sha256=str(i)*64)
            pool.update_item(self.db,SCOPE,row)
        self.batch=self.next()

    def next(self):
        packet=reserve_batch(self.db,SCOPE,5,fence=LIVE)
        return dict(batch_id=packet['batch_id'],items=[dict(i,features=DRESS,differences=[]) for i in packet['items']])

    def save(self,packet):
        return accept_batch(self.db,SCOPE,packet,fence=LIVE)

    def test_partial_batch_replay(self):
        self.batch['items'].reverse()
        self.batch['items'][2]['photo_sha256']='a'*64
        result=self.save(self.batch)
        self.assertEqual(result['accepted_ids'],list('ABDE'))
        self.assertEqual(result['retry_ids'],['C'])
        self.assertEqual(result,self.save(self.batch))
        retry=self.next()
        self.assertEqual(len(retry['items']),1)
        retry['items'][0]['receipt_id']='x'
        self.assertEqual(self.save(retry)['review_ids'],['C'])
        self.assertEqual(len([r for r in pool.items(self.db,SCOPE) if 'score' in r]),5)

    def test_duplicate_and_lease(self):
        self.batch['items'].append(self.batch['items'][0])
        self.assertEqual(self.save(self.batch)['retry_ids'],['A'])
        with self.assertRaises(ValueError):
            accept_batch(self.db,SCOPE,self.batch,fence=lambda:False)
