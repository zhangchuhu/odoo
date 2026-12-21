import unittest
from copy import deepcopy
from test_shein_group_features import features
from test_shein_research_terms import fixture
from optimization_worker.shein_four_groups import build_groups, seal, validate_v5_selection


def shirt():
    return features(codes=['shirt_collar','long_sleeve','button_front'], garment='casual',
                    facts=[('服装类别','衬衫裙'), ('袖型','长袖'), ('闭合方式','前排扣')])


class GroupTests(unittest.TestCase):
    def test_shirt_dress(self):
        rows = build_groups(shirt(), [])
        self.assertEqual([r['text'] for r in rows], ['long sleeve button front shirt dress',
                         'button front shirt dress','dress women casual','dress women'])
        self.assertEqual(rows[0]['score'],75)
        self.assertEqual(build_groups(shirt(),None)[0]['score'],100)
        self.assertEqual(build_groups(shirt(),[rows[0]['text']])[0]['score'],100)

    def test_lace(self):
        f=features(codes=['lace','short_sleeve','belted','maxi_length'],style='elegant',garment='优雅')
        self.assertEqual([r['text'] for r in build_groups(f,None)], [
            'short sleeve belted lace maxi dress','lace maxi dress','dress women elegant','dress women'])

    def test_pants_set(self):
        f=features('womens_pants_set',None,['striped','long_sleeve','wide_leg'],garment='休闲')
        self.assertEqual([r['text'] for r in build_groups(f,None)], [
            'long sleeve wide leg striped pants set','wide leg striped pants set','pants set women casual','pants set women'])

    def test_missing(self):
        rows=build_groups(dict(shirt(),style=None),None)
        self.assertEqual([r['query_index'] for r in rows],[0,1,None,2])
        self.assertEqual([r['text'] for r in build_groups(features(audience='girls'),[])],
                         [None,None,None,'dress girls'])

    def test_no_valid_term(self):
        self.assertFalse(any(r['text'] for r in build_groups(features(audience=None),[])))

    def test_synonyms(self):
        rows=build_groups(shirt(),['SHIRT DRESSES button-down long sleeves','short sleeve dress'])
        self.assertEqual(rows[0]['score'],100)

    def test_ties(self):
        f=shirt()
        rows=build_groups(f,[])
        f['features'].reverse()
        self.assertEqual(rows,build_groups(f,[]))

    def test_restore(self):
        record,claim,profile=fixture()
        record['context']['snapshot']['payload'].update(search_group_schema=5,search_audience='women')
        selection=seal(record,claim,profile,[])
        validate_v5_selection(selection,record,claim)
        bad=deepcopy(selection)
        bad['groups'][0]['text']='dress'
        with self.assertRaises(ValueError):
            validate_v5_selection(bad,record,claim)


def v5case(test, audience='women', style='elegant'):
    import os
    from unittest.mock import patch
    from test_home_suggestion_bootstrap import ShirtDressPilotTests
    case=ShirtDressPilotTests()
    case.setUp()
    test.addCleanup(case.doCleanups)
    gate=patch.dict(os.environ,SHEIN_FOUR_GROUP_SNAPSHOTS='all')
    gate.start()
    test.addCleanup(gate.stop)
    with case.store._db() as db:
        record=case.store._get(db,case.id)
        snap=record['context']['snapshot']['payload']
        snap.update(search_group_schema=5,search_audience=audience,garment=style)
        case.context['snapshot']['payload'].update(snap)
        case.store._put(db,record)
    case.profile.update(style_codes=['elegant'],style=['elegant'])
    case.profile['query_seeds'][2]='elegant lace maxi dress'
    return case


class Selection(unittest.TestCase):
    def test_seal(self):
        case=v5case(self)
        result=case.seal(observed=True)
        self.assertEqual(result['search_term_version'],5)
        self.assertEqual(len(result['queries']),4)
        self.assertEqual(result['queries'],result['search_tiers'])
