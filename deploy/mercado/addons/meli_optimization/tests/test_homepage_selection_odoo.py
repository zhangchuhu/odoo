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

    def test_no_unverified_slot(self):
        manifest=dict(k=1,platform='shein-us',order=[[0]*5+[i] for i in ('1','2')])
        self.assertFalse(hp.valid_slot(manifest,[],[],'shein-us:2'))
        self.assertTrue(hp.valid_slot(manifest,[],[],'shein-us:1'))
        self.assertFalse(hp.valid_slot(manifest,['shein-us:1'],[],'shein-us:2'))
        self.assertFalse(hp.valid_manifest({},1,2,3,1))
