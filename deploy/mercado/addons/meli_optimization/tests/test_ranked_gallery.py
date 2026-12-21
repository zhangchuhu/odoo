from odoo.tests import TransactionCase, tagged
from ..domain import visual_ranking as vr, canonical_hash


@tagged('post_install', '-at_install')
class TestRankedGallery(TransactionCase):
    def test_manifest_scope(self):
        manifest=dict(company=1,task=2,snapshot=3,k=10,version=vr.VERSION,order=[],reason='terms_exhausted',
                      source_sha='a'*64,terms='b'*64)
        manifest['digest']=canonical_hash(manifest)
        self.assertTrue(vr.valid_manifest(manifest,1,2,3,10))
        self.assertFalse(vr.valid_manifest(manifest,9,2,3,10))
        manifest['reason']='ranked_high'
        self.assertFalse(vr.valid_manifest(manifest,1,2,3,10))

    def test_ranked_gallery_current_snapshot_only(self):
        from ..models.workbench import ranked_public_result
        result = dict(ranking_manifest=dict(task=2, snapshot=3, company=1, order=['internal']),
                      candidates=[dict(item_id='41', ranking=dict(visual=980000),
                                       photo_sha256='internal', original_rank=2, import_order=1)])
        public = ranked_public_result(result, 1, 2, 3)
        self.assertNotIn('internal', str(public))
        self.assertEqual(public['candidates'][0]['ranking']['visual'], 980000)
        for scope in [(2,2,3),(1,5,3),(1,2,4)]:
            self.assertFalse(ranked_public_result(result, *scope))
        self.assertIn('ranking_manifest', result)

    def test_replacement_after_confirmed_only(self):
        a,b,c = ['shein-us:'+pid for pid in '123']
        manifest = dict(k=2,order=[[0]*5+[pid] for pid in '123'])
        skips = [dict(identity=b,reason='retry_exhausted',attempts=['detail1','detail2'])]
        self.assertFalse(vr.valid_slot(manifest,[a],[],c))
        self.assertFalse(vr.valid_slot(manifest,[a,b],skips,c))
        self.assertTrue(vr.valid_slot(manifest,[a],skips,c))
