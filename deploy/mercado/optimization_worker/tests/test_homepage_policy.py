import unittest
from test_visual_ranking import DRESS
from optimization_worker.domain import homepage_selection as hp
from optimization_worker.homepage_policy import freeze_homepage_policy

class Policy(unittest.TestCase):
    def setUp(self):
        config=dict(platform='shein-us',strategy='shein-home-v1',full_homepage=True,
                    homepage_rounds=True,min_sold=50,result_limit=1)
        self.snap=dict(collection_config=config,collection_mode='card-only-v1',search_mode='continuous-v1',
                       card_only_acceptance=False,search_group_schema=5)
        self.claim=dict(id=5,company_id=4,snapshot_id=3)
        self.plan=dict(category='dress',design_profile={'primary':dict(category='dress',components='one_piece',
                        sleeve_length='short',length='midi')},platform='shein-us',strategy='shein-home-v1',viewed_source_sha256='a'*64)
        self.rec=dict(context={'snapshot':{'payload':self.snap}},collector_plan={'plan':self.plan,'search_group_digest':'x'},
                      suggestion_selection=dict(search_term_version=5,search_digest='x',search_tiers=[{'text':'dress'}]))

    def test_ordinary_not_pilot(self):
        self.assertIsNone(freeze_homepage_policy(self.rec,self.claim,DRESS))
        self.snap['homepage_selection']=hp.settings('shein-us',{'shein':'dress'}.get)
        policy=freeze_homepage_policy(self.rec,self.claim,DRESS)
        self.assertEqual(policy['profile'],'dress.v1')
        self.assertEqual(policy['sorts'],['popular','rated'])
        self.assertEqual(policy['batch'],1)
        for bad in [None,{},dict(DRESS,length='mini'),dict(DRESS,garment_kind=None)]:
            with self.assertRaises(ValueError):
                freeze_homepage_policy(self.rec,self.claim,bad)
        self.rec['collector_plan']['search_group_digest']='wrong'
        with self.assertRaises(ValueError):
            freeze_homepage_policy(self.rec,self.claim,DRESS)

    def test_set_piece_count_in_quick_and_visual_modes(self):
        from test_homepage_profiles import SKIRT, SET
        for source in (SKIRT, SET, dict(SET, category='womens_shorts_set', bottom_type='shorts', pants_length='short')):
            category = source['category']
            self.plan.update(category=category, design_profile={'primary': dict(category=category, sleeve_length='short')})
            config = dict(shein='apparel', profiles='skirt_set.v1,pants_set.v1', shortlist='global-pool-v2')
            settings = self.snap['homepage_selection'] = dict(hp.settings('shein-us', config.get), k=1)
            unknown = dict(source, piece_count=None)
            for mode in ('visual', 'text_sales'):
                if mode == 'text_sales':
                    hp.global_pool.configure_text_sales(settings)
                with self.subTest(category=category, mode=mode):
                    for count in ('one', 'three', 'four'):
                        with self.assertRaisesRegex(ValueError, 'piece_count'):
                            freeze_homepage_policy(self.rec, self.claim, dict(source, piece_count=count))
                    for bottom in (None, 'pants' if source == SKIRT else 'skirt'):
                        with self.assertRaisesRegex(ValueError, 'bottom_type'):
                            freeze_homepage_policy(self.rec, self.claim, dict(unknown, bottom_type=bottom))
                    known = freeze_homepage_policy(self.rec, self.claim, source)
                    self.assertEqual(known['source']['piece_count']['value'], 'two')
                    policy = freeze_homepage_policy(self.rec, self.claim, unknown)
                    self.assertEqual(policy['source']['piece_count'], dict(status='unknown', value=None))

    def test_pool_snapshot(self):
        self.snap['homepage_selection']=hp.settings('shein-us',dict(shein='dress',batch='5',shortlist='global-pool-v2').get)
        self.snap['homepage_selection']['k']=1
        p=freeze_homepage_policy(self.rec,self.claim,DRESS)
        self.assertEqual((p['batch'],p['shortlist']['limit'],p['admission']),(1,50,'global-fill-v2'))
        for k in (0,True,51):
            self.snap['collection_config']['result_limit']=k
            with self.assertRaises(ValueError):
                freeze_homepage_policy(self.rec,self.claim,DRESS)
        self.snap['collection_config']['result_limit']=1
        self.snap['homepage_selection']['shortlist']['limit']=51
        with self.assertRaises(ValueError):
            freeze_homepage_policy(self.rec,self.claim,DRESS)

    def test_disabled_scope_blocks_only_target_garments(self):
        from optimization_worker.homepage_policy import HomepageUnavailable
        self.snap['homepage_selection']=dict(hp.settings('shein-us',dict(shein='off',shortlist='global-pool-v2').get),k=1)
        with self.assertRaises(HomepageUnavailable):
            freeze_homepage_policy(self.rec,self.claim,DRESS)
        self.plan.update(category='top')
        self.assertIsNone(freeze_homepage_policy(self.rec,self.claim,None))

    def test_global_handoff_does_not_wait_for_gallery(self):
        from optimization_worker.interactive_dispatcher import direct_collection_prompt
        self.snap['homepage_selection']=dict(hp.settings('shein-us',dict(shein='dress',shortlist='global-pool-v2').get),k=1)
        prompt=direct_collection_prompt(dict(context=self.rec['context']))
        self.assertNotIn('图库完成且回到 prepared',prompt)

    def test_unmarked_ordinary_task_is_blocked_when_category_resolved(self):
        from optimization_worker.homepage_policy import HomepageUnavailable
        from optimization_worker.ranked_pool import freeze_policy
        with self.assertRaises(HomepageUnavailable):
            freeze_policy(self.rec,self.claim,{})

    def test_new_set_source(self):
        from test_homepage_profiles import SKIRT, set_policy
        settings = self.snap['homepage_selection'] = dict(set_policy(),k=1)
        self.plan.update(category=SKIRT['category'],design_profile={'primary':dict(category=SKIRT['category'],sleeve_length='long')})
        source = dict(SKIRT,piece_count=None,skirt_length=None,waist=None)
        result = freeze_homepage_policy(self.rec,self.claim,source)
        self.assertIsNone(result['source']['sleeve_length']['value'])
        self.assertEqual(source['sleeve_length'],'short')
        for bad in ('invalid', None):
            settings['shortlist']['set_rules'] = bad
            with self.assertRaises(ValueError):
                freeze_homepage_policy(self.rec,self.claim,source)
