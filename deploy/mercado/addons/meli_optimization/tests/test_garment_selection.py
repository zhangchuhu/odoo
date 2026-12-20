from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from .garment_common import GarmentCase
from ..models.optimization import PREFIX, bounded
from ..models.variant_workbench import _VARIANT_SNAPSHOT_GUARD


class GarmentSelectionCase(GarmentCase):
    def setUp(self):
        super().setUp()
        batch = self.env[PREFIX + 'batch'].create(dict(name='Preview'))
        self.case = self.ui.create(dict(name='Product', batch_id=batch.id))
        self.case._set(dict(variant_identity='confirmed', variant_item_id='MLM123', variant_members=['31']))
        self.originals = [self.pair(self.case, n)['artifact_id'] for n in (1, 2)]
        self.scope = dict(model='traditional', key='verified-group', label='Black', variant_ids=['31'],
                          site_variant_ids=['41'], picture_ids=['pic'], sizes=['M'])
        self.snapshot()
        gallery = self.ui.create(dict(name='Gallery', batch_id=batch.id, collection=True))
        snapshot = self.env[PREFIX + 'snapshot'].create(dict(case_id=gallery.id, payload={'title': 'Gallery'}))
        images = []
        for n in range(4):
            image = self.pair(gallery, n + 30)
            images.append(dict(artifact_id=str(image['artifact_id']), sha256=image['digest'],
                               mime_type='image/png', width=24, height=24))
        payload = dict(images=images)
        self.library = self.env[PREFIX + 'library']._append(dict(
            case_id=gallery.id, company_id=self.company.id, snapshot_id=snapshot.id, payload=payload,
            result_hash=bounded(payload), name='Gallery', site_id='MLM'))

    def snapshot(self, **values):
        payload = dict(title='White blouse', item_id='MLM123', variant_scope=self.scope,
                       source_image_artifact_ids=list(map(str, self.originals)))
        payload.update(values)
        self.snap = self.env[PREFIX + 'snapshot'].with_context(
            _variant_snapshot_guard=_VARIANT_SNAPSHOT_GUARD).create(dict(case_id=self.case.id, payload=payload))

    def selection(self, version=None, **values):
        garment = None
        if version:
            garment = dict(id=version.garment_id.id, version_id=version.id, line_ids=version.line_ids.ids[::-1])
        selection = dict(case_id=self.case.id, expected_revision=self.case.revision, snapshot_id=self.snap.id,
                         library_id=self.library.id, indices=[1, 0], snapshot_ids=self.originals[::-1],
                         garment=garment, anchor_ref=None)
        return dict(selection, **values)

    def preview(self, version=None, **values):
        return self.ui.with_user(self.editor).workbench_garment_preview(self.selection(version, **values))


