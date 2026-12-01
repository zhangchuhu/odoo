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
