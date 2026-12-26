import unittest

from optimization_worker.gallery_evidence_v2 import validate_gallery_evidence


class GalleryEvidenceV2Tests(unittest.TestCase):
    def test_shein_originals_and_thumbnails_are_independently_validated_in_order(self):
        evidence={'version':'gallery_evidence_v2','platform':'shein-us','identity':'shein-us:123',
                  'variant':'grey','photos':[
                      {'order':0,'thumbnail':'https://img.ltwebstatic.com/a_thumbnail_220x293.webp','source':'https://img.sheincdn.com/large/other.jpg'},
                      {'order':1,'thumbnail':'https://img.ltwebstatic.com/b_thumbnail_220x293.webp','source':'https://img.ltwebstatic.com/b.webp'}]}
        images=[p['source'] for p in evidence['photos']]
        self.assertEqual(validate_gallery_evidence(evidence,'shein-us','shein-us:123',images),evidence)
        duplicate = dict(evidence, photos=[evidence['photos'][0],dict(evidence['photos'][1],source=images[0])])
        with self.assertRaisesRegex(ValueError,'Duplicate'):
            validate_gallery_evidence(duplicate,'shein-us','shein-us:123',[images[0],images[0]])
        bad={**evidence,'photos':list(reversed(evidence['photos']))}
        with self.assertRaises(ValueError):validate_gallery_evidence(bad,'shein-us','shein-us:123',images)
        repeated={**evidence,'photos':[dict(evidence['photos'][0],thumbnail=evidence['photos'][1]['thumbnail']),evidence['photos'][1]]}
        self.assertEqual(validate_gallery_evidence(repeated,'shein-us','shein-us:123',images),repeated)

    def test_shein_avif_card_rendition_binds_only_to_the_same_original(self):
        from optimization_worker.domain import gallery_image_identity
        base='https://img.ltwebstatic.com/v4/j/spmp/2026/10/08/30/17914679092f4bb077cf52291e25c2bc1d56256bd0'
        card=gallery_image_identity(base+'_thumbnail_405x.avif','shein-us')
        self.assertEqual(card,gallery_image_identity(base+'.webp','shein-us'))
        self.assertNotEqual(card,gallery_image_identity(base[:-1]+'1.webp','shein-us'))

    def test_mercado_card_and_viewer_renditions_match_only_the_same_asset(self):
        cdn = 'https://http2.mlstatic.com/'
        asset = '843998-MLM94132912084_102025'
        thumb = cdn + 'D_Q_NP_2X_' + asset + '-R-conjunto.webp'
        source = cdn + 'D_NQ_NP_2X_' + asset + '-F-conjunto.webp'
        row = dict(order=0, source=source, thumbnail=thumb)
        evidence = dict(version='gallery_evidence_v2', platform='mercado-libre-mx',
                        identity='mercado-libre-mx:MLM2257282835', variant='black', photos=[row])
        validate_gallery_evidence(evidence, evidence['platform'], evidence['identity'], [source])
        row['thumbnail'] = thumb.replace('94132912084', '94132912085')
        with self.assertRaises(ValueError):
            validate_gallery_evidence(evidence, evidence['platform'], evidence['identity'], [source])

    def test_mercado_still_rejects_reused_thumbnail_for_another_original(self):
        platform, identity = 'mercado-libre-mx', 'mercado-libre-mx:MLM123'
        images = ['https://http2.mlstatic.com/a.jpg', 'https://http2.mlstatic.com/b.jpg']
        photos = [dict(order=i, thumbnail=images[0], source=url) for i, url in enumerate(images)]
        evidence = dict(version='gallery_evidence_v2', platform=platform, identity=identity,
                        variant='black', photos=photos)
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            validate_gallery_evidence(evidence, platform, identity, images)

    def test_rejects_wrong_platform_identity_and_untrusted_hosts(self):
        evidence={'version':'gallery_evidence_v2','platform':'shein-us','identity':'shein-us:123','variant':'grey',
                  'photos':[{'order':0,'thumbnail':'https://evil.example/a.webp','source':'https://img.ltwebstatic.com/a.webp'}]}
        with self.assertRaises(ValueError):validate_gallery_evidence(evidence,'shein-us','shein-us:123',['https://img.ltwebstatic.com/a.webp'])
        with self.assertRaises(ValueError):validate_gallery_evidence(evidence,'shein-us','shein-us:456',['https://img.ltwebstatic.com/a.webp'])
