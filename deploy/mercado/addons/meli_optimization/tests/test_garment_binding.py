from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
import uuid

from odoo import api, sql_db, SUPERUSER_ID
from odoo.exceptions import AccessError, ConcurrencyError, ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from .garment_common import GarmentCase
from .test_garment_selection import GarmentSelectionCase
from ..models import garment_source, optimization
from ..models.optimization import PREFIX


def key():
    return str(uuid.uuid4())


def store(i):
    return dict(name='Shop %d' % i, state='connected', seller_id=str(i), marketplace_seller_id=str(i + 10),
                site='MLM', logistic_type='fulfillment', access_token='synthetic')


def target(shop, item, color='blue'):
    return dict(company_id=shop.company_id.id, shop_id=shop.id, site=shop.site, seller_id=shop.seller_id,
                marketplace_seller_id=shop.marketplace_seller_id, logistic_type=shop.logistic_type,
                item_id=item, parent_id='CBT' + item[3:], variant_key=color, signature=color,
                members=['31', '32'], site_members=['41', '42'], label=color, color=color, sizes=['S', 'M'],
                picture_ids=['pic'], thumbnail='https://example.invalid/pic', title='Product')


@tagged('post_install', '-at_install')
class TestGarmentBinding(GarmentSelectionCase):
    def setUp(self):
        super().setUp()
        self.identity = dict(self.identity, color_name='Blue')
        self.version = self.collect([3, 4])
        self.gid = self.version.garment_id.id
        self.enable_cos()
        self.enterContext(patch.object(optimization, '_image_mode', return_value='cos_direct'))
        self.editor.write({'group_ids': [(4, self.env.ref(group).id) for group in (
            'meli_bff.group_reader', 'meli_oerp.group_mercadolibre_manager')]})
        self.api = self.ui.with_user(self.editor)
        self.shops = self.env['meli.independent.store'].create([store(121), store(122)])
        first, second = self.shops.ids
        self.rows = [dict(shop_id=shop, item_id=item, variant_key='blue')
                     for shop, item in [(first, 'MLM11'), (first, 'MLM12'), (second, 'MLM13')]]
        self.targets = {(row['shop_id'], row['item_id']): [
            dict(target=target(self.shops.browse(row['shop_id']), row['item_id']), reason='', sku_qty={})]
            for row in self.rows}
        self.enterContext(patch.object(type(self.ui), '_patrol_targets', side_effect=lambda s, i: self.targets[s, i]))

    def bind(self, rows, gid=None):
        gid = gid or self.gid
        preview = self.api.workbench_garment_binding_preview(gid, rows)
        self.assertTrue(preview['can_apply'], preview)
        return self.api.workbench_garment_binding_apply(gid, rows, preview['digest'], key())

    def source(self):
        garment = self.version.garment_id
        job = garment.last_collect_id
        item = 'MLM11'
        pictures = ['123-CBT456_082026', '124-CBT456_082026']
        metadata = dict(shop_id=self.shops[0].id, picture_ids=pictures, variation_ids=['41', '42'],
                        review_variant=dict(listing=item))
        garment._set(dict(platform='mercado-libre-mx', item_key=item, metadata=metadata, color_name='Azul'))
        job.write(dict(destination='garment', garment_id=garment.id, state='done',
                       target=dict(platform=garment.platform, listing=item), submitted_by=self.editor.id,
                       observed_metadata=metadata, images=[
                           dict(artifact_id=str(line.artifact_id.id),
                                source='https://http2.mlstatic.com/D_' + pid + '-F.jpg')
                           for line, pid in zip(self.version.line_ids, pictures, strict=True)]))
        verified = target(self.shops[0], item)
        verified['picture_ids'] = pictures
        site = dict(variations=[dict(id=i, attribute_combinations=[dict(id='COLOR', value_name='Azul')])
                                for i in verified['site_members']])
        self.enterContext(patch.object(type(self.ui), '_variant_preflight', return_value=(site, {}, {})))
        self.enterContext(patch.object(garment_source, 'verified_targets', return_value=[
            dict(reason='', target=verified)]))
        return verified

    def test_auto_source_localized_color_receipt_and_unbind(self):
        verified = self.source()
        bind = garment_source.bind_source
        self.assertEqual(bind(self.api, self.gid), 'ready')
        self.assertFalse(self.api.workbench_garment_binding_list(self.gid)['total'])
        self.assertEqual(bind(self.api, self.gid, apply=True), 'bound')
        self.assertEqual(bind(self.api, self.gid, apply=True), 'existing_or_unbound')
        row = self.api._patrol_binding(verified)['binding']
        self.assertEqual(row.anchor_digest, self.version.line_ids[0].digest)
        self.assertEqual(row.actor_id.id, self.editor.id)
        self.assertEqual(self.api.workbench_garments({'bindingItemId': 'MLM11'})['total'], 1)
        self.api.workbench_garment_binding_unbind(row.id, 1, key())
        self.assertEqual(bind(self.api, self.gid, apply=True), 'existing_or_unbound')
        self.assertFalse(self.api.workbench_garment_binding_list(self.gid)['total'])

    def test_auto_source_refuses_wrong_shop_photos_and_skus(self):
        verified = self.source()
        for field, value in [('shop_id', self.shops[1].id), ('picture_ids', ['other']),
                             ('site_members', ['41']), ('item_id', 'MLM12')]:
            with self.subTest(field=field), patch.dict(verified, {field: value}):
                self.assertEqual(garment_source.bind_source(self.api, self.gid, apply=True), 'variant_unverified')
        self.assertFalse(self.api.workbench_garment_binding_list(self.gid)['total'])

    def test_auto_source_no_implicit_replacement(self):
        self.source()
        self.identity = dict(self.identity, item_key='other')
        other = self.collect([5]).garment_id
        self.bind(self.rows[:1], other.id)
        self.assertEqual(garment_source.bind_source(self.api, self.gid, apply=True), 'binding_history')
        self.assertEqual(self.api.workbench_garment_binding_list(other.id)['total'], 1)

    def test_auto_source_excluded_images_cannot_become_anchors(self):
        verified = self.source()
        with patch.object(garment_source, '_trusted_rows', return_value=([], set())):
            self.assertEqual(garment_source.bind_source(self.api, self.gid, apply=True), 'bound')
        row = self.api._patrol_binding(verified)['binding']
        self.assertFalse(row.anchor_digest)
        self.assertEqual(row.response['trusted_count'], 0)
        with patch('odoo.addons.meli_optimization.models.patrol_reference._trusted_rows',
                   return_value=([], set())):
            self.assertIsNone(self.api._patrol_garment_reference(
                self.version.garment_id.with_user(self.editor), row, 'blue', True, ''))

    def test_identical_galleries_bind_only_newer_record(self):
        self.source()
        self.identity = dict(self.identity, color_key='other')
        original = self.version
        self.version = self.collect([3, 4])
        self.source()
        self.assertEqual(garment_source.bind_source(self.api, original.garment_id.id, apply=True),
                         'duplicate_source')
        self.assertEqual(garment_source.bind_source(self.api, self.version.garment_id.id, apply=True),
                         'bound')

    def test_two_shops_three_targets(self):
        def listing():
            return self.api.workbench_garment_binding_list(self.gid)['rows']

        def active():
            return {(r['shop_id'], r['item_id'], r['variant_key']) for r in listing()}

        request = key()
        preview = self.api.workbench_garment_binding_preview(self.gid, self.rows)
        args = self.gid, self.rows, preview['digest'], request
        receipt = self.api.workbench_garment_binding_apply(*args)
        first, second = self.shops.ids
        expected = {(first, 'MLM11', 'blue'), (first, 'MLM12', 'blue'), (second, 'MLM13', 'blue')}
        self.assertEqual(active(), expected)
        with self.assertRaises(ValidationError):
            self.api.workbench_garment_binding_apply(self.gid, self.rows[:1], preview['digest'], request)
        self.assertEqual(self.api.workbench_garments({'bindingShopId': second})['rows'][0]['binding_count'], 3)
        self.assertEqual(self.api.workbench_garments({'bindingShopId': second, 'bindingItemId': 'MLM11'})['total'], 0)
        row, = [r for r in listing() if r['item_id'] == 'MLM12']
        undo = row['id'], row['rev'], key()
        res = self.api.workbench_garment_binding_unbind(*undo)
        self.assertEqual(self.api.workbench_garment_binding_unbind(*undo), res)
        self.assertEqual(active(), expected - {(first, 'MLM12', 'blue')})
        self.assertEqual(self.api.workbench_garment_binding_apply(*args), receipt)
        self.assertEqual(self.api.workbench_garments({'bindingItemId': 'MLM12'})['total'], 0)
        lookup = self.api._patrol_binding(target(self.shops[0], 'MLM12'))
        self.assertFalse(lookup['binding'])
        self.assertEqual(lookup['excluded_garment_ids'], [self.gid])
        self.bind(self.rows[1:2])
        self.assertFalse(self.api._patrol_binding(target(self.shops[0], 'MLM12'))['excluded_garment_ids'])

    def test_apply_and_unbind_share_keys(self):
        apply_key, unbind_key = key(), key()
        rows = self.rows[:1]
        digest = self.api.workbench_garment_binding_preview(self.gid, rows)['digest']
        apply = self.api.workbench_garment_binding_apply
        unbind = self.api.workbench_garment_binding_unbind
        receipt = apply(self.gid, rows, digest, apply_key)
        binding, = receipt['binding_ids']
        with self.assertRaises(ValidationError):
            unbind(binding, 1, apply_key)
        removal = unbind(binding, 1, unbind_key)
        with self.assertRaises(ValidationError):
            apply(self.gid, rows, digest, unbind_key)
        self.assertEqual(receipt, apply(self.gid, rows, digest, apply_key))
        self.assertEqual(removal, unbind(binding, 1, unbind_key))

    def test_single_group_preview_expires_after_unbind(self):
        row = self.rows[0]
        raw = dict(shop_id=row['shop_id'], item_id=row['item_id'])
        preview = self.api.workbench_garment_binding_preview(self.gid, [raw])
        self.assertEqual(preview['rows'][0]['variant_key'], row['variant_key'])
        apply = self.api.workbench_garment_binding_apply
        receipt = apply(self.gid, [row], preview['digest'], key())
        self.api.workbench_garment_binding_unbind(receipt['binding_ids'][0], 1, key())
        with self.assertRaises(ValidationError):
            apply(self.gid, [row], preview['digest'], key())

    def test_multi_group_and_anchor(self):
        row = self.rows[0]
        groups = self.targets[row['shop_id'], row['item_id']]
        groups.append(dict(target=target(self.shops[0], 'MLM11', 'pink'), reason='', sku_qty={}))
        preview = self.api.workbench_garment_binding_preview
        result = preview(self.gid, [dict(shop_id=row['shop_id'], item_id=row['item_id'])])
        self.assertFalse(result['can_apply'])
        self.assertEqual(len(result['rows'][0]['variants']), 2)
        pink = dict(row, variant_key='pink')
        self.assertTrue(preview(self.gid, [pink])['rows'][0]['needs_anchor'])
        self.assertFalse(preview(self.gid, [dict(pink, anchor_line_id=9999999)])['can_apply'])
        selected = dict(pink, anchor_line_id=self.version.line_ids[0].id)
        digest = preview(self.gid, [selected])['digest']
        groups[1]['target']['picture_ids'] = ['changed']
        with self.assertRaises(ValidationError):
            self.api.workbench_garment_binding_apply(self.gid, [selected], digest, key())
        self.bind([selected])
        binding = self.api._patrol_binding(groups[1]['target'])['binding']
        self.assertEqual(binding.anchor_digest, self.version.line_ids[0].digest)
        self.assertFalse(self.api._patrol_binding(groups[0]['target'])['binding'])

    def test_duplicate_and_unverified_rows_block_whole_batch(self):
        preview = self.api.workbench_garment_binding_preview
        repeated = preview(self.gid, self.rows + self.rows[:1])
        self.assertTrue(repeated['rows'][-1]['duplicate'])
        self.assertFalse(repeated['can_apply'])
        self.targets[self.shops[1].id, 'MLM13'][0]['reason'] = 'cross_site'
        mixed = preview(self.gid, self.rows)
        self.assertFalse(mixed['can_apply'])
        self.assertTrue(mixed['rows'][-1]['reason'])
        with self.assertRaises(ValidationError):
            self.api.workbench_garment_binding_apply(self.gid, self.rows, mixed['digest'], key())
        self.assertFalse(self.api.workbench_garment_binding_list(self.gid)['total'])

    def test_unverified_listing_is_redacted(self):
        group, = self.targets[self.shops[0].id, 'MLM11']
        group['reason'] = 'ownership_unverified'
        row, = self.api.workbench_garment_binding_preview(self.gid, self.rows[:1])['rows']
        self.assertTrue(row['reason'])
        self.assertFalse(row['title'])
        self.assertNotIn('example.invalid', str(row))

    def test_explicit_replacement(self):
        self.identity = dict(self.identity, color_key='id:8')
        with patch.object(optimization, '_image_mode', return_value='database'):
            other = self.collect([5]).garment_id
        self.bind(self.rows[:1])
        preview = self.api.workbench_garment_binding_preview(other.id, self.rows[:1])
        self.assertFalse(preview['can_apply'])
        old = preview['rows'][0]['conflict']
        row = dict(self.rows[0], replace_id=old['id'], replace_rev=old['rev'])
        self.bind([row], other.id)
        self.assertFalse(self.api.workbench_garment_binding_list(self.gid)['total'])
        with self.assertRaises(ValidationError):
            self.api.workbench_garment_binding_unbind(old['id'], old['rev'], key())
        lookup = self.api._patrol_binding(target(self.shops[0], 'MLM11'))
        self.assertEqual(lookup['binding'].garment_id.id, other.id)
        self.assertEqual(lookup['excluded_garment_ids'], [self.gid])
        self.assertFalse(self.api.workbench_garment_binding_preview(other.id, [row])['can_apply'])

    def test_permissions_and_seller_change(self):
        binding_id, = self.bind(self.rows[:1])['binding_ids']
        binding = self.env[PREFIX + 'garment.binding'].browse(binding_id)
        with self.assertRaises(AccessError):
            binding.write({'state': 'unbound'})
        with self.assertRaises(AccessError):
            binding.create({})
        with self.assertRaises(AccessError):
            binding.with_user(self.editor).read(['item_id'])
        with self.assertRaises(AccessError):
            self.ui.with_user(self.reader).workbench_garment_binding_unbind(binding_id, 1, key())
        self.assertEqual(self.ui.with_user(self.reader).workbench_garments({})['rows'][0]['binding_count'], 0)
        with self.assertRaises(ValidationError):
            self.api.workbench_garment_binding_preview(self.gid, [dict(self.rows[0], seller_id='123')])
        foreign = self.shops.create(dict(store(125), company_id=self.other.id))
        with self.assertRaises(AccessError):
            self.api.workbench_garment_binding_preview(self.gid, [dict(self.rows[0], shop_id=foreign.id)])
        self.shops[0].write({'seller_id': '789'})
        self.assertFalse(self.api.workbench_garment_binding_list(self.gid)['total'])
        with self.assertRaises(AccessError):
            self.api.workbench_garment_binding_unbind(binding_id, 1, key())
        self.assertTrue(self.api._patrol_binding(target(self.shops[0], 'MLM11'))['reason'])


