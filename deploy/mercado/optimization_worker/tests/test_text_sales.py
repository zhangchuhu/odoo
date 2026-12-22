import unittest
from test_global_pool import policy
from test_homepage_shortlist import cards
from optimization_worker.domain import global_pool as gp, homepage_selection as hp


def fast(mx=False, k=1):
    cfg = dict(policy(mx), k=k, min_sold=0)
    gp.configure_text_sales(cfg)
    return cfg


class LocalRanking(unittest.TestCase):
    def test_prompt_keeps_source_only(self):
        from optimization_worker.interactive_dispatcher import direct_collection_prompt
        for mx in (False,True):
            snap=dict(collection_mode='card-only-v1',homepage_selection=fast(mx),
                collection_config=dict(platform=fast(mx)['platform'],homepage_rounds=True,full_homepage=True))
            prompt=direct_collection_prompt(dict(context=dict(snapshot=dict(payload=snap))))
            self.assertIn('ranked_source',prompt)
            for token in ('visual_batch_next','visual_candidate_status','满 50 件','对已保存的首图进行判断'):
                self.assertNotIn(token,prompt)

    def test_weight_limit_and_category(self):
        self.assertEqual(gp.local_score(100,1000,1),850000)
        for k in (1,3,15,26,50):
            cfg=fast(k=k)
            self.assertEqual(cfg['shortlist']['limit'],min(k*2,50))
            gp.validate(cfg)
            with self.assertRaises(ValueError):
                gp.validate(dict(cfg,selection_mode='visual'))
        for profile, title in [('dress.v1','Conjunto de blusa y pantalón'),
                               ('pants_set.v1','Blouse and skirt set'),('skirt_set.v1','Vestido largo'),
                               ('skirt_set.v1','Skirt only'),('pants_set.v1','Solo blusa')]:
            self.assertTrue(hp.shortlist.category_conflict(profile,title))

    def test_choose_best_across_sorts_then_fill_gap(self):
        for mx in (False,True):
            cfg=fast(mx)
            rows=cards(cfg['sorts'][0],range(5),[2,3])
            if not mx:
                rows.extend(cards('rated',[2,5]))
            for r in rows:
                r['card']['sales_text']='100 vendidos' if mx else '100 sold'
            rows[0]['card']['title']='Pants set'
            rows[1]['card']['sales_text']='10000 vendidos' if mx else '10000 sold'
            rows[3]['card']['is_ad']=True
            result=gp.select_term(cfg,rows,[])
            self.assertEqual([v[0] for v in result['picks']],['1','2'])
            self.assertEqual(result['audit'][0][-1],'category_conflict')
            self.assertEqual(result['remaining'],0)
            self.assertEqual(gp.pool_stop(2,1,4,limit=2),'pool_full')
            first=gp.select_term(cfg,rows[:2],[])['picks']
            again=gp.select_term(cfg,rows,first)
            self.assertEqual([v[0] for v in again['picks']],['2'])

class ModeBoundaries(unittest.TestCase):
    def test_sealed_plan_and_mode_boundary(self):
        from test_shein_homepage import prompt
        from unittest.mock import patch
        self.enterContext(patch.dict('os.environ', SHEIN_VISUAL_NATIVE_SORT='1'))
        for quick in (False, True):
            text = prompt(quick)
            self.assertNotIn('prepare_suggestions', text)
            self.assertEqual('visual_batch_next' in text, not quick)
            self.assertEqual('本地排名' in text, quick)
            self.assertNotIn('开始原生排序',text)
            self.assertNotIn('请切换为', text)
            self.assertLess(text.index('binding.sort_handoff'), text.index('state=switch'))
            self.assertLess(text.index('state=switch'), text.index('本地排名' if quick else 'visual_batch_next'))