@tagged('post_install', '-at_install')
class TestGarmentSelection(GarmentSelectionCase):
    def test_original_only_library_only_mixed(self):
        version = self.collect([3, 4])

        def counts():
            return [self.env[PREFIX + model].search_count([]) for model in ('task', 'garment.version', 'artifact')]

        before = counts()
        original = self.preview()
        self.assertFalse(original['blockers'])
        self.assertEqual([s['ref'] for s in original['sources']], [f'snapshot:{i}' for i in self.originals])
        self.assertEqual([t['index'] for t in original['targets']], [1, 0])
        self.assertEqual(original['target_color'], 'black')
        mixed = self.preview(version)
        self.assertFalse(mixed['blockers'])
        self.assertEqual(mixed['sources'][:2], original['sources'])
        self.assertEqual([s['ref'] for s in mixed['sources'][2:]], [f'garment:{i}' for i in version.line_ids.ids])
        self.assertEqual(before, counts())
        self.snapshot(source_image_artifact_ids=[])
        company_only = self.preview(version, snapshot_ids=[])
        self.assertFalse(company_only['blockers'])
        self.assertEqual(company_only['sources'], mixed['sources'][2:])

    def test_duplicate_anchor_remaps(self):
        from ..domain.garment_selection import merge_sources
        merged = merge_sources([dict(ref='snapshot:8', digest='a')],
                               [dict(ref='garment:3', digest='a'), dict(ref='garment:4', digest='b')])
        self.assertEqual([s['ref'] for s in merged], ['snapshot:8', 'garment:4'])
        self.assertEqual(merged[0]['aliases'], ['snapshot:8', 'garment:3'])
        self.identity = dict(self.identity, color_name='White')
        version = self.collect([1, 3])
        unconfirmed = self.preview(version)
        self.assertTrue(unconfirmed['needs_anchor'] and unconfirmed['blockers'])
        preview = self.preview(version, anchor_ref=f'garment:{version.line_ids[0].id}')
        self.assertFalse(preview['blockers'])
        self.assertEqual(preview['target_color'], 'black')
        self.assertEqual(preview['anchor_ref'], f'snapshot:{self.originals[0]}')
        origins = preview['sources'][0]['origins']
        self.assertEqual([o['artifact_id'] for o in origins],
                         [str(self.originals[0]), str(version.line_ids[0].artifact_id.id)])
        self.assertEqual(origins[1]['version_id'], version.id)
        self.assertTrue(self.preview(version, snapshot_ids=[], anchor_ref=preview['anchor_ref'])['blockers'])

    def test_unselected_missing_original(self):
        self.env[PREFIX + 'artifact'].browse(self.originals[0])._set(dict(mime_type=False))
        preview = self.preview(snapshot_ids=self.originals[1:])
        self.assertFalse(preview['blockers'])
        self.assertEqual(len(preview['sources']), 1)
        with self.assertRaises(ValidationError):
            self.preview()

    def test_color_and_bounds(self):
        version = self.collect(range(3, 104))
        garment = self.selection(version)['garment']
        twelve = self.preview(garment=dict(garment, line_ids=version.line_ids.ids[:10]))
        self.assertEqual((twelve['max_per_target'], twelve['task_count']), (9, 2))
        self.assertTrue(self.preview(version, snapshot_ids=[])['blockers'])
        self.assertTrue(self.preview(snapshot_ids=[])['blockers'])
        self.assertTrue(self.preview(indices=[])['blockers'])
        self.assertTrue(self.preview(indices=list(range(101)))['blockers'])
        for scope in (dict(self.scope, label='默认商品'), dict(self.scope, label='规格 31'),
                      dict(self.scope, variant_ids=['32']), None):
            self.snapshot(variant_scope=scope)
            self.assertTrue(self.preview()['blockers'])
        self.snapshot(variations=[dict(id=41, attribute_combinations=[dict(id='COLOR', value_name='Blue')])])
        self.assertTrue(self.preview()['blockers'])
        self.snapshot(variant_scope=dict(self.scope, label='规格 31'),
                      variations=[dict(id=41, attribute_combinations=[dict(id='COLOR', value_name='Negro')])])
        self.assertEqual(self.preview()['target_color'], 'negro')
        self.assertTrue(self.preview(garment=dict(garment, line_ids=version.line_ids.ids[:1]))['needs_anchor'])

    def test_preview_resolves_localized_color_only_for_matching_group(self):
        # Saved parent signature for COLOR 51994, independent of translated labels and sizes.
        scope = dict(self.scope, label='Pink',
                     attribute_signature='babcef14a65e9a9a0fc37428a560e31b4cc14913a6392e2dc1ea539a0682749d')
        for color_id in ('51994', '52049'):
            self.snapshot(variant_scope=scope, variations=[dict(id=41, attribute_combinations=[
                dict(id='COLOR', value_id=color_id, value_name='Rosa')])])
            preview = self.preview()
            if color_id == '51994':
                self.assertEqual(preview['target_color'], 'pink')
                self.assertFalse(preview['blockers'])
            else:
                self.assertFalse(preview['target_color'])
                self.assertTrue(preview['blockers'])

    def test_selection_boundaries(self):
        version = self.collect([4, 5])
        garment = self.selection(version)['garment']
        for values in (dict(snapshot_ids=[True]), dict(indices=[0, 0]), dict(indices=[True]),
                       dict(snapshot_ids=[version.line_ids[0].artifact_id.id]), dict(expected_revision=True),
                       dict(snapshot_id=self.library.snapshot_id.id), dict(target_color='red'),
                       dict(garment=dict(garment, line_ids=[True])), dict(garment=dict(garment, line_ids=[])),
                       dict(garment=dict(garment, version_id=version.id + 1))):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                self.preview(**values)
        with self.assertRaises(AccessError):
            self.ui.with_company(self.other).workbench_garment_preview(self.selection())
        self.library._set(dict(collection_archived=True))
        with self.assertRaises(ValidationError):
            self.preview()
