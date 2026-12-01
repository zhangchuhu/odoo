import unittest
from unittest.mock import Mock

from optimization_worker.title_strategy import keywords, titles

class TitleStrategyTest(unittest.TestCase):
    def test_keywords_browser_offline_and_no_visual(self):
        action = {'context':{'visual_facts':[]}}
        read = Mock(return_value={'observations':[], 'fallback_reason':'browser_unavailable'})
        ask = Mock(return_value={'category':'dress','prefixes':['vestido mujer'],'terms':['vestido largo']})
        self.assertEqual(keywords(action,ask,lambda:True,read)['status'],'empty')
        ask.assert_not_called()
        action['context']['visual_facts']=[{'name':'服装类别','value':'连衣裙'}]
        result=keywords(action,ask,lambda:True,read)
        self.assertEqual(result['fallback_reason'],'browser_unavailable')
        self.assertEqual(result['keywords'][0]['text'],'vestido largo')

    def test_observed_words_precede_facts_and_conflicts_fall_back(self):
        action = {'context':{'visual_facts':[{'name':'类别','value':'连衣裙'}]}}
        obs = [{'id':'s1','text':'vestido mujer','position':1,'prefix':'vestido',
                'observed_at':'2026-12-01T00:00:00Z','evidence_sha256':'a'*64}]
        read = Mock(return_value={'observations':obs, 'fallback_reason':''})
        for ids in (['s1'], []):
            ask=Mock(side_effect=[{'category':'dress','prefixes':['vestido'],'terms':['vestido largo']},{'ids':ids,'rejected':[] if ids else [{'id':'s1','reason':'适用人群缺少事实依据'}]}])
            out=keywords(action,ask,lambda:True,read)
            self.assertEqual(out['observations'],obs)
            self.assertEqual(out['accepted_ids'],ids)
            self.assertEqual(out['rejected_suggestions'],[] if ids else [{'id':'s1','reason':'适用人群缺少事实依据'}])
            self.assertEqual(out['fallback_reason'],'' if ids else 'no_relevant_suggestions')
            self.assertEqual(out['keywords'][0]['text'],'vestido mujer' if ids else 'vestido largo')

    def test_unknown_composition_does_not_open_browser(self):
        action={'context':{'visual_facts':[{'name':'类别','value':'半身裙或套装'}]}}
        read=Mock()
        result=keywords(action,Mock(return_value={'category':'unknown','terms':[],'prefixes':[]}),lambda:True,read)
        self.assertEqual(result['status'],'empty')
        read.assert_not_called()

    def test_only_replace_invalid_candidates(self):
        facts=[dict(id='f',name='服装类别',value='裙子')]
        result=dict(accepted_ids=[],observations=[],visual_facts=facts,keywords=[])
        action=dict(payload=dict(max_title_length=60,keywords_artifact_id='1'),
                    context={'artifacts':{'1':{'payload':result}}})
        def row(text):
            return dict(text=text,fact_refs=['f'],suggestion_refs=[])
        ask=Mock(side_effect=[{'candidates':[row('Falda '+str(i)) for i in range(9)]+[row('x'*61)]},
                              {'rejected':[]},{'candidates':[row('Falda final')]},{'rejected':[]}])
        out=titles(action,ask,lambda:True)
        self.assertEqual(len(out['candidates']),10)
        self.assertIn('"needed": 1',ask.call_args_list[2].args[0])
        self.assertEqual(out['candidates'][9]['text'],'Falda final')