@tagged('post_install', '-at_install')
class TestGarmentBindingRace(GarmentCase):
    def setUp(self):
        super().setUp()
        if self.env.cr.dbname != 'odoo_opt_test':
            self.skipTest('Requires disposable cluster')
        db = sql_db.db_connect(self.env.cr.dbname)
        self.targets = {}
        self.enterContext(patch.object(type(self.ui), '_patrol_targets', side_effect=lambda s, i: self.targets[s, i]))
        fixtures = []
        with db.cursor() as cr:
            cr.execute("SET LOCAL lock_timeout='5s'")
            env = api.Environment(cr, SUPERUSER_ID, {})
            shop = env['meli.independent.store'].create(store(987))
            for item in ('MLM21', 'MLM22'):
                self.targets[shop.id, item] = [dict(target=target(shop, item), reason='', sku_qty={})]
            for i in (1, 2):
                identity = dict(self.identity, item_key=f'concurrent-{i}')
                garment = env[PREFIX + 'case']._garment_create(identity, dict(
                    color_name='Blue', url='https://example.invalid/product'))
                case = garment.upload_case_id
                version = env[PREFIX + 'garment.version']._append(dict(
                    garment_id=garment.id, operation='upload', actor_id=SUPERUSER_ID))
                garment._set(dict(current_version_id=version.id))
                line = env[PREFIX + 'garment.line']._append(dict(
                    self.manual(garment, i, 1), uploader_id=SUPERUSER_ID, version_id=version.id, position=1))
                fixtures.append((garment.id, line.id, case.id, case.batch_id.id))
            cr.commit()
        self.addCleanup(self.cleanup_race, db, shop.id, fixtures)
        self.db, self.shop_id, self.fixtures = db, shop.id, fixtures
        # The committed fixtures have no COS tables or BFF roles. Both gates
        # are exercised separately by the editor and permission tests above.
        self.enterContext(patch.object(type(self.ui), '_garment_access'))
        self.enterContext(patch.object(type(self.ui), '_screen_shop'))

    def prepare(self, ui, index, item, request):
        gid, anchor = self.fixtures[index][:2]
        rows = [dict(shop_id=self.shop_id, item_id=item, variant_key='blue', anchor_line_id=anchor)]
        digest = ui.workbench_garment_binding_preview(gid, rows)['digest']
        return lambda: ui.workbench_garment_binding_apply(gid, rows, digest, request)

    @mute_logger('odoo.sql_db')
    def race(self, operations):
        barrier = Barrier(2)

        def submit(ui, operation):
            cr = ui.env.cr
            cr.execute("SET LOCAL lock_timeout='5s'")
            cr.execute('SELECT 1')
            barrier.wait(timeout=5)
            try:
                result = operation()
                cr.commit()
                return result
            except ConcurrencyError:
                cr.rollback()

        with self.db.cursor() as first, self.db.cursor() as second:
            writers = [api.Environment(cr, SUPERUSER_ID, {})[PREFIX + 'case'] for cr in (first, second)]
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(submit, writers, operations(*writers)))
        self.assertEqual(results.count(None), 1)
        return next(filter(None, results))

    def test_concurrent_targets(self):
        self.race(lambda a, b: [self.prepare(a, 0, 'MLM21', key()), self.prepare(b, 1, 'MLM21', key())])
        with self.db.cursor() as cr:
            bindings = api.Environment(cr, SUPERUSER_ID, {})[PREFIX + 'garment.binding']
            self.assertEqual(bindings.search_count([('shop_id', '=', self.shop_id), ('state', '=', 'active')]), 1)

    def test_shared_key_across_concurrent_apply_and_unbind(self):
        with self.db.cursor() as cr:
            ui = api.Environment(cr, SUPERUSER_ID, {})[PREFIX + 'case']
            binding, = self.prepare(ui, 0, 'MLM21', key())()['binding_ids']
            cr.commit()
        request = key()
        winner = self.race(lambda a, b: [self.prepare(a, 1, 'MLM22', request),
                                         lambda: b.workbench_garment_binding_unbind(binding, 1, request)])
        with self.db.cursor() as cr:
            bindings = api.Environment(cr, SUPERUSER_ID, {})[PREFIX + 'garment.binding']
            claimed = bindings.search([('shop_id', '=', self.shop_id), ('request_key', '=', request)])
            self.assertEqual(claimed.response, winner)
            self.assertEqual(claimed.operation, 'apply' if 'binding_ids' in winner else 'unbind')
            active = bindings.search([('shop_id', '=', self.shop_id), ('state', '=', 'active')])
            expected = {'MLM21', 'MLM22'} if 'binding_ids' in winner else set()
            self.assertEqual(set(active.mapped('item_id')), expected)

    @staticmethod
    def cleanup_race(db, shop_id, fixtures):
        with db.cursor() as cr:
            cr.execute('DELETE FROM meli_optimization_garment_binding WHERE shop_id=%s', [shop_id])
            cr.execute('DELETE FROM meli_independent_store WHERE id=%s', [shop_id])
            for gid, line, case, batch in fixtures:
                cr.execute('DELETE FROM meli_optimization_garment_line WHERE id=%s', [line])
                cr.execute('UPDATE meli_optimization_garment SET current_version_id=NULL WHERE id=%s', [gid])
                cr.execute('DELETE FROM meli_optimization_garment_version WHERE garment_id=%s', [gid])
                cr.execute('DELETE FROM meli_optimization_garment WHERE id=%s', [gid])
                cr.execute('DELETE FROM meli_optimization_artifact WHERE case_id=%s', [case])
                cr.execute('DELETE FROM meli_optimization_case WHERE id=%s', [case])
                cr.execute('DELETE FROM meli_optimization_batch WHERE id=%s', [batch])
            cr.commit()
