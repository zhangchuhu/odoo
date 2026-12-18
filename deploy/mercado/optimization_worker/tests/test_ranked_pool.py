import sqlite3
import unittest
from optimization_worker import ranked_pool as pool
from test_visual_ranking import DRESS

SCOPE = ('req','plan',1)
LIVE = lambda: True

def setup(k=10,**kw):
    db=sqlite3.connect(':memory:')
    policy=dict(k=k,source=DRESS,sha='a'*64,sorts=['default'],batch=1,task=1,snapshot=2,company=3)
    pool.initialize(db,SCOPE,dict(policy,**kw),fence=LIVE)
    return db

def card(pid='A',index=0,sort='default',position=1):
    return dict(query_index=index,sort_code=sort,batch_index=0,position=position,sha='b'*64,
                card=dict(product_id=pid,sales_text='1250 sold',thumbnail_url='https://img.ltwebstatic.com/test.jpg'),usable=True)

class Pool(unittest.TestCase):
    def test_exposure_scope_and_recovery(self):
        db=setup()
        self.addCleanup(db.close)
        pool.record_exposure(db,SCOPE,dict(card(index=2),usable=False),fence=LIVE)
        for index in range(2):
            for sort in ('popular','rated','recommend'):
                pool.record_exposure(db,SCOPE,card(index=index,sort=sort),fence=LIVE)
        self.assertEqual(len(pool.items(db,SCOPE)),1)
        self.assertEqual(db.execute('select count(*) from ranked_exposures').fetchone()[0],7)
        pool.record_exposure(db,SCOPE,card('B',position=2),fence=LIVE)
        self.assertEqual(len(pool.items(db,SCOPE)),2)
        with self.assertRaises(ValueError):
            pool.record_exposure(db,SCOPE,card(),fence=lambda:False)
        new=('next','plan2',2)
        policy=pool.state(db,SCOPE)['policy']
        with self.assertRaises(ValueError):
            pool.recover(db,SCOPE,new,dict(policy,snapshot=88),fence=LIVE)
        pool.recover(db,SCOPE,new,policy,fence=LIVE)
        self.assertEqual(len(pool.items(db,new)),2)
        with self.assertRaises(ValueError):
            pool.record_exposure(db,SCOPE,card(),fence=LIVE)
        db.execute("update ranked_items set body='{}'")
        with self.assertRaises(ValueError):
            pool.items(db,new)

    def test_default_closed(self):
        self.assertIsNone(pool.freeze_policy({}, {}, {}))

    def test_single_dress_component_status(self):
        from test_shein_research_terms import fixture
        record,claim,_=fixture()
        plan=dict(platform='shein-us',strategy='shein-home-v1',category='dress',
                  viewed_source_sha256='a'*64,design_profile={'primary':dict(DRESS)})
        record.update(collector_plan=dict(plan=plan),ranked_source=DRESS,
                      suggestion_selection=dict(search_term_version=4,search_tiers=[]))
        for component,enabled in [({'status':'not_applicable','value':None},True),
                                  ({'status':'known','value':['dress']},True),
                                  ({'status':'unknown'},False),(['dress','jacket'],False)]:
            plan['design_profile']['primary']['components']=component
            self.assertEqual(bool(pool.freeze_policy(record,claim,{'SHEIN_RANKED_SNAPSHOTS':'5'})),enabled)
