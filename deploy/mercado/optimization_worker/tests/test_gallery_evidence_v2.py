import unittest

from optimization_worker.gallery_evidence_v2 import validate_gallery_evidence


class GalleryEvidenceV2Tests(unittest.TestCase):
    def test_shein_originals_match_visible_thumbnails_in_order(self):
        evidence={'version':'gallery_evidence_v2','platform':'shein-us','identity':'shein-us:123',
                  'variant':'grey','photos':[
                      {'order':0,'thumbnail':'https://img.ltwebstatic.com/a_thumbnail_220x293.webp','source':'https://img.ltwebstatic.com/a.webp'},
                      {'order':1,'thumbnail':'https://img.ltwebstatic.com/b_thumbnail_220x293.webp','source':'https://img.ltwebstatic.com/b.webp'}]}
        images=[p['source'] for p in evidence['photos']]
        self.assertEqual(validate_gallery_evidence(evidence,'shein-us','shein-us:123',images),evidence)
        bad={**evidence,'photos':list(reversed(evidence['photos']))}
        with self.assertRaises(ValueError):validate_gallery_evidence(bad,'shein-us','shein-us:123',images)
        bad={**evidence,'photos':[dict(evidence['photos'][0],thumbnail=evidence['photos'][1]['thumbnail']),evidence['photos'][1]]}
        with self.assertRaises(ValueError):validate_gallery_evidence(bad,'shein-us','shein-us:123',images)

    def test_rejects_wrong_platform_identity_and_untrusted_hosts(self):
        evidence={'version':'gallery_evidence_v2','platform':'shein-us','identity':'shein-us:123','variant':'grey',
                  'photos':[{'order':0,'thumbnail':'https://evil.example/a.webp','source':'https://img.ltwebstatic.com/a.webp'}]}
        with self.assertRaises(ValueError):validate_gallery_evidence(evidence,'shein-us','shein-us:123',['https://img.ltwebstatic.com/a.webp'])
        with self.assertRaises(ValueError):validate_gallery_evidence(evidence,'shein-us','shein-us:456',['https://img.ltwebstatic.com/a.webp'])
