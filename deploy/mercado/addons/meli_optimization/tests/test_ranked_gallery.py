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
