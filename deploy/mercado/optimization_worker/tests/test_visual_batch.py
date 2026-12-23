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


class SetBatch(unittest.TestCase):
    def setUp(self):
        from test_homepage_profiles import SKIRT, set_policy
        from optimization_worker.skirt_set_visual import VERSION
        self.source=dict(SKIRT,top_length='regular',piece_count=None)
        self.policy=dict(set_policy(), source=self.source, rules_version=VERSION,
                         design=dict(primary=dict(category=SKIRT['category'],components=None,length='long',
                                                  sleeve_length='long',shoulders=None,silhouette='straight',
                                                  fit=None,structure=None),
                                     styles=[],secondary=[],occasions=[]))

    def test_set_batch_rules(self):
        from optimization_worker.visual_batch import batch_rules
        rules=batch_rules(self.policy)
        self.assertEqual(rules['ignored_fields'],['sleeve_length','skirt_length'])
        self.assertEqual(rules['category_by_bottom']['skirt'],'womens_skirt_set')
        self.assertEqual(batch_rules(dict(self.policy,profile='pants_set.v1'))['ignored_fields'],['sleeve_length'])
        self.assertFalse(batch_rules(dict(self.policy,profile='dress.v1')))
        self.assertFalse(batch_rules(dict(self.policy,selection_mode='text_sales')))

    def test_set_batch_raw_and_effective(self):
        from optimization_worker.visual_batch import observations,design
        raw=dict(self.source,category='set')
        source,candidate,*_=observations(self.policy,raw)
        self.assertEqual(candidate['category'],'womens_skirt_set')
        self.assertEqual(raw['category'],'set')
        self.assertEqual(design(self.policy)['primary'],source)
        self.assertIsNone(source['length'])
        self.assertIsNone(candidate['sleeve_length'])
        self.assertEqual(self.policy['design']['primary']['length'],'long')

    def test_set_replay_same_level(self):
        from optimization_worker.visual_batch import observations, assess_visual
        reference=None
        for length in ('mini','knee','midi','long',None):
            for sleeve in ('short','long',None):
                raw=dict(self.source,category='set',skirt_length=length,sleeve_length=sleeve)
                result=assess_visual(*observations(self.policy,raw),homepage_rounds=True,
                                     rules_version=self.policy['rules_version'])
                self.assertNotIn(result['level'],('reject','review'))
                if reference is None:
                    reference=result
                self.assertEqual(result,reference)

    def test_progress_ranks_across_terms(self):
        from optimization_worker.domain import homepage_selection as hp
        score=hp.score_for(self.policy,self.source,self.source,'competitor')
        row=dict(score=score,identity='A',first_seen=1,metrics={'sold_lower_bound':500},exposure={'query_index':1})
        self.assertEqual(pool.key_for(row),hp.rank_key(row))
