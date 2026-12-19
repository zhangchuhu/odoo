from odoo.tests import TransactionCase, tagged
from ..domain import homepage_selection as hp


@tagged('post_install', '-at_install')
class TestHomepageSelection(TransactionCase):
    def test_frozen_profiles(self):
        params = {'shein':'apparel', 'profiles':'top.v1,unknown'}
        settings = hp.settings('shein-us', params.get)
        params.clear()
        self.assertEqual(settings['profiles'], ['dress.v1', 'top.v1'])
        self.assertEqual(settings['sorts'], ['popular', 'rated'])
        self.assertIsNone(hp.settings('shein-us', params.get))

    def test_mx_scope_is_independent(self):
        params = {'mx':'dress.v1,pants_set.v1', 'shein':'off'}
        settings = hp.settings('mercado-libre-mx', params.get)
        self.assertEqual(settings['sorts'], ['default'])
        self.assertEqual(settings['profiles'], ['dress.v1','pants_set.v1'])
        self.assertIsNone(hp.settings('shein-us', params.get))
        self.assertTrue(hp.valid_slot(dict(k=1,platform='mercado-libre-mx',
                                         order=[[0]*5+['MLM123']]),[],[],'mercado-libre-mx:MLM123'))

    def test_no_unverified_slot(self):
        manifest=dict(k=1,platform='shein-us',order=[[0]*5+[i] for i in ('1','2')])
        self.assertFalse(hp.valid_slot(manifest,[],[],'shein-us:2'))
        self.assertTrue(hp.valid_slot(manifest,[],[],'shein-us:1'))
        self.assertFalse(hp.valid_slot(manifest,['shein-us:1'],[],'shein-us:2'))
        self.assertFalse(hp.valid_manifest({},1,2,3,1))

    def test_quota_admission_requires_complete_policy(self):
        for platform,sorts in [('shein-us',['popular','rated']),('mercado-libre-mx',['default'])]:
            p=hp.settings(platform,dict(shein='apparel',mx='dress.v1',profiles='top.v1',shortlist='title-rank-v1').get)
            self.assertEqual(p['profiles'],['dress.v1'])
            self.assertEqual(p['sorts'],sorts)
            self.assertTrue(hp.shortlist.active(p))
            p.pop('admission')
            with self.assertRaises(ValueError):
                hp.shortlist.active(p)
