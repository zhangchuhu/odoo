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

    def test_restore_unprojected(self):
        import json
        from optimization_worker import visual_batch
        self.batch['items'].pop(0)
        self.assertEqual(self.save(self.batch)['accepted_ids'],list('BCDE'))
        self.db.execute('CREATE TABLE visual_photos(id,scope,ordinal,photo,metadata,download,sha,file,observed_at,download_id,final_url)')
        self.db.execute('CREATE TABLE visual_verdicts(scope,ordinal)')
        for n,pid in enumerate('ABCDE'):
            self.db.execute('INSERT INTO visual_photos VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                (str(n)*32,'old',n,1,json.dumps({'detail':{'product_id':pid}}),'dir',str(n)*64,
                 str(n)+'.jpg','stamp',None,None))
        seen=[]
        visual_batch.restore_partial(self.db,SCOPE,'old','new',lambda name,sha:seen.append(name))
        self.assertEqual(seen,['1.jpg','2.jpg','3.jpg','4.jpg'])
        self.assertEqual(self.db.execute("SELECT count(*) FROM visual_photos WHERE scope='new'").fetchone()[0],4)

    def test_duplicate_and_lease(self):
        self.batch['items'].append(self.batch['items'][0])
        self.assertEqual(self.save(self.batch)['retry_ids'],['A'])
        with self.assertRaises(ValueError):
            accept_batch(self.db,SCOPE,self.batch,fence=lambda:False)
