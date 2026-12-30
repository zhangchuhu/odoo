from unittest.mock import patch
from datetime import datetime, timezone
from odoo.tests import TransactionCase, tagged
from odoo.exceptions import AccessError, ValidationError


def paid_group(ids, items, seller=9):
    return dict(config={'items': [dict(id=item) for item in items]},
                orders=[dict(id=i, seller={'id': seller}, items=None) for i in ids])


def seven_day_orders(case):
    def fetch(path, query=()):
        if path == '/marketplace/orders/search':
            params = dict(query)
            offset = int(params.pop('offset'))
            case.assertEqual(params, {
                'seller.id': '9', 'site': 'MLM', 'order.status': 'paid', 'sort': 'date_asc', 'limit': '50',
                'date_created.from': '2026-12-18T15:00:00.000Z', 'date_created.to': '2026-12-25T14:59:59.999Z',
            })
            pages = {0: [paid_group([11], ['MLM1', 'MLM1', 'MLM2']), paid_group([12, 13], ['MLM3', 'MLM4'])],
                     2: [paid_group([14, 15], ['MLM1', 'MLM2'])]}
            return dict(paging=dict(limit=50, offset=offset, total=3), results=pages[offset])
        case.assertIn(path, ['/marketplace/orders/14', '/marketplace/orders/15'])
        oid = path.split('/')[-1]
        item = {'14': 'MLM1', '15': 'MLM2'}[oid]
        return dict(id=oid, context=dict(site='MLM'), seller=dict(id=9), status='paid',
                    date_created='2026-12-18T09:00:00-06:00',
                    order_items=[dict(item=dict(id=item), quantity=5)] * 2)

    return datetime(2026, 12, 25, 15, tzinfo=timezone.utc), fetch


@tagged('post_install', '-at_install')
class ScreeningCase(TransactionCase):
    def test_local_screening_read_only_results_and_dispatch(self):
        from datetime import timedelta
        import io
        import json
        import os
        from odoo import fields
        from odoo.addons.meli_platform_adapter import transport

        stores = self.env['meli.independent.store'].sudo()
        if 'token_version' not in stores._fields:
            self.skipTest('Local store screening requires meli_token_sync')
        self.registry_enter_test_mode()
        self.enterContext(patch.dict(os.environ, MELI_MX_CLIENT_ID='123', MELI_MX_ENABLED='1',
                                    MELI_NODE_ROLE='replica', MELI_MX_READ_ENABLED='1',
                                    MELI_MX_PROXY_URL='http://10.88.0.1:3128'))
        for key in ('store_scope_v2', 'bulk_screening'):
            self.env['ir.config_parameter'].sudo().set_param('meli_optimization.' + key, '1')
        shop = stores.create(dict(name='Local', account_type='local', seller_id='17', state='connected',
                                  access_token='synthetic', expires_at=fields.Datetime.now()+timedelta(hours=3),
                                  token_verified_at=fields.Datetime.now(), token_role='replica', token_enabled=True,
                                  token_remote_id=501, token_status='healthy', token_version=1))
        shop.write({'token_binding': shop._identity()})
        self.env.flush_all()
        os.environ['MELI_MX_PILOT_STORE_IDS'] = str(shop.id)
        with self.assertRaises(AccessError):
            self.ui._screen_run_token(shop)
        with self.assertRaises(AccessError):
            self.ui._screen_shop(shop.id)
        with self.assertRaises(ValidationError):
            self.ui.screening_preview(shop.id, 'reject-units', self.criteria)
        criteria = dict(site_id='MLM', stock_min=16, orders_max=4)
        preview = self.ui.screening_preview(shop.id, 'local-screen', criteria)
        self.assertEqual(preview, self.ui.screening_preview(shop.id, 'local-screen', criteria))
        self.assertEqual(preview['seller_id'], '17')
        created = (datetime.now(timezone.utc)-timedelta(hours=1)).isoformat()
        products = {'MLM1': 16, 'MLM2': 15, 'MLM3': None, 'MLM4': 16}

        def read(method, path, *, token, query, route, **kwargs):
            self.assertEqual((method, token, route.code), ('GET', 'synthetic', 'mx_01'))
            if path == '/users/me':
                raw = dict(id=17, site_id='MLM')
            elif path == '/users/17/items/search':
                raw = dict(seller_id='17', paging=dict(total=4, offset=0, limit=50), results=list(products))
            elif path.startswith('/items/'):
                item = path.split('/')[-1]
                raw = dict(id=item, seller_id=17, title='Shirt', site_id='MLM',
                           variations=[], available_quantity=products[item])
            elif path == '/orders/search':
                orders = [dict(id=i, status='paid', date_created=created, seller={'id': 17},
                               buyer={'email': 'private'},
                               order_items=[dict(item={'id': 'MLM1' if i <= 4 else 'MLM4'}, quantity=2)] * 2)
                          for i in range(1, 10)]
                raw = dict(paging=dict(total=9, offset=0, limit=50), results=orders)
            else:
                self.fail('Unexpected platform request')
            return transport.PlatformResponse(200, [], io.BytesIO(json.dumps(raw).encode()))

        with patch.object(transport, 'send', side_effect=read):
            for _ in range(20):
                outcome = self.ui.screening_execute(preview['id'], preview['digest'])
                if outcome.get('job_state') != 'running':
                    break
                checkpoint = self.env['meli.optimization.screening'].browse(preview['id']).sudo().private_checkpoint
                self.assertNotIn('private', str(checkpoint))
            self.assertFalse(outcome.get('job_state'), outcome)
            self.assertEqual(outcome['case_ids'], [])
            self.assertEqual(outcome['matched'], 1)
            self.assertEqual(outcome['items'], [dict(item_id='MLM1', stock=16, order_count=4, sales_units=16)])
            self.assertEqual(outcome, self.ui.screening_execute(preview['id'], preview['digest']))
            summary = next(r for r in self.ui.screening_history() if r['id'] == preview['id'])
            self.assertNotIn('items', summary['outcome'])
            self.assertEqual(outcome['unknown'], [dict(item_id='MLM3', reason='listing_stock_unknown')])
            screen = self.ui.workbench_screening_results(outcome['batch_id'])
            self.assertEqual(screen['counts']['existing'], 0)
            row, = screen['rows']
            self.assertEqual((row['item_id'], row['stock'], row['order_count'], row['sales_units']),
                             ('MLM1', 16, 4, 16))
            self.assertFalse(row['case_id'])
            self.assertEqual(self.ui.workbench_sync_orders7d(outcome['batch_id'], shop.id, ['MLM1']), 1)
            self.assertEqual(self.ui.workbench_screening_results(outcome['batch_id'])['rows'][0]['orders_7d']['count'], 4)
            with self.assertRaises(AccessError):
                self.ui.create(dict(shop_id=shop.id, batch_id=outcome['batch_id'], name='Unsupported'))
            # Simulate a pre-existing case. Even privileged callers must not
            # reach title or image publication on an unadapted local shop.
            stale = self.ui.sudo().create(dict(batch_id=outcome['batch_id'], name='Stale'))
            stale._set({'shop_id': shop.id})
            with patch.object(transport, 'send') as forbidden:
                for publish in (stale.workbench_title_publish_start, stale.workbench_image_publish_start):
                    with self.assertRaises(AccessError):
                        publish(stale.id, 1, 'digest', 'preview')
                forbidden.assert_not_called()
            filters = dict(stock_op='gt', stock_value=15, orders_op='lt', orders_value=5, window='rolling_168h')
            run = self.ui.workbench_screen_run_preview([shop.id], 'local-bulk', filters)
            self.assertEqual(run['criteria']['orders_max'], 4)
            self.ui.workbench_screen_run_confirm(run['run_id'], run['digest'])
            worker = self.ui.sudo()
            for _ in range(20):
                progress = worker._advance_screen_line(*worker._claim_screen_line(fields.Datetime.now()))
                if progress['state'] != 'running':
                    break
            self.assertEqual(progress['state'], 'succeeded')
            status = self.ui.workbench_screen_run_status(run['run_id'])
            self.assertEqual(status['totals']['matched'], 1)
            self.assertEqual(status['totals']['created'], 0)

    def test_result_list_reuses_exact_variant_and_freezes_each_observation(self):
        criteria = dict(site_id='MLM', timezone='America/Mexico_City', stock_min=36)
        products, _, source = self.collected()
        groups = [
            dict(key='pink', label='Pink', variant_ids=['11'], site_variant_ids=['101'], stock=36,
                 picture_ids=['p1'], picture_urls=['https://http2.mlstatic.com/a.jpg'], sizes=['S']),
            dict(key='black', label='Black', variant_ids=['12'], site_variant_ids=['102'], stock=41,
                 picture_ids=['p2'], picture_urls=['https://http2.mlstatic.com/b.jpg'], sizes=['S']),
            dict(key='blue', label='Blue', variant_ids=['13'], site_variant_ids=['103'], stock=35,
                 picture_ids=['p3'], picture_urls=['https://http2.mlstatic.com/c.jpg'], sizes=['S']),
        ]
        products[0].update(available_quantity=112,
                           variations=[{'id': 101, 'available_quantity': 36}, {'id': 102, 'available_quantity': 41},
                                       {'id': 103, 'available_quantity': 35}],
                           _verified_parent_id='CBT1', _verified_variant_groups=groups)
        source.update(orders_complete=False, variant_groups_checked=True)
        first, second = [self.ui.screening_preview(self.shop.id, key, criteria)
                         for key in ('first-list', 'second-list')]
        with patch.object(type(self.ui), '_screen_collect', return_value=(products, [], source)):
            one = self.ui.screening_execute(first['id'], first['digest'])
            groups[0]['stock'] = 45
            groups[1]['variant_ids'] = ['12', '14']
            two = self.ui.screening_execute(second['id'], second['digest'])
            self.assertEqual(two, self.ui.screening_execute(second['id'], second['digest']))
        self.assertEqual(one['matched'], 2)
        self.assertEqual(two['matched'], 0)
        self.assertEqual(two['unknown'], [])
        now = datetime.now()
        self.env['meli.optimization.product.price']._observe(
            self.shop, 'MLM1', 'listing', now, {'amount': 399.5, 'mxn': 399.5})
        for day in self.ui._list_window(self.shop)[1]:
            self.ui._save_list_metric(self.shop, 'MLM1', 'listing', 'orders', day, {'units': 0}, now)
        a = self.ui.workbench_screening_results(one['batch_id'])
        b = self.ui.workbench_screening_results(two['batch_id'], query='mlm1', disposition='existing')
        self.assertEqual(b['rows'][0]['first_image']['url'], 'https://http2.mlstatic.com/a.jpg')
        self.assertEqual(b['rows'][0]['listing_price']['mxn'], 399.5)
        self.assertEqual(b['rows'][0]['orders_7d'], {})  # Daily sales are unrelated.
        sync = self.ui.workbench_sync_orders7d
        args = (two['batch_id'], self.shop.id)
        with patch('odoo.addons.meli_optimization.models.effect_sources._get') as get:
            get.return_value = {'paging': {'total': 0, 'limit': 50}, 'results': []}
            self.assertEqual(sync(*args, ['MLM1']), 1)
            synced = self.ui.workbench_screening_results(two['batch_id'])
            self.assertEqual([r['orders_7d']['count'] for r in synced['rows']], [0, 0])
            get.return_value = {'paging': {'total': 1, 'limit': 50, 'offset': 0}, 'results': [{
                'config': {'items': [{'id': 'MLM1'}, {'id': 'MLM1'}]},
                'orders': [{'id': i, 'seller': {'id': 9}, 'items': None} for i in (12, 13)]}]}
            self.assertEqual(sync(*args, ['MLM1', 'MLM1']), 1)
            self.assertEqual(get.call_count, 2)
            self.assertEqual(get.call_args.args[1], '/marketplace/orders/search')
            params = dict(get.call_args.args[2])
            self.assertEqual((params['seller.id'], params['site'], params['order.status']), ('9', 'MLM', 'paid'))
            get.return_value = {'paging': {'total': 1, 'limit': 50}, 'results': []}
            with self.assertRaises(ValidationError):
                sync(*args, ['MLM1'])
            for invalid in ({'MLM1': 39}, [], ['MLM1', 'MLM99'], ['MLB1'], [False], ['MLM1'] * 21):
                with self.assertRaises(ValidationError):
                    sync(*args, invalid)
            with self.assertRaises(AccessError):
                sync(two['batch_id'], self.shop.id + 1, ['MLM1'])
            self.assertEqual(get.call_count, 3)
        refreshed = self.ui.workbench_screening_results(one['batch_id'])
        self.assertEqual([r['orders_7d']['count'] for r in refreshed['rows']], [2, 2])
        self.assertEqual([r['stock'] for r in refreshed['rows']], [36, 41])
        self.assertFalse(b['rows'][1]['first_image'])
        self.assertEqual(b['rows'][1]['orders_7d'], {})
        self.assertEqual(a['counts']['matched'], 2)
        self.assertEqual(b['counts']['existing'], 2)
        self.assertEqual(b['counts']['unresolved'], 1)
        for choice, expected in [('exact','existing'), ('unresolved','unresolved')]:
            filtered = self.ui.workbench_screening_results(two['batch_id'], disposition=choice)
            self.assertEqual([line['disposition'] for line in filtered['rows']], [expected])
        self.assertEqual(len(b['rows']), 2)
        self.assertFalse(b['rows'][1]['case_id'])
        self.assertEqual(b['rows'][0]['case_id'], one['case_ids'][0])
        self.assertEqual(b['rows'][0]['stock'], 45)
        self.assertEqual(a['rows'][0]['stock'], 36)
        original = self.ui.browse(one['case_ids'][0])
        self.assertEqual(original.batch_id.id, one['batch_id'])
        self.assertFalse(self.ui.bestseller_batch_details(two['batch_id'])['items'])

    def test_seven_day_search_resolves_only_ambiguous_target_orders(self):
        from ..models.effect_sources import listing_order_counts, SourceIssue
        end, fetch = seven_day_orders(self)
        with patch('odoo.addons.meli_optimization.models.effect_sources._get',
                   side_effect=lambda shop, *args: fetch(*args)) as get:
            counts = listing_order_counts(self.shop, ['MLM1', 'MLM2', 'MLM5'], end)
            self.assertEqual(counts, {'MLM1': 2, 'MLM2': 2, 'MLM5': 0})
            self.assertEqual(get.call_count, 4)
        for rows in ([paid_group([11], ['MLB1'])], [paid_group([11, 11], ['MLM1'])],
                     [dict(config=dict(items=[dict(id='MLM1')]), orders=[dict(id=11, seller=dict(id=8))])]):
            with patch('odoo.addons.meli_optimization.models.effect_sources._get',
                       return_value=dict(paging=dict(limit=50, total=1), results=rows)):
                with self.assertRaises(SourceIssue):
                    listing_order_counts(self.shop, ['MLM1'], end)

    def test_screening_page_query_budget_and_mismatch(self):
        preview = self.preview()
        items, orders, source = self.collected()
        products = [dict(items[0], id=f'MLM{i:03d}') for i in range(21)]
        with patch.object(type(self.ui), '_screen_collect', return_value=(products, orders, source)):
            result = self.ui.screening_execute(preview['id'], preview['digest'])
        batch = result['batch_id']
        load = self.ui.workbench_screening_results
        rows = load(batch)['rows']
        self.assertEqual(len(rows), 20)
        first, second = rows[:2]
        for row in (first, second):
            self.env['meli.optimization.product.price']._observe(
                self.shop, row['item_id'], 'listing', datetime.now(), {'amount': 19})
        case = self.ui.browse(first['case_id'])
        payload = dict(self.ui._wb_snapshot(case).payload, variant_scope={'variant_ids': ['changed']},
                       thumbnail='https://example.org/other.png')
        self.env['meli.optimization.snapshot'].create({'case_id': case.id, 'payload': payload})
        self.env['meli.optimization.snapshot'].create({
            'case_id': second['case_id'], 'payload': dict(payload, item_id='MLM999', id='MLM999')})
        costs = []
        for query, expected in [(first['item_id'].lower(), 1), ('', 20)]:
            self.env.invalidate_all()
            start = self.env.cr.sql_log_count
            page = load(batch, query=query, disposition='created')
            costs.append(self.env.cr.sql_log_count - start)
            self.assertEqual(len(page['rows']), expected)
            changed = page['rows'][0]
            self.assertEqual(changed['listing_price']['amount'], 19)
            self.assertFalse(changed['first_image'])
            self.assertEqual(changed['orders_7d'], {})
            self.assertEqual(changed['stock'], 20)
        self.assertEqual(page['rows'][1]['listing_price'], {})
        self.assertEqual(len(load(batch, page=1)['rows']), 1)
        self.assertEqual(load(batch, disposition='existing')['rows'], [])
        self.assertLessEqual(max(costs), 30, costs)
        self.assertLessEqual(max(costs) - min(costs), 3, costs)

    def test_same_screening_case_matches_each_line_separately(self):
        from ..models.screening import result_line
        preview = self.preview()
        with patch.object(type(self.ui), '_screen_collect', self.collected):
            result = self.ui.screening_execute(preview['id'], preview['digest'])
        screen = self.env['meli.optimization.screening'].browse(preview['id'])
        screen._save_result_list([result_line('MLM1', {'label': 'Other', 'variant_ids': ['x']},
                                             8, 'existing', result['case_ids'][0])], 'saved')
        first, other = self.ui.workbench_screening_results(result['batch_id'])['rows']
        self.assertEqual(first['case_id'], other['case_id'])
        self.assertEqual(first['orders_7d'], {})
        self.assertEqual(other['orders_7d'], {})
        self.assertEqual(other['stock'], 8)

    def test_screening_skips_malformed_legacy_item(self):
        preview = self.preview()
        with patch.object(type(self.ui), '_screen_collect', self.collected):
            result = self.ui.screening_execute(preview['id'], preview['digest'])
        for item in (['MLM1'], {'id': 'MLM1'}):
            self.env['meli.optimization.snapshot'].create({
                'case_id': result['case_ids'][0], 'payload': {'item_id': item}})
            row = self.ui.workbench_screening_results(result['batch_id'])['rows'][0]
            self.assertEqual(row['item_id'], 'MLM1')
            self.assertFalse(row['first_image'])
            self.assertEqual(row['orders_7d'], {})
            self.assertEqual(row['listing_price'], {})

    def test_legacy_result_list_backfill_preserves_missing_evidence_and_is_idempotent(self):
        preview = self.preview()
        with patch.object(type(self.ui), '_screen_collect', self.collected):
            result = self.ui.screening_execute(preview['id'], preview['digest'])
        screen = self.env['meli.optimization.screening'].browse(preview['id'])
        self.env.cr.execute('DELETE FROM meli_optimization_screening_line WHERE screening_id=%s', [screen.id])
        self.env.invalidate_all()
        screen._set({'result_list_state': False, 'outcome': dict(result, unknown=[
            {'item_id': 'MLM2', 'reason': 'variant_already_exists', 'detail': 'Pink'},
            {'item_id': 'MLM3', 'reason': 'variant_identity_unverified', 'detail': 'No evidence'},
        ])})
        count = self.ui.search_count([])
        model = self.env['meli.optimization.case'].sudo()
        dry = model._backfill_screening_results(result['batch_id'])
        self.assertEqual(dry['matched'], 2)
        self.assertFalse(self.ui.workbench_screening_results(result['batch_id'])['available'])
        model._backfill_screening_results(result['batch_id'], apply=True)
        model._backfill_screening_results(result['batch_id'], apply=True)
        data = self.ui.workbench_screening_results(result['batch_id'])
        self.assertEqual(data['counts'], dict(matched=2, created=1, existing=1, unresolved=1, diagnostics=1))
        self.assertEqual(data['rows'][0]['stock'], 20)
        self.assertIsNone(data['rows'][1]['stock'])
        self.assertFalse(data['rows'][1]['case_id'])
        self.assertEqual(self.ui.search_count([]), count)

    def test_result_list_respects_company_scope_and_keeps_manual_batches(self):
        manual = self.env['meli.optimization.batch'].create({'name': 'Manual batch'})
        self.assertFalse(self.ui.workbench_screening_results(manual.id))
        preview = self.preview()
        with patch.object(type(self.ui), '_screen_collect', self.collected):
            result = self.ui.screening_execute(preview['id'], preview['digest'])
        with self.assertRaises(AccessError):
            self.ui._backfill_screening_results(result['batch_id'], apply=True)
        worker = self.env['res.users'].create({
            'name': 'Screening workbench reader', 'login': 'screening-workbench-reader',
            'group_ids': [(6, 0, [self.env.ref('meli_optimization.group_worker').id])],
        })
        reader = self.ui.with_user(worker)
        overview = reader.workbench_overview(batch_id=result['batch_id'])
        self.assertEqual(overview['total'], 1)
        self.assertNotIn(result['batch_id'], overview['screening_batch_ids'])
        other = self.env['res.company'].create({'name': 'Other screening company'})
        self.ui.env.user.sudo().write({'company_ids': [(4, other.id)]})
        with self.assertRaises(AccessError):
            self.ui.with_company(other).workbench_screening_results(result['batch_id'])

    def test_inventory_only_applies_threshold_to_each_variant_group(self):
        criteria = dict(site_id='MLM', timezone='America/Mexico_City', stock_min=51)
        preview = self.ui.screening_preview(self.shop.id, 'stock-only', criteria)
        products, _, source = self.collected()
        products[0].update(
            variations=[{'id': 101, 'available_quantity': 51}, {'id': 102, 'available_quantity': 50}],
            _verified_parent_id='CBT1',
            _verified_variant_groups=[
                dict(key='v', label='Violeta', variant_ids=['11'], site_variant_ids=['101'], stock=51,
                     picture_ids=['p1'], picture_urls=['https://http2.mlstatic.com/a.jpg'], sizes=['S']),
                dict(key='g', label='Gray', variant_ids=['12'], site_variant_ids=['102'], stock=50,
                     picture_ids=['p2'], picture_urls=['https://http2.mlstatic.com/b.jpg'], sizes=['S']),
            ])
        source.update(orders_complete=False, variant_groups_checked=True)
        with patch.object(type(self.ui), '_screen_collect', return_value=(products, [], source)):
            result = self.ui.screening_execute(preview['id'], preview['digest'])
            self.assertEqual(self.ui.screening_execute(preview['id'], preview['digest']), result)
        self.assertEqual(len(result['case_ids']), 1)
        case = self.ui.browse(result['case_ids'][0])
        snapshot = self.ui._wb_snapshot(case).payload
        self.assertEqual(snapshot['variant_scope']['label'], 'Violeta')
        self.assertEqual(snapshot['available_quantity'], 51)
        self.assertNotIn('sales_units', snapshot)
        self.assertEqual(case.batch_id.id, result['batch_id'])

    def test_screening_applies_inventory_threshold_to_each_variant_group(self):
        preview=self.preview()
        products,orders,source=self.collected()
        products[0]['variations']=[{'id':101,'available_quantity':3},{'id':102,'available_quantity':17}]
        products[0]['_verified_parent_id']='CBT1'
        products[0]['_verified_variant_groups']=[
            {'key':'v','label':'Violeta','variant_ids':['11'],'site_variant_ids':['101'],'stock':3,'picture_ids':['p1'],'picture_urls':['https://http2.mlstatic.com/a.jpg'],'sizes':['S']},
            {'key':'g','label':'Gray','variant_ids':['12'],'site_variant_ids':['102'],'stock':17,'picture_ids':['p2'],'picture_urls':['https://http2.mlstatic.com/b.jpg'],'sizes':['S']}]
        source['variant_groups_checked']=True
        with patch.object(type(self.ui),'_screen_collect',return_value=(products,orders,source)):
            result=self.ui.screening_execute(preview['id'],preview['digest'])
        self.assertEqual(len(result['case_ids']),1)
        self.assertEqual(self.ui._wb_snapshot(self.ui.browse(result['case_ids'][0])).payload['variant_scope']['label'],'Gray')
    def test_screen_collection_joins_site_and_parent_variations_by_pictures(self):
        def v(i,c,p):return {'id':i,'attribute_combinations':[{'id':'COLOR','value_name':c},{'id':'SIZE','value_name':'S'}], 'picture_ids':[p],'available_quantity':10}
        item={'id':'MLM1','site_id':'MLM','seller_id':'9','title':'Test','cbt_item_id':'CBT1','tags':[],
              'variations':[v(101,'Violeta','p1'),v(102,'Gray','p2')]}
        parent={'id':'CBT1','site_id':'CBT','seller_id':'8','pictures':[{'id':'p1','secure_url':'https://http2.mlstatic.com/a.jpg'}, {'id':'p2','secure_url':'https://http2.mlstatic.com/b.jpg'}],
                'variations':[v(11,'Violeta','p1'),v(12,'Gray','p2')],
                'marketplace_items':[{'item_id':'MLM1','site_id':'MLM','user_id':'9','parent_id':'CBT1','parent_user_id':'8','logistic_type':self.shop.logistic_type}]}
        class Response:
            status=200
            def __init__(self,data):self.data=data
            def json(self):return self.data
            def close(self):pass
        values={'/users/me':{'id':'8'},'/marketplace/users/8':{'user_id':'8','marketplaces':[{'user_id':'9','site_id':'MLM','logistic_type':self.shop.logistic_type}]},'/marketplace/items/CBT1':parent}
        mod='odoo.addons.meli_optimization.models.screening'
        with patch.object(type(self.shop),'_token',return_value='fake'),patch(mod+'.transport.send',side_effect=lambda method,path,**kw:Response(values[path])),patch(mod+'.collect_shop',return_value=([item],[],{'orders_complete':True})):
            products,_,source=self.ui._screen_collect(self.shop,self.criteria)
        self.assertTrue(source['variant_groups_checked'])
        self.assertEqual([g['variant_ids'] for g in products[0]['_verified_variant_groups']],[['11'],['12']])
        self.assertEqual([g['site_variant_ids'] for g in products[0]['_verified_variant_groups']],[['101'],['102']])
    def test_screening_creates_separate_verified_variant_cases(self):
        preview=self.preview()
        products,orders,source=self.collected()
        products[0]['variations']=[{'id':101,'available_quantity':10},{'id':102,'available_quantity':10}]
        products[0]['_verified_parent_id']='CBT1'
        products[0]['_verified_variant_groups']=[
            {'key':'v','label':'Violeta','variant_ids':['11'],'site_variant_ids':['101'],'stock':10,'picture_ids':['p1'],'picture_urls':['https://http2.mlstatic.com/a.jpg'],'sizes':['S'],'attribute_signature':'a'},
            {'key':'g','label':'Gray','variant_ids':['12'],'site_variant_ids':['102'],'stock':10,'picture_ids':['p2'],'picture_urls':['https://http2.mlstatic.com/b.jpg'],'sizes':['S'],'attribute_signature':'b'}]
        source['variant_groups_checked']=True
        with patch.object(type(self.ui),'_screen_collect',return_value=(products,orders,source)):
            result=self.ui.screening_execute(preview['id'],preview['digest'])
        self.assertEqual(len(result['case_ids']),2)
        cases=self.ui.browse(result['case_ids'])
        snapshots=[self.ui._wb_snapshot(c).payload for c in cases]
        self.assertEqual([p['variant_scope']['label'] for p in snapshots],['Violeta','Gray'])
        self.assertEqual([p['variant_scope']['variant_ids'] for p in snapshots],[['11'],['12']])
        self.assertEqual([p['available_quantity'] for p in snapshots],[10,10])
        self.assertTrue(all(p['sales_scope']=='product' for p in snapshots))
    def test_variant_creation_is_scoped_and_prevents_overlap(self):
        from ..domain.variant_groups import traditional_groups, bind_site_variations
        def v(i,color,size,pic):
            return {'id':i,'attribute_combinations':[{'id':'COLOR','value_id':'','value_name':color},{'id':'SIZE','value_name':size}], 'picture_ids':[pic], 'available_quantity':2}
        parent={'pictures':[{'id':'p1','secure_url':'https://http2.mlstatic.com/a.jpg'},{'id':'p2','secure_url':'https://http2.mlstatic.com/b.jpg'}],
                'variations':[v(11,'Violeta','S','p1'),v(12,'Violeta','M','p1'),v(13,'Gray','S','p2')]}
        def product(shop,item):
            return {'item_id':item,'parent_id':'CBT1','site':'MLM','title':'Test','model':'traditional','groups':traditional_groups(parent)}
        with patch.object(type(self.ui),'_screen_shop',return_value=self.shop), patch.object(type(self.ui),'_variant_read_product',side_effect=product):
            p=self.ui.workbench_variant_preview(self.shop.id,'MLM1')
            created=self.ui.workbench_variant_create(self.shop.id,'MLM1',p['digest'],[g['key'] for g in p['item']['groups']])
            self.assertEqual(len(created),2)
            cases=self.ui.browse([x['case_id'] for x in created])
            scopes=[self.ui._wb_snapshot(c).payload['variant_scope'] for c in cases]
            self.assertEqual([s['picture_ids'] for s in scopes],[['p1'],['p2']])
            self.assertEqual([s['variant_ids'] for s in scopes],[['11','12'],['13']])
            again=self.ui.workbench_variant_preview(self.shop.id,'MLM1')
            self.assertTrue(all(not g['selectable'] and g['existing_id'] for g in again['item']['groups']))
            with self.assertRaises(ValidationError):self.ui.workbench_variant_create(self.shop.id,'MLM1',p['digest'],[p['item']['groups'][0]['key']])
            with self.assertRaises(ValidationError):self.ui.workbench_snapshot(cases[0].id,{'shop':'test','item_id':'MLM1','title':'overwrite'})
            with self.assertRaises(AccessError):self.env['meli.optimization.snapshot'].with_user(self.ui.env.user).create({'case_id':cases[0].id,'payload':self.ui._wb_snapshot(cases[0]).payload})
        with self.assertRaises(AccessError):
            self.ui.create({'name':'forged','batch_id':cases[0].batch_id.id,'variant_identity':'forged'})

    def test_variant_gallery_sync_only_downloads_selected_color(self):
        import base64
        from ..domain.variant_groups import traditional_groups, bind_site_variations
        def v(i,c,p):return {'id':i,'attribute_combinations':[{'id':'COLOR','value_name':c},{'id':'SIZE','value_name':'S'}],'picture_ids':[p],'available_quantity':1}
        pics=[{'id':'p1','secure_url':'https://http2.mlstatic.com/a.jpg'},{'id':'p2','secure_url':'https://http2.mlstatic.com/b.jpg'}]
        parent={'id':'CBT1','site_id':'CBT','seller_id':'8','pictures':pics,'variations':[v(11,'Violeta','p1'),v(12,'Gray','p2')],
                'marketplace_items':[{'item_id':'MLM1','site_id':'MLM','user_id':'9','logistic_type':self.shop.logistic_type,'parent_id':'CBT1','parent_user_id':'8'}]}
        site_vars=[v(101,'Violeta','p1'),v(102,'Gray','p2')]
        product=lambda shop,item:{'item_id':item,'parent_id':'CBT1','site':'MLM','title':'Test','model':'traditional','groups':bind_site_variations(traditional_groups(parent),site_vars)}
        with patch.object(type(self.ui),'_screen_shop',return_value=self.shop),patch.object(type(self.ui),'_variant_read_product',side_effect=product):
            preview=self.ui.workbench_variant_preview(self.shop.id,'MLM1')
            row=self.ui.workbench_variant_create(self.shop.id,'MLM1',preview['digest'],[preview['item']['groups'][0]['key']])[0]
        item={'id':'MLM1','site_id':'MLM','seller_id':'9','cbt_item_id':'CBT1','tags':[],'variations':site_vars,'pictures':list(pics)}
        values={'/users/me':{'id':'8'},'/marketplace/users/8':{'user_id':'8','marketplaces':[{'user_id':'9','site_id':'MLM','logistic_type':self.shop.logistic_type}]},'/marketplace/items/MLM1':item,'/marketplace/items/CBT1':parent}
        class Response:
            status=200
            def __init__(self,data):self.data=data
            def json(self):return self.data
            def close(self):pass
        raw=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC')
        mod='odoo.addons.meli_optimization.models.snapshot_gallery'
        with patch.object(type(self.ui),'_screen_shop',return_value=self.shop),patch.object(type(self.shop),'_token',return_value='fake'),patch(mod+'.transport.send',side_effect=lambda method,path,**kw:Response(values[path])),patch(mod+'.fetch',return_value=(raw,'image/png')) as download:
            result=self.ui.workbench_archive_snapshot_gallery(row['case_id'],row['revision'])
            unchanged=self.ui.workbench_archive_snapshot_gallery(row['case_id'],result['revision'])
            self.assertEqual(unchanged['snapshot']['id'],result['snapshot']['id'])
            item['pictures'].append({'id':'p3','secure_url':'https://http2.mlstatic.com/c.jpg'})
            site_vars[0]['picture_ids']=['p3']
            changed=self.ui.workbench_archive_snapshot_gallery(row['case_id'],result['revision'])
            self.assertNotEqual(changed['snapshot']['id'],result['snapshot']['id'])
            self.assertEqual(changed['snapshot']['payload']['variant_scope']['picture_ids'],['p1'])
            parent['variations'][0]['attribute_combinations'][0]['value_name']='Other color'
            with self.assertRaises(ValidationError):self.ui.workbench_archive_snapshot_gallery(row['case_id'],changed['revision'])
        self.assertEqual([c.args[0] for c in download.call_args_list],['https://http2.mlstatic.com/a.jpg','https://http2.mlstatic.com/a.jpg','https://http2.mlstatic.com/c.jpg'])
        self.assertEqual([x['id'] for x in result['snapshot']['payload']['pictures']],['p1'])
    def test_bestseller_import_rejects_invalid_batch(self):
        config = {'platform':'mercado-libre-mx','result_limit':5,'min_sold':100,'min_reviews':0,'min_rating':0}
        with self.assertRaises(ValidationError):
            self.ui.import_bestseller_batch(999999999, 'import-test', config)

    def test_bestseller_import_existing_image_is_idempotent(self):
        preview = self.preview()
        with patch.object(type(self.ui), '_screen_collect', self.collected):
            result = self.ui.screening_execute(preview['id'], preview['digest'])
        case = self.ui.browse(result['case_ids'][0])
        image = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        aid = self.ui.workbench_upload_garment(case.id, image, 'image/png')
        original = self.ui._wb_snapshot(case)
        payload = dict(original.payload, source_image_artifact_ids=[str(aid)])
        self.env['meli.optimization.snapshot'].with_user(self.ui.env.user).create({'case_id':case.id,'payload':payload})
        config = {'platform':'mercado-libre-mx','result_limit':5,'min_sold':100,'min_reviews':0,'min_rating':0}
        first = self.ui.import_bestseller_batch(result['batch_id'], 'import-test', config)
        self.assertEqual(first['job_state'],'completed')
        self.assertEqual(first['items'][0]['item_id'],'MLM1')
        self.assertEqual(first['items'][0]['status'],'success')
        again = self.ui.import_bestseller_batch(result['batch_id'], 'import-test', config)
        self.assertEqual(first, again)
        target = self.ui.workbench_detail(first['items'][0]['collection_id'])
        self.assertEqual(target['snapshot']['payload']['collection_config'], dict(
            config, strategy='card-home-v4', initial_query_count=3,
            max_expansion_queries=6, max_pages_per_query=1, sales_known_target=30, top_per_query=30, visual_limit=15))
        self.assertEqual(target['snapshot']['payload']['source_sku'],'MLM1')
        with self.assertRaises(ValidationError):
            self.ui.import_bestseller_batch(result['batch_id'], 'import-test', dict(config, min_sold=500))

    def test_bestseller_import_failed_item_explicit_retry_and_batch_details(self):
        preview = self.preview()
        with patch.object(type(self.ui), '_screen_collect', self.collected):
            result = self.ui.screening_execute(preview['id'], preview['digest'])
        case = self.ui.browse(result['case_ids'][0])
        config = {'platform':'mercado-libre-mx','result_limit':5,'min_sold':100,'min_reviews':0,'min_rating':0}
        details = self.ui.bestseller_batch_details(result['batch_id'])
        self.assertEqual(details['items'][0]['item_id'], 'MLM1')
        with patch.object(type(self.ui), '_bestseller_first_image', side_effect=ValidationError('test missing image')):
            failed = self.ui.import_bestseller_batch(result['batch_id'], 'retry-test', config)
        self.assertEqual(failed['job_state'], 'partial')
        self.assertEqual(failed['items'][0]['status'], 'failed')
        self.assertEqual(self.ui.import_bestseller_batch(result['batch_id'], 'retry-test', config), failed)
        image = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        aid = self.ui.workbench_upload_garment(case.id, image, 'image/png')
        original = self.ui._wb_snapshot(case)
        self.env['meli.optimization.snapshot'].with_user(self.ui.env.user).create({'case_id':case.id,'payload':dict(original.payload,source_image_artifact_ids=[str(aid)])})
        done = self.ui.import_bestseller_batch(result['batch_id'], 'retry-test', config, True)
        self.assertEqual(done['job_state'], 'completed')
        self.assertEqual(done['items'][0]['item_id'], 'MLM1')
        outsider = self.env['res.users'].create({'name':'Import outsider','login':'import-outsider'})
        with self.assertRaises(AccessError):
            self.ui.with_user(outsider).bestseller_batch_details(result['batch_id'])
        with self.assertRaises(AccessError):
            self.ui.with_user(outsider).import_bestseller_batch(result['batch_id'], 'unauthorized', config)
        with self.assertRaises(AccessError):
            self.ui.create({'name':'forged', 'batch_id':result['batch_id'], 'collection_import_key':'retry-test','collection_import_source_id':case.id})

    def test_bestseller_import_advances_past_failed_item(self):
        preview=self.preview()
        products, orders, source=self.collected()
        products.append(dict(products[0],id='MLM2',title='Second'))
        with patch.object(type(self.ui), '_screen_collect', return_value=(products, orders, source)):
            result=self.ui.screening_execute(preview['id'],preview['digest'])
        second=self.ui.browse(result['case_ids'][1])
        image='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC'
        aid=self.ui.workbench_upload_garment(second.id,image,'image/png')
        snap=self.ui._wb_snapshot(second)
        self.env['meli.optimization.snapshot'].with_user(self.ui.env.user).create({'case_id':second.id,'payload':dict(snap.payload,source_image_artifact_ids=[str(aid)])})
        config={'platform':'mercado-libre-mx','result_limit':5,'min_sold':100,'min_reviews':0,'min_rating':0}
        with patch.object(type(self.ui),'_bestseller_first_image',side_effect=ValidationError('image unavailable')):
            first=self.ui.import_bestseller_batch(result['batch_id'],'two-items',config)
        self.assertEqual(first['job_state'],'running')
        self.assertEqual(first['items'][0]['status'],'failed')
        second_step=self.ui.import_bestseller_batch(result['batch_id'],'two-items',config)
        self.assertEqual(second_step['job_state'],'partial')
        self.assertEqual([r['status'] for r in second_step['items']],['failed','success'])
        self.assertEqual(second_step['items'][1]['item_id'],'MLM2')

    def test_bestseller_import_network_error_is_sanitized_and_retryable(self):
        import requests
        preview=self.preview()
        with patch.object(type(self.ui),'_screen_collect',self.collected):
            result=self.ui.screening_execute(preview['id'],preview['digest'])
        config={'platform':'mercado-libre-mx','result_limit':5,'min_sold':100,'min_reviews':0,'min_rating':0}
        with patch.object(type(self.ui),'_bestseller_first_image',side_effect=requests.ConnectionError('private-token')):
            failed=self.ui.import_bestseller_batch(result['batch_id'],'network-error',config)
        self.assertEqual(failed['job_state'],'partial')
        self.assertEqual(failed['items'][0]['status'],'failed')
        self.assertNotIn('private-token',str(failed))
        self.assertEqual(self.ui.import_bestseller_batch(result['batch_id'],'network-error',config),failed)

    def test_bestseller_import_fetches_only_first_image_without_new_snapshot(self):
        import base64
        preview=self.preview()
        with patch.object(type(self.ui),'_screen_collect',self.collected):
            result=self.ui.screening_execute(preview['id'],preview['digest'])
        case=self.ui.browse(result['case_ids'][0]); before=self.ui._wb_snapshot(case).id
        image=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC')
        class Response:
            status=200
            def __init__(self,data): self.data=data
            def json(self): return self.data
            def close(self): pass
        urls=['https://http2.mlstatic.com/a.jpg','https://http2.mlstatic.com/b.jpg']
        def send(method,path,**kwargs):
            return Response({'/users/me':{'id':'8'},'/marketplace/users/8':{'user_id':'8','marketplaces':[{'user_id':'9','site_id':'MLM','logistic_type':self.shop.logistic_type}]},'/marketplace/items/MLM1':{'id':'MLM1','seller_id':'9','site_id':'MLM','pictures':[{'secure_url':u} for u in urls]}}[path])
        mod='odoo.addons.meli_optimization.models.bestseller_import'
        config={'platform':'mercado-libre-mx','result_limit':5,'min_sold':100,'min_reviews':0,'min_rating':0}
        with patch.object(type(self.shop),'_token',return_value='synthetic'),patch(mod+'.transport.send',side_effect=send),patch(mod+'.fetch',return_value=(image,'image/png')) as download:
            completed=self.ui.import_bestseller_batch(result['batch_id'],'first-image',config)
        self.assertEqual(completed['job_state'],'completed')
        self.assertEqual(download.call_count,1)
        self.assertEqual(download.call_args.args[0],urls[0])
        self.assertEqual(self.ui._wb_snapshot(case).id,before)

    def test_bestseller_first_image_uses_explicit_proxy(self):
        import base64
        preview=self.preview()
        with patch.object(type(self.ui),'_screen_collect',self.collected):
            result=self.ui.screening_execute(preview['id'],preview['digest'])
        case=self.ui.browse(result['case_ids'][0]); image=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC')
        class Response:
            status=200
            def __init__(self,data): self.data=data
            def json(self): return self.data
            def close(self): pass
        def send(method,path,**kwargs):
            return Response({'/users/me':{'id':'8'},'/marketplace/users/8':{'user_id':'8','marketplaces':[{'user_id':'9','site_id':'MLM','logistic_type':self.shop.logistic_type}]},'/marketplace/items/MLM1':{'id':'MLM1','seller_id':'9','site_id':'MLM','pictures':[{'secure_url':'https://http2.mlstatic.com/a.jpg'}]}}[path])
        def fetch(url,get):
            get(url,timeout=1)
            return image,'image/png'
        mod='odoo.addons.meli_optimization.models.bestseller_import'
        with patch.object(type(self.shop),'_token',return_value='synthetic'),patch(mod+'.transport.send',side_effect=send),patch(mod+'.fetch',side_effect=fetch),patch(mod+'.requests.get') as get,patch.dict('os.environ',{'MERCADO_API_HTTPS_PROXY':'http://127.0.0.1:7890'}):
            self.ui._bestseller_first_image(case,self.shop,'MLM1')
        self.assertEqual(get.call_args.kwargs['proxies'],{'https':'http://127.0.0.1:7890'})
    def setUp(self):
        super().setUp()
        operator = self.env['res.users'].create({'name': 'Screen operator', 'login': 'screen-operator', 'group_ids': [(6, 0, [self.env.ref(g).id for g in ('meli_bff.group_reader', 'meli_optimization.group_editor', 'meli_oerp.group_mercadolibre_manager')])]})
        self.ui = self.env['meli.optimization.case'].with_user(operator)
        self.shop = self.env['meli.independent.store'].create({'name': 'Screen shop', 'seller_id': '8', 'marketplace_seller_id': '9', 'site': 'MLM'})
        self.criteria = dict(site_id='MLM', timezone='America/Mexico_City', start='2026-11-01T00:00:00-06:00', end='2026-11-08T00:00:00-06:00', sales_max=2, stock_min=10, sales_policy='paid_gross_units')

    def preview(self):
        self.assertTrue(hasattr(self.ui, 'screening_preview'), 'preview operation missing')
        return self.ui.screening_preview(self.shop.id, 'stable-request', self.criteria)

    def collected(self, *args):
        return ([dict(id='MLM1', seller_id='9', site_id='MLM', title='Dress', available_quantity=20, variations=[])], [], dict(orders_complete=True, provider='isolated-test'))

    def test_activity_ads_shared_group_has_no_metrics(self):
        with patch('odoo.addons.meli_optimization.models.activity_ads.read_item_ad_groups',
                   return_value=[{'id': 1, 'ad_group_type': 'FAMILY'}]):
            result = self.ui._activity_ads_fetch(self.shop, 'MLM1', 'ads')
        self.assertEqual(result['reason'], 'shared_or_ambiguous_ads')
        self.assertEqual(result['scope'], 'scope_unknown')
        self.assertIsNone(result['data']['summary']['impressions'])

    def test_activity_promotion_unfinished_and_foreign_rows(self):
        pages = [([dict(item_id='MLM2', promotion_id='other', status='candidate')], False),
                 ([dict(id='shop', status='started')], True)]
        with patch.object(type(self.ui), '_activity_promotion_page', side_effect=pages):
            result = self.ui._activity_ads_fetch(self.shop, 'MLM1', 'promotions')
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['data']['eligible'], [])
        self.assertEqual([r['id'] for r in result['data']['unknown']], ['shop'])

    def test_v2_item_promotions_and_seller_catalog(self):
        import io
        import json
        from unittest.mock import Mock
        from odoo.addons.meli_bff import service

        def response(payload):
            return Mock(status=200, stream=io.BytesIO(json.dumps(payload).encode()))

        candidate = dict(id='p', type='PRICE_DISCOUNT', status='candidate',
                         price=0, original_price=10, currency_id='MXN')
        seller = dict(results=[dict(candidate, price=9)], paging=dict(offset=0, total=1))
        with patch.object(service, 'read_item_resource', return_value=response([candidate])), \
                patch.object(service, 'read_seller_promotions', return_value=response(seller)):
            result = self.ui._activity_promotions(self.shop, 'MLM1')
        self.assertEqual(result['status'], 'ok')
        self.assertFalse(result['data']['unknown'])
        item, = result['data']['eligible']
        self.assertEqual((item['promotion_id'], item['scope'], item['item_id']),
                         ('p', 'item', 'MLM1'))
        self.assertEqual(item['original_price'], 10)
        self.assertNotIn('price', item)
        self.assertEqual(item['action_target'], 'PRICE_DISCOUNT')

    def test_promotion_offer_scope_and_observed_prices(self):
        common = dict(item_id='MLM1', promotion_id='p', type='SELLER_CAMPAIGN', status='candidate')
        rows = [dict(common, offer_id='A', variation_id=7, price=12.5, original_price=25,
                     suggested_discounted_price=10, currency_id='MXN'),
                dict(common, offer_id='B', variation_ids=[8], price=False, currency_id=None)]
        with patch.object(type(self.ui), '_activity_promotion_page', side_effect=[(rows, True), ([], True)]):
            data = self.ui._activity_promotions(self.shop, 'MLM1')['data']
        self.assertFalse(data['eligible'])
        first, second = data['unknown']
        self.assertEqual((first['scope'], first['offer_id'], first['variation_id']),
                         ('scope_unknown', 'A', 7))
        self.assertEqual((first['price'], first['discount_percentage'], first['suggested_discounted_price'],
                          first['currency_id']), (12.5, 50, 10, 'MXN'))
        self.assertEqual((second['offer_id'], second['variation_ids']), ('B', [8]))
        self.assertNotIn('price', second)
        self.assertNotIn('currency_id', second)

    def test_promotion_confirmation_and_recovery(self):
        from unittest.mock import Mock
        case = self.ui.workbench_create(dict(shop=self.shop.name, site_id='MLM', item_id='MLM1', title='Dress'))['id']
        preflight = self.ui.workbench_promotion_preflight
        submit = self.ui.workbench_promotion_submit
        self.assertFalse(preflight(case, 'promo', {})['enabled'])
        adapter = Mock()
        row = dict(id='promo', seller_id='9', site_id='MLM', item_id='MLM1', scope='item',
                   status='eligible', revision='1', type='DEAL', field='price', minimum='12',
                   maximum='19', suggestion='15.5', precision=2, currency='MXN', current_price='20',
                   stock=5, deadline='2099-01-01 00:00:00', pricing_model='listing_price')
        adapter.candidate.return_value = row
        offer = {'price': '14.50'}
        with patch.object(type(self.ui), '_promotion_adapter', return_value=adapter), patch.object(
                type(self.ui), '_ad_group_schedule'):
            for status in ('joined', 'unknown'):
                row['status'] = status
                self.assertFalse(preflight(case, 'promo', offer)['enabled'])
            row['status'] = 'eligible'
            for invalid in ({'price': '14.501'}, {'price': '20'}, {'discount': '12'}):
                self.assertFalse(preflight(case, 'promo', invalid)['enabled'])
            result = preflight(case, 'promo', offer)
            self.assertTrue(result['enabled'])
            self.assertIn('全部变体', result['scope_label'])
            for key, changed in (('status', 'unknown'), ('stock', 0), ('current_price', '19'),
                                 ('scope', 'unknown'), ('deadline', '2001-01-01 00:00:00')):
                before = row[key]
                row[key] = changed
                self.assertEqual(submit(case, 'promo', offer, result['preflight_version'])['state'], 'reconfirm')
                row[key] = before
            row['suggestion'] = '16'
            self.assertEqual(submit(case, 'promo', offer, result['preflight_version'])['state'], 'reconfirm')
            version = preflight(case, 'promo', offer)['preflight_version']
            op = submit(case, 'promo', offer, version)
            self.assertEqual(op, submit(case, 'promo', offer, version))
            adapter.submit.side_effect = TimeoutError
            adapter.readback.return_value = 'unknown'
            self.assertTrue(self.ui._ad_group_claim(op['operation_id']))
            self.ui._ad_group_dispatch(op['operation_id'])
            reconcile = self.ui.workbench_activity_operation_reconcile
            self.assertEqual(reconcile(op['operation_id'])['state'], 'pending_reconcile')
            adapter.candidate.side_effect = TimeoutError
            self.assertEqual(submit(case, 'promo', offer, version), op)
            adapter.candidate.side_effect = None
            adapter.readback.return_value = 'confirmed'
            self.assertEqual(reconcile(op['operation_id'])['state'], 'confirmed')
            row['status'] = 'joined'
            self.assertEqual(submit(case, 'promo', offer, version)['operation_id'], op['operation_id'])
            adapter.candidate.side_effect = TimeoutError
            self.assertEqual(submit(case, 'promo', offer, version)['state'], 'confirmed')
            adapter.candidate.side_effect = None
            row['status'] = 'eligible'
            other = {'price': '16'}
            different_version = preflight(case, 'promo', other)['preflight_version']
            for requested, token in ((other, different_version), (other, version), ({}, version)):
                conflict = submit(case, 'promo', requested, token)
                self.assertEqual(conflict['state'], 'blocked')
                self.assertNotIn('operation_id', conflict)
                self.assertNotIn('receipt', conflict)
            adapter.submit.assert_called_once()

    def test_ad_migration_preserves_status_and_fences_item_across_campaigns(self):
        from unittest.mock import Mock
        from ..models import ad_migration
        import json
        case = self.ui.workbench_create(dict(shop=self.shop.name, site_id='MLM', item_id='MLM1', title='test'))['id']
        state = dict(ad_group_id='30', advertiser_id='14', source_campaign_id='11', ad_status='paused')
        campaigns = [dict(id=i, name=str(i), advertiser_id=14, status='active') for i in (11, 12, 13)]
        page = dict(results=campaigns, paging=dict(offset=0, total=3))
        calls = []
        def put(method, path, **kwargs):
            calls.append((method, path, json.loads(kwargs['body'])))
            state['source_campaign_id'] = '12'
            return Mock(status=200)
        with patch.object(ad_migration.AdMigration, 'group', side_effect=lambda *args: dict(state)), patch.object(
                ad_migration, '_get', return_value=page), patch.object(ad_migration.transport, 'send', side_effect=put), patch.object(
                type(self.shop), '_token', return_value='test'), patch.object(type(self.ui), '_ad_group_schedule'):
            pre = self.ui.workbench_ad_group_preflight
            submit = self.ui.workbench_ad_group_submit
            a, b = pre(case, '12'), pre(case, '13')
            self.assertTrue(a['enabled'])
            self.assertEqual(a['source_campaign_id'], '11')
            op = submit(case, '12', a['preflight_version'])
            with self.assertRaises(ValidationError):
                submit(case, '13', b['preflight_version'])
            self.assertTrue(self.ui._ad_group_claim(op['operation_id']))
            self.ui._ad_group_dispatch(op['operation_id'])
            self.assertEqual(calls, [('PUT','/marketplace/advertising/MLM/product_ads/ad_groups/30',
                                      {'campaign_id':12,'status':'paused'})])
            self.assertEqual(submit(case,'12',a['preflight_version'])['state'], 'confirmed')
            self.assertTrue(pre(case, '13')['enabled'])

    def test_ad_group_disabled_submit_is_audited_once(self):
        preview = self.preview()
        with patch.object(type(self.ui), '_screen_collect', return_value=self.collected()):
            case_id = self.ui.screening_execute(preview['id'], preview['digest'])['case_ids'][0]
        self.assertFalse(self.ui.workbench_ad_group_options(case_id)['options'])
        preflight = self.ui.workbench_ad_group_preflight(case_id, 123)
        self.assertFalse(preflight['enabled'])
        submit = self.ui.workbench_ad_group_submit
        with self.assertRaises(ValidationError):
            submit(case_id, 123, 'stale')
        first = submit(case_id, 123, preflight['preflight_version'])
        self.assertEqual(first, submit(case_id, 123, preflight['preflight_version']))
        receipt = self.ui.workbench_activity_operation_reconcile(first['operation_id'])
        self.assertEqual(receipt['state'], 'blocked')
        self.assertFalse(receipt['receipt'])

    def test_ad_group_verified_adapter_outcomes(self):
        from unittest.mock import Mock
        case_id = self.ui.workbench_create(dict(shop=self.shop.name, site_id='MLM', item_id='MLM1', title='Dress'))['id']
        adapter = Mock()
        candidate = dict(id='1', seller_id='9', site_id='MLM', item_id='MLM1',
                         scope='item', status='eligible', revision='1')
        scheduled = []
        with patch.object(type(self.ui), '_ad_group_adapter', return_value=adapter), patch.object(
                type(self.ui), '_ad_group_schedule', side_effect=lambda op: scheduled.append(op.id)):
            preflight = self.ui.workbench_ad_group_preflight
            submit = self.ui.workbench_ad_group_submit
            for bad in ({'seller_id': '8'}, {'site_id': 'MLA'}, {'status': 'joined'}, {'scope': 'family'}):
                adapter.options.return_value = [dict(candidate, **bad)]
                self.assertFalse(preflight(case_id, '1')['enabled'])
                self.assertFalse(self.ui.workbench_ad_group_options(case_id)['options'])
            for target, outcome, readback, state in [
                    ('2', 'accepted', 'confirmed', 'confirmed'),
                    ('3', 'rejected', 'unknown', 'rejected'),
                    ('4', 'timeout', 'confirmed', 'confirmed'),
                    ('5', 'timeout', 'not_applied', 'not_applied'),
                    ('6', 'timeout', 'unknown', 'pending_reconcile')]:
                adapter.options.return_value = [dict(candidate, id=target)]
                version = preflight(case_id, target)['preflight_version']
                adapter.options.return_value[0]['revision'] = '2'
                with self.assertRaises(ValidationError):
                    submit(case_id, target, version)
                version = preflight(case_id, target)['preflight_version']
                adapter.submit.reset_mock()
                adapter.submit.return_value = (outcome, 'receipt-123')
                adapter.submit.side_effect = TimeoutError if outcome == 'timeout' else None
                adapter.readback.return_value = readback
                first = submit(case_id, target, version)
                self.assertEqual(first, submit(case_id, target, version))
                self.assertEqual(scheduled, [first['operation_id']])
                self.assertTrue(self.ui._ad_group_claim(first['operation_id']))
                self.assertFalse(self.ui._ad_group_claim(first['operation_id']))
                self.ui._ad_group_dispatch(scheduled.pop())
                result = self.ui.workbench_activity_operation_reconcile(first['operation_id'])
                self.assertEqual(result['state'], state)
                if outcome != 'timeout':
                    self.assertEqual(result['receipt'], 'receipt-123')
                if state == 'pending_reconcile':
                    self.assertEqual(submit(case_id, target, version), result)
                    self.assertFalse(scheduled)
                    adapter.readback.return_value = 'confirmed'
                    self.assertEqual(self.ui.workbench_activity_operation_reconcile(first['operation_id'])['state'], 'confirmed')
                adapter.submit.assert_called_once()
                if state in ('rejected', 'not_applied'):
                    with self.assertRaises(ValidationError):
                        submit(case_id, target, version)
                    fresh = preflight(case_id, target)['preflight_version']
                    retry = submit(case_id, target, fresh)
                    self.assertNotEqual(first['operation_id'], retry['operation_id'])
                    self.assertEqual(scheduled.pop(), retry['operation_id'])
                else:
                    self.assertEqual(submit(case_id, target, version)['operation_id'], first['operation_id'])
            adapter.options.return_value = [dict(candidate, id='8')]
            stale = preflight(case_id, '8')['preflight_version']
            first = submit(case_id, '8', stale)
            self.ui._ad_group_claim(first['operation_id'])
            adapter.options.return_value[0]['revision'] = '2'
            self.ui._ad_group_dispatch(scheduled.pop())
            self.assertEqual(self.ui.workbench_activity_operation_reconcile(first['operation_id'])['state'], 'blocked')
            adapter.options.return_value[0]['revision'] = '1'
            with self.assertRaises(ValidationError):
                submit(case_id, '8', stale)
            retry = submit(case_id, '8', preflight(case_id, '8')['preflight_version'])
            self.assertNotEqual(first['operation_id'], retry['operation_id'])
            other = self.env['res.users'].create(dict(name='Other editor', login='other-ad-editor',
                group_ids=[(6, 0, self.ui.env.user.group_ids.ids)]))
            other_ui = self.ui.with_user(other)
            second = other_ui.workbench_create(dict(shop=self.shop.name, site_id='MLM', item_id='MLM1', title='Other'))['id']
            self.env['ir.rule'].create(dict(name='Isolate original case for second editor',
                model_id=self.env['ir.model']._get_id('meli.optimization.case'),
                domain_force=f"[('id','!=',{case_id})] if user.id == {other.id} else []"))
            restored = self.ui.workbench_activity_ads_get(case_id, 'ads')['operations']
            self.assertGreaterEqual(len([row for row in restored if row['state'] == 'pending_reconcile']), 2)
            self.assertFalse(self.ui.workbench_activity_ads_get(case_id, 'promotions')['operations'])
            self.assertFalse(other_ui.workbench_activity_ads_get(second, 'ads')['operations'])
            with self.assertRaises(AccessError):
                other_ui.workbench_activity_ads_get(case_id, 'ads')
            other_version = other_ui.workbench_ad_group_preflight(second, '8')['preflight_version']
            with self.assertRaises(AccessError):
                other_ui.workbench_ad_group_submit(second, '8', other_version)
            user = self.env['res.users'].create(dict(name='No ad access', login='no-group-access'))
            with self.assertRaises(AccessError):
                self.ui.with_user(user).workbench_activity_operation_reconcile(first['operation_id'])

    def test_ad_group_concurrent_fence(self):
        for _ in range(2):
            self._run_ad_group_fence_race()

    def test_promotion_concurrent_fence(self):
        self._run_ad_group_fence_race(promotion=True)

    def _run_ad_group_fence_race(self, promotion=False):
        from odoo import api, SUPERUSER_ID
        from psycopg2.errors import SerializationFailure
        from unittest.mock import Mock
        from uuid import uuid4
        identity = str(uuid4().int)
        name = 'ad-fence-' + identity
        item = 'MLM' + identity[-15:]
        adapter = Mock()
        adapter.options.return_value = [dict(id='7', seller_id=identity, site_id='MLM', item_id=item,
                                             scope='item', status='eligible', revision='1')]
        adapter.candidate.return_value = dict(id='7', seller_id=identity, site_id='MLM', item_id=item,
            scope='item', status='eligible', revision='1', type='DEAL', field='discount',
            minimum='5', maximum='25', suggestion='10', precision=1, currency='MXN',
            current_price='25', stock=10, deadline='2099-01-01 00:00:00', pricing_model='listing_price')
        adapter.submit.return_value = ('accepted', 'receipt-7')
        adapter.readback.return_value = 'confirmed'
        with self.env.registry.cursor() as setup:
            env = api.Environment(setup, SUPERUSER_ID, {})
            shop = env['meli.independent.store'].create(dict(name=name, seller_id=identity, marketplace_seller_id=identity, site='MLM'))
            vals = dict(shop=name, site_id='MLM', item_id=item, title='test')
            cases = [env['meli.optimization.case'].workbench_create(vals)['id'] for _ in range(2)]
            batches = env['meli.optimization.case'].browse(cases).batch_id.ids
            shop_id = shop.id
            setup.commit()

        def clean():
            with self.env.registry.cursor() as cleanup:
                cleanup.execute('DELETE FROM meli_optimization_activity_operation WHERE case_id = ANY(%s)', (cases,))
                cleanup.execute('DELETE FROM meli_optimization_snapshot WHERE case_id = ANY(%s)', (cases,))
                cleanup.execute('DELETE FROM meli_optimization_case WHERE id = ANY(%s)', (cases,))
                cleanup.execute('DELETE FROM meli_optimization_batch WHERE id = ANY(%s)', (batches,))
                cleanup.execute('DELETE FROM meli_independent_store WHERE id = %s', (shop_id,))
                cleanup.commit()

        self.addCleanup(clean)
        def race_shop(ui, shop_id):
            return ui.env['meli.independent.store'].browse(shop_id)

        with patch.object(type(self.ui), '_screen_shop', race_shop), patch.object(
                type(self.ui), '_promotion_adapter' if promotion else '_ad_group_adapter', return_value=adapter), self.env.registry.cursor() as first, self.env.registry.cursor() as stale:
            one = api.Environment(first, SUPERUSER_ID, {})['meli.optimization.case']
            two = api.Environment(stale, SUPERUSER_ID, {})['meli.optimization.case']
            def preflight(ui, case):
                if promotion:
                    return ui.workbench_promotion_preflight(case, '7', {})
                return ui.workbench_ad_group_preflight(case, '7')

            def submit(ui, case, version):
                if promotion:
                    return ui.workbench_promotion_submit(case, '7', {}, version)
                return ui.workbench_ad_group_submit(case, '7', version)

            v1 = preflight(one, cases[0])['preflight_version']
            v2 = preflight(two, cases[1])['preflight_version']
            operation = submit(one, cases[0], v1)
            first.commit()
            with self.assertRaises(SerializationFailure):
                submit(two, cases[1], v2)
            stale.rollback()
            result = submit(two, cases[1], v2)
            if promotion:
                self.assertEqual(result['state'], 'blocked')
                self.assertNotIn('operation_id', result)
                self.assertNotIn('receipt', result)
                retry = submit(one, cases[0], v1)
                self.assertEqual(retry['operation_id'], operation['operation_id'])
                self.assertEqual(retry['state'], 'confirmed')
            else:
                self.assertEqual(result['operation_id'], operation['operation_id'])
                self.assertEqual(result['state'], 'confirmed')
            adapter.submit.assert_called_once()

    def test_activity_ads_cache_lifecycle(self):
        preview = self.preview()
        with patch.object(type(self.ui), '_screen_collect', return_value=self.collected()):
            case_id = self.ui.screening_execute(preview['id'], preview['digest'])['case_ids'][0]
        read = self.ui.workbench_activity_ads_get
        refresh = self.ui.workbench_activity_ads_refresh
        self.assertEqual(read(case_id, 'ads')['status'], 'never_loaded')
        with patch.object(type(self.ui), '_activity_verify_item'), patch.object(
                type(self.ui), '_activity_ads_fetch', return_value=dict(status='partial', data={'days': []}, reason='pagination_incomplete', scope='item')):
            result = refresh(case_id, 'ads')
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(read(case_id, 'promotions')['status'], 'never_loaded')
        with patch.object(type(self.ui), '_activity_verify_item', side_effect=TimeoutError):
            failed = refresh(case_id, 'ads')
        self.assertEqual(failed['status'], 'error')
        self.assertEqual(failed['data'], result['data'])
        self.assertEqual(failed['observed_at'], result['observed_at'])

    def test_activity_ads_interrupted_refresh_preserves_success(self):
        from odoo.addons.meli_optimization.models import activity_ads
        case = self.ui.workbench_create(dict(shop=self.shop.name, site_id='MLM', item_id='MLM1', title='Dress'))
        refresh = self.ui.workbench_activity_ads_refresh
        with patch.object(type(self.ui), '_activity_verify_item'), patch.object(
                type(self.ui), '_activity_ads_fetch', return_value=dict(status='ok', data={'cost': 10},
                                                                        scope='item', reason=False)):
            previous = refresh(case['id'], 'ads')
        for code in ('http_503', 'http_429', 'authorization_required'):
            with patch.object(type(self.ui), '_activity_verify_item'), patch.object(
                    activity_ads, 'read_item_ad_groups', return_value=[{'id': 1}]), patch.object(
                    activity_ads, 'read_item_daily_ads', side_effect=[('ok', {'group_id': '1'}),
                                                                       activity_ads.SourceIssue(code)]) as read:
                result = refresh(case['id'], 'ads')
            self.assertEqual(read.call_count, 2)
            self.assertEqual(result['status'], 'error')
            for key in ('data', 'observed_at', 'updated_at', 'scope'):
                self.assertEqual(result[key], previous[key])
            diagnostics = result['diagnostics']['days']
            self.assertEqual(len({day['date'] for day in diagnostics}), 7)
            self.assertEqual([day.get('reason') for day in diagnostics],
                             [None, code] + ['not_fetched'] * 5)
            self.assertEqual(self.ui.workbench_activity_ads_get(case['id'], 'ads'), dict(result, operations=[]))

    def test_activity_wrong_owner_hides_seeded_snapshot(self):
        from odoo.addons.meli_bff import service
        case = self.ui.workbench_create(dict(shop=self.shop.name, site_id='MLM', item_id='MLM1', title='Dress'))
        refresh = self.ui.workbench_activity_ads_refresh
        with patch.object(type(self.ui), '_activity_verify_item'), patch.object(
                type(self.ui), '_activity_ads_fetch', return_value=dict(status='ok', data={'cost': 10}, scope='item', reason=False)):
            refresh(case['id'], 'ads')
            refresh(case['id'], 'promotions')
        with patch.object(type(self.ui), '_activity_verify_item'), patch.object(
                type(self.ui), '_activity_ads_fetch', side_effect=service.BffError(403, 'resource denied')):
            section_error = refresh(case['id'], 'ads')
        self.assertEqual(section_error['reason'], 'authorization_unavailable')
        self.assertEqual(self.ui.workbench_activity_ads_get(case['id'], 'promotions')['status'], 'ok')
        with patch.object(service.client, 'send') as send, patch.object(type(self.shop), '_token', return_value='test'):
            send.return_value.status = 200
            send.return_value.peek_json.return_value = dict(id='MLM1', site_id='MLM', seller_id='888')
            denied = refresh(case['id'], 'ads')
        self.assertEqual(denied['reason'], 'ownership_denied')
        self.assertEqual(denied['data'], {})
        for section in ('ads', 'promotions'):
            self.assertEqual(self.ui.workbench_activity_ads_get(case['id'], section), denied)

    def test_activity_same_company_user_without_shop_read(self):
        from odoo.addons.meli_bff.service import BffError
        preview = self.preview()
        with patch.object(type(self.ui), '_screen_collect', return_value=self.collected()):
            case_id = self.ui.screening_execute(preview['id'], preview['digest'])['case_ids'][0]
        user = self.env['res.users'].create(dict(name='Case editor', login='case-editor-only',
            group_ids=[(6, 0, [self.env.ref('meli_optimization.group_editor').id])]))
        ui = self.ui.with_user(user)
        self.assertEqual(ui._wb_case(case_id).company_id, self.shop.company_id)
        for rpc in (ui.workbench_activity_ads_get, ui.workbench_activity_ads_refresh):
            with self.assertRaises(BffError) as denied:
                rpc(case_id, 'ads')
            self.assertEqual(denied.exception.status, 403)

    def test_activity_foreign_company_denies_both_rpcs(self):
        company = self.env['res.company'].create({'name': 'Foreign activity company'})
        shop = self.env['meli.independent.store'].with_company(company).create(dict(
            name='Foreign activity shop', seller_id='8', marketplace_seller_id='9', site='MLM'))
        foreign = self.env['meli.optimization.case'].with_company(company)
        batch = self.env['meli.optimization.batch'].with_company(company).create({'name': 'Foreign activity'})
        case = foreign.create(dict(name='Foreign listing', shop_id=shop.id, batch_id=batch.id))
        for rpc in (self.ui.workbench_activity_ads_get, self.ui.workbench_activity_ads_refresh):
            with self.assertRaises(AccessError):
                rpc(case.id, 'ads')

    def test_concurrent_first_activity_snapshot_retries(self):
        from uuid import uuid4
        from psycopg2.errors import SerializationFailure
        from odoo import api, SUPERUSER_ID
        key = 'race/' + uuid4().hex
        with self.env.registry.cursor() as stale, self.env.registry.cursor() as first:
            old = api.Environment(stale, SUPERUSER_ID, {})['meli.optimization.case']
            new = api.Environment(first, SUPERUSER_ID, {})['meli.optimization.case']
            self.assertFalse(old._activity_previous(key))
            row = new._activity_lock_snapshot(key)
            first.commit()
            with self.assertRaises(SerializationFailure):
                old._activity_lock_snapshot(key)
            stale.rollback()
            self.assertEqual(old._activity_lock_snapshot(key).id, row.id)
            old._activity_previous(key).unlink()
            stale.commit()

    def test_activity_ads_rejects_mismatched_binding(self):
        case = self.ui.workbench_create(dict(shop=self.shop.name, site_id='MLM', item_id='MLM1', title='Dress'))
        record = self.ui.browse(case['id'])
        snapshot = self.ui._wb_snapshot(record)
        for mismatch in ({'shop_id': self.shop.id + 1}, {'company_id': -1}, {'seller_id': '404'}):
            with self.subTest(mismatch=mismatch), patch.object(type(self.ui), '_wb_snapshot') as lookup:
                lookup.return_value.payload = dict(snapshot.payload, **mismatch)
                with self.assertRaises(ValidationError):
                    self.ui.workbench_activity_ads_get(record.id, 'ads')

    def test_historical_gallery_shop_resolution_is_exact_and_authorized(self):
        detail = self.ui.workbench_create({'shop': self.shop.name, 'site_id': 'MLM', 'item_id': 'MLM1', 'title': 'Dress'})
        case = self.ui.browse(detail['id'])
        with patch.object(type(self.ui), '_screen_shop', return_value=self.shop) as authorize:
            self.assertEqual(self.ui._gallery_shop(case, detail['snapshot']['payload']), self.shop)
            authorize.assert_called_once_with(self.shop.id)
        with patch.object(type(self.ui), '_screen_shop', side_effect=AccessError('denied')):
            with self.assertRaises(AccessError): self.ui._gallery_shop(case, detail['snapshot']['payload'])
        with self.assertRaises(ValidationError): self.ui._gallery_shop(case, dict(detail['snapshot']['payload'], site_id='MLB'))
        other = self.env['res.company'].create({'name': 'Other gallery company'})
        self.env['meli.independent.store'].create({'name': self.shop.name, 'seller_id': '8', 'marketplace_seller_id': '9', 'site': 'MLM', 'company_id': other.id})
        with patch.object(type(self.ui), '_screen_shop', return_value=self.shop):
            self.assertEqual(self.ui._gallery_shop(case, detail['snapshot']['payload']), self.shop)
        self.env['meli.independent.store'].create({'name': self.shop.name, 'seller_id': '8', 'marketplace_seller_id': '9', 'site': 'MLM'})
        with self.assertRaises(ValidationError): self.ui._gallery_shop(case, detail['snapshot']['payload'])

    def test_snapshot_gallery_sync_fences_platform_and_preserves_order(self):
        import base64
        preview = self.preview()
        with patch.object(type(self.ui), '_screen_collect', self.collected):
            result = self.ui.screening_execute(preview['id'], preview['digest'])
        case = self.ui.browse(result['case_ids'][0])
        current = self.ui.workbench_detail(case.id)
        urls = ['https://http2.mlstatic.com/a.jpg', 'https://http2.mlstatic.com/b.jpg']
        product = {'id':'MLM1', 'seller_id':'9', 'site_id':'MLM', 'pictures':[{'secure_url':u} for u in urls]}
        image = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC')
        class Response:
            status = 200
            def __init__(self, data): self.data = data
            def json(self): return self.data
            def close(self): pass
        def send(method, path, **kwargs):
            return Response({'/users/me':{'id':'8'}, '/marketplace/users/8':{'user_id':'8','marketplaces':[{'user_id':'9','site_id':'MLM','logistic_type':self.shop.logistic_type}]}, '/marketplace/items/MLM1':product}[path])
        downloads=[]
        def fetch(url, get): downloads.append(url); return image, 'image/png'
        mod='odoo.addons.meli_optimization.models.snapshot_gallery'
        before=self.env['meli.optimization.artifact'].search_count([('case_id','=',case.id)])
        with patch.object(type(self.shop), '_token', return_value='synthetic'), patch(mod+'.transport.send', side_effect=send), patch(mod+'.fetch', side_effect=[(image,'image/png'), ValueError('download failed')]):
            with self.assertRaises(ValidationError): self.ui.workbench_archive_snapshot_gallery(case.id, current['revision'])
        self.assertEqual(self.env['meli.optimization.artifact'].search_count([('case_id','=',case.id)]),before)
        self.assertEqual(self.ui.workbench_detail(case.id)['snapshot']['id'], current['snapshot']['id'])
        with self.assertRaises(ValidationError): self.ui.workbench_archive_snapshot_gallery(case.id, current['revision']-1)
        with patch.object(type(self.shop), '_token', return_value='synthetic'), patch(mod+'.transport.send', side_effect=send), patch(mod+'.fetch', side_effect=fetch):
            updated=self.ui.workbench_archive_snapshot_gallery(case.id, current['revision'])
        self.assertEqual(downloads, urls)
        self.assertEqual(updated['snapshot']['payload']['pictures'], product['pictures'])
        self.assertEqual(len(updated['snapshot']['payload']['source_image_artifact_ids']), 2)
        self.assertNotEqual(updated['snapshot']['id'], current['snapshot']['id'])

    def test_snapshot_gallery_rejects_wrong_seller_without_artifacts(self):
        preview = self.preview()
        with patch.object(type(self.ui), '_screen_collect', self.collected):
            result = self.ui.screening_execute(preview['id'], preview['digest'])
        case=self.ui.browse(result['case_ids'][0]); current=self.ui.workbench_detail(case.id)
        class Response:
            status=200
            def __init__(self, data): self.data=data
            def json(self): return self.data
            def close(self): pass
        def send(method,path,**kwargs):
            return Response({'/users/me':{'id':'8'}, '/marketplace/users/8':{'user_id':'8','marketplaces':[{'user_id':'9','site_id':'MLM','logistic_type':self.shop.logistic_type}]}, '/marketplace/items/MLM1':{'id':'MLM1','seller_id':'99','site_id':'MLM','pictures':[{'secure_url':'https://http2.mlstatic.com/a.jpg'}]}}[path])
        mod='odoo.addons.meli_optimization.models.snapshot_gallery'
        before=self.env['meli.optimization.artifact'].search_count([('case_id','=',case.id)])
        with patch.object(type(self.shop), '_token', return_value='synthetic'), patch(mod+'.transport.send', side_effect=send), patch(mod+'.fetch') as fetch:
            with self.assertRaises(ValidationError): self.ui.workbench_archive_snapshot_gallery(case.id, current['revision'])
            fetch.assert_not_called()
        self.assertEqual(self.env['meli.optimization.artifact'].search_count([('case_id','=',case.id)]),before)
        self.assertEqual(self.ui.workbench_detail(case.id)['snapshot']['id'], current['snapshot']['id'])

    def test_preview_execution_idempotency_and_visibility(self):
        preview = self.preview()
        self.assertEqual(preview['criteria'], self.criteria)
        with patch.object(type(self.ui), '_screen_collect', self.collected):
            result = self.ui.screening_execute(preview['id'], preview['digest'])
            again = self.ui.screening_execute(preview['id'], preview['digest'])
        self.assertEqual(result, again)
        case = self.ui.browse(result['case_ids'])
        self.assertEqual(case.shop_id, self.shop)
        self.assertEqual(self.ui.workbench_overview(batch_id=result['batch_id'])['total'], 1)
        with self.assertRaises(ValidationError):
            self.ui.screening_preview(self.shop.id, 'stable-request', dict(self.criteria, sales_max=3))

    def test_screening_arranges_and_archives_facts_for_every_product(self):
        from ..domain import canonical_hash, validate_result
        preview = self.preview()
        def collect(*args):
            products, orders, source = self.collected()
            products[0]['seller_custom_field'] = None
            products.append(dict(products[0], id='MLM2', title='Second dress'))
            return products, orders, source
        with patch.object(type(self.ui), '_screen_collect', collect):
            result = self.ui.screening_execute(preview['id'], preview['digest'])
            self.assertEqual(self.ui.screening_execute(preview['id'], preview['digest']), result)
        self.assertEqual(result['matched'], 2)
        for case_id in result['case_ids']:
            detail = self.ui.workbench_detail(case_id)
            self.assertEqual(len(detail['tasks']), 2)
            task = next(t for t in detail['tasks'] if t['state'] == 'succeeded')
            enhanced = next(t for t in detail['tasks'] if t['state'] == 'queued')
            self.assertEqual(enhanced['task_type'], 'product.facts')
            self.assertEqual(enhanced['snapshot_id'], detail['snapshot']['id'])
            self.assertEqual(self.env['meli.optimization.task'].browse(enhanced['id']).payload['screening_visual_enrichment'], preview['id'])
            self.assertEqual((task['task_type'], task['state']), ('product.facts', 'succeeded'))
            self.assertEqual(task['snapshot_id'], detail['snapshot']['id'])
            validate_result('product.facts', task['result'])
            facts = {row['name']: row['value'] for row in task['result']['facts']}
            self.assertEqual(facts, detail['snapshot']['payload'])
            self.assertIsNone(facts['seller_custom_field'], 'Missing SKU must remain unknown')
            self.assertNotIn('seller_sku', facts)
            self.assertEqual(task['result']['evidence'][0]['source'], 'snapshot:' + str(task['snapshot_id']))
            self.assertIn('external truth has not been verified', task['result']['uncertainties'][0])
            self.assertEqual(len(detail['artifacts']), 1)
            artifact = detail['artifacts'][0]
            self.assertEqual(artifact['payload'], task['result'])
            self.assertEqual(artifact['result_task_id'][0], task['id'])
            self.assertEqual(artifact['result_snapshot_id'][0], task['snapshot_id'])
            self.assertEqual(artifact['digest'], canonical_hash(task['result']))
            self.assertEqual(artifact['result_hash'], task['result_hash'])
            self.assertEqual(self.ui.workbench_archive(case_id, task['id'], task['result_hash']), artifact['id'])
            self.assertEqual(len(detail['events']), 1)
            self.assertEqual(detail['events'][0]['kind'], 'complete')
            self.assertEqual(detail['events'][0]['receipt']['execution'], 'local_snapshot')
            self.assertEqual(detail['events'][0]['receipt']['screening_id'], preview['id'])
            stored_task = self.env['meli.optimization.task'].browse(task['id'])
            self.assertFalse(stored_task.lease_token)
            self.assertEqual(stored_task.lease_epoch, 0)
            self.assertFalse(stored_task.claim(['product.facts']), 'Local facts must not enter the worker queue')
            self.assertFalse(self.env['meli.optimization.attempt'].search([('task_id', '=', task['id'])]))
            keyword_id = self.ui.workbench_task(case_id, 'research.keywords', {'facts_artifact_id': artifact['id'], 'site_id': 'MLM'})
            self.assertEqual(self.env['meli.optimization.task'].browse(keyword_id).payload['facts_artifact_id'], str(artifact['id']))

    def test_screening_visual_facts_auto_archive_is_idempotent(self):
        preview = self.preview()
        with patch.object(type(self.ui), '_screen_collect', self.collected):
            result = self.ui.screening_execute(preview['id'], preview['digest'])
        case = self.ui.browse(result['case_ids'])
        tasks = self.env['meli.optimization.task'].search([('case_id', '=', case.id), ('state', '=', 'queued')])
        self.assertEqual(len(tasks), 1)
        claim = tasks.claim(['product.facts'])
        from ..domain.facts import product_facts_from_snapshot
        body = product_facts_from_snapshot({'snapshot_id': tasks.snapshot_id.id, 'payload': tasks.snapshot_id.payload})
        tasks.complete(claim['lease_token'], claim['lease_epoch'], 'visual-complete', body)
        self.assertEqual(self.env['meli.optimization.artifact'].search_count([('result_task_id', '=', tasks.id)]), 1,
                         'Completing the worker task must automatically archive its result')
        tasks._run_derived()
        artifacts = self.env['meli.optimization.artifact'].search([('result_task_id', '=', tasks.id)])
        self.assertEqual(len(artifacts), 1)
        self.assertFalse(self.env['meli.optimization.task'].search([('case_id', '=', case.id), ('task_type', '=', 'research.keywords')]))

    def test_facts_archive_failure_rolls_back_entire_screening_and_retry(self):
        preview = self.preview()
        names = ('batch', 'case', 'snapshot', 'task', 'artifact', 'event')
        counts = {name: self.env['meli.optimization.' + name].search_count([]) for name in names}
        with patch.object(type(self.ui), '_screen_collect', self.collected):
            with patch.object(type(self.ui), 'workbench_archive', side_effect=ValidationError('forced archive failure')):
                with self.assertRaises(ValidationError):
                    self.ui.screening_execute(preview['id'], preview['digest'])
            for name in names:
                self.assertEqual(self.env['meli.optimization.' + name].search_count([]), counts[name], name)
            self.assertFalse(self.env['meli.optimization.screening'].browse(preview['id']).batch_id)
            result = self.ui.screening_execute(preview['id'], preview['digest'])
        self.assertEqual(len(self.ui.workbench_detail(result['case_ids'][0])['artifacts']), 1)

    def test_all_sizes_criteria_and_evidence_persisted(self):
        self.criteria.update(require_all_skus_in_stock=True, sales_max=1, stock_min=0)
        preview = self.preview()
        self.assertIn('every listed SKU', preview['semantics'])
        def collect(*args):
            return ([dict(id='MLM1', seller_id='9', site_id='MLM', title='Dress', variations=[dict(id='small', available_quantity=2, attribute_combinations=[dict(id='SIZE', value_name='S')]), dict(id='medium', available_quantity=1, attribute_combinations=[dict(id='SIZE', value_name='M')])])], [], dict(orders_complete=True, provider='isolated-test'))
        with patch.object(type(self.ui), '_screen_collect', collect):
            outcome = self.ui.screening_execute(preview['id'], preview['digest'])
        payload = self.ui.workbench_detail(outcome['case_ids'][0])['snapshot']['payload']
        self.assertTrue(payload['screening_criteria']['require_all_skus_in_stock'])
        self.assertEqual([row['size']['value_name'] for row in payload['sku_size_evidence']], ['S', 'M'])
        self.assertEqual(payload['sales_units'], 0)
        facts = self.ui.workbench_detail(outcome['case_ids'][0])['artifacts'][0]['payload']['facts']
        self.assertEqual(next(row['value'] for row in facts if row['name'] == 'sku_size_evidence'), payload['sku_size_evidence'])

    def test_execute_checkpoints_progress_without_exposing_private_cache(self):
        from ..domain.screening_resume import CollectionPending
        preview = self.preview()
        def collect(model, shop, criteria, checkpoint=None):
            if not checkpoint.get('responses'):
                checkpoint['responses'] = [{'path': '/users/me', 'query': [], 'data': {'id': 8}, 'read_started_at': datetime.now(timezone.utc).isoformat(), 'observed_at': datetime.now(timezone.utc).isoformat()}]
                raise CollectionPending()
            return self.collected()
        with patch.object(type(self.ui), '_screen_collect', collect):
            running = self.ui.screening_execute(preview['id'], preview['digest'])
            self.assertEqual(running['job_state'], 'running')
            self.assertNotIn('job_checkpoint', running)
            self.assertNotIn('job_checkpoint', self.ui.screening_history()[0]['outcome'])
            public = self.ui.env['meli.optimization.screening'].browse(preview['id'])
            self.assertNotIn('job_checkpoint', public.read(['outcome'])[0]['outcome'])
            with self.assertRaises(AccessError):
                public.read(['private_checkpoint'])
            result = self.ui.screening_execute(preview['id'], preview['digest'])
            self.assertEqual(result['matched'], 1)
            self.assertEqual(self.ui.screening_execute(preview['id'], preview['digest']), result)

    def test_concurrent_step_returns_progress_without_remote_call(self):
        from odoo import sql_db
        preview = self.preview()
        with sql_db.db_connect(self.env.cr.dbname).cursor() as other:
            other.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', [f"screen-step:{preview['id']}"])
            with patch.object(type(self.ui), '_screen_collect', side_effect=AssertionError('duplicate remote fetch')):
                state = self.ui.screening_execute(preview['id'], preview['digest'])
            self.assertEqual(state['code'], 'step_in_progress')
        with patch.object(type(self.ui), '_screen_collect', self.collected):
            self.assertEqual(self.ui.screening_execute(preview['id'], preview['digest'])['matched'], 1)

    def test_failed_collection_retries_fresh_without_duplicate_batch(self):
        from ..domain.screening import ScreeningCheckError
        preview = self.preview()
        checkpoints = []
        def collect(model, shop, criteria, checkpoint):
            checkpoints.append(dict(checkpoint))
            if len(checkpoints) == 1:
                checkpoint['responses'] = [{'unverified': True}]
                raise ScreeningCheckError('verify_products', 'product_details_changed', 'Product details changed between reads')
            return self.collected()
        with patch.object(type(self.ui), '_screen_collect', collect):
            failed = self.ui.screening_execute(preview['id'], preview['digest'])
            self.assertEqual(failed['job_state'], 'failed')
            self.assertEqual(failed['completed_reads'], 1)
            self.assertEqual(failed['diagnostic']['stage'], 'verify_products')
            self.assertEqual(failed['diagnostic']['code'], 'product_details_changed')
            self.assertTrue(failed['diagnostic']['at'])
            self.assertEqual(self.ui.screening_history()[0]['outcome'], failed)
            result = self.ui.screening_execute(preview['id'], preview['digest'])
        self.assertEqual(checkpoints[1], {'variant_schema':1})
        self.assertEqual(result['matched'], 1)

    def test_expired_checkpoint_fails_without_recollection_or_batch(self):
        from datetime import datetime, timedelta, timezone
        preview = self.preview()
        old = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
        row = self.env['meli.optimization.screening'].browse(preview['id'])
        row._set({'outcome': {'job_state': 'running', 'job_checkpoint': {'responses': [{'path': '/users/me', 'query': [], 'data': {'id': 8}, 'read_started_at': old, 'observed_at': old}]}}})
        with patch.object(type(self.ui), '_screen_collect', side_effect=AssertionError('expired checkpoint must not fetch')):
            failed = self.ui.screening_execute(preview['id'], preview['digest'])
        self.assertEqual(failed['code'], 'checkpoint_expired')
        self.assertFalse(row.batch_id)
        with patch.object(type(self.ui), '_screen_collect', self.collected):
            self.assertEqual(self.ui.screening_execute(preview['id'], preview['digest'])['matched'], 1)

    def test_final_restart_uses_last_actual_read_time(self):
        from datetime import datetime, timedelta, timezone
        preview = self.preview()
        observed = (datetime.now(timezone.utc) - timedelta(minutes=90)).isoformat()
        row = self.env['meli.optimization.screening'].browse(preview['id'])
        row._set({'outcome': {'job_state': 'running', 'job_checkpoint': {'variant_schema':1,'responses': [{'path': '/users/me', 'query': [], 'data': {'id': 8}, 'read_started_at': observed, 'observed_at': observed}]}}})
        with patch.object(type(self.ui), '_screen_collect', self.collected):
            result = self.ui.screening_execute(preview['id'], preview['digest'])
        self.assertEqual(result['observed_at'], observed)
        self.assertGreater(result['committed_at'], observed)

    def test_atomic_batch_rollback(self):
        preview = self.preview()
        count = self.env['meli.optimization.batch'].search_count([])
        with patch.object(type(self.ui), '_screen_collect', self.collected), patch.object(type(self.env['meli.optimization.snapshot']), 'create', side_effect=ValidationError('forced snapshot failure')):
            with self.assertRaises(ValidationError): self.ui.screening_execute(preview['id'], preview['digest'])
        self.assertEqual(self.env['meli.optimization.batch'].search_count([]), count)
        self.assertFalse(self.env['meli.optimization.screening'].browse(preview['id']).batch_id)

    def test_digest_and_company_boundary(self):
        preview = self.preview()
        with self.assertRaises(ValidationError): self.ui.screening_execute(preview['id'], 'wrong')
        company = self.env['res.company'].create({'name': 'Other screen company'})
        worker = self.env['res.users'].create({'name': 'Worker', 'login': 'screen-worker', 'company_id': company.id, 'company_ids': [(6, 0, company.ids)], 'group_ids': [(6, 0, [self.env.ref('meli_optimization.group_editor').id, self.env.ref('meli_bff.group_reader').id])]})
        with self.assertRaises(AccessError): self.ui.with_user(worker).with_context(allowed_company_ids=company.ids).screening_execute(preview['id'], preview['digest'])

    def test_live_provider_rejects_wrong_parent_token_before_search(self):
        from types import SimpleNamespace
        from ..domain.screening import ScreeningCheckError
        from ..models import screening
        with patch.object(type(self.shop), '_token', return_value='isolated-token'), patch.object(screening.transport, 'send', return_value=SimpleNamespace(status=200, json=lambda: {'id': 'wrong'})) as send:
            with self.assertRaises(ScreeningCheckError) as error:
                self.ui._screen_collect(self.shop, self.criteria)
            self.assertEqual((error.exception.stage, error.exception.code), ('authorization', 'seller_mismatch'))
            send.assert_called_once()
            self.assertEqual(send.call_args.args[1], '/users/me')

    def test_case_shop_link_cannot_cross_company(self):
        company = self.env['res.company'].create({'name': 'Foreign screening shop'})
        shop = self.env['meli.independent.store'].create({'name': 'Foreign', 'company_id': company.id})
        batch = self.env['meli.optimization.batch'].create({'name': 'Current company'})
        with self.assertRaises(AccessError):
            self.ui.create({'name': 'Forged ownership', 'batch_id': batch.id, 'shop_id': shop.id})


from datetime import timedelta
from odoo import fields
from odoo.tests import HttpCase


@tagged('post_install', '-at_install', 'optimization_http')
class ScreeningHTTPCase(HttpCase):
    def test_preview_execute_history_authenticated_transport(self):
        user = self.env['res.users'].create({'name': 'Screen HTTP', 'login': 'screen-http', 'group_ids': [(6, 0, [self.env.ref(g).id for g in ('meli_bff.group_reader', 'meli_optimization.group_editor', 'meli_oerp.group_mercadolibre_manager')])]})
        key = self.env['res.users.apikeys'].with_user(user).sudo()._generate('rpc', 'test only', fields.Datetime.now() + timedelta(hours=1))
        headers = {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'}
        shop = self.env['meli.independent.store'].create({'name': 'Screen HTTP shop', 'seller_id': '8', 'marketplace_seller_id': '9', 'site': 'MLM'})
        criteria = dict(site_id='MLM', timezone='America/Mexico_City', start='2026-11-01T00:00:00-06:00', end='2026-11-08T00:00:00-06:00', sales_max=2, stock_min=10, sales_policy='paid_gross_units')
        preview = self.url_open('/api/meli/optimization/screening/preview', json=dict(shop_id=shop.id, request_key='http-stable', criteria=criteria), headers=headers)
        self.assertEqual(preview.status_code, 200, preview.text)
        row = preview.json()['data']
        path = f"/api/meli/optimization/screening/{row['id']}/execute"
        wrong = self.url_open(path, json={'digest': 'changed'}, headers=headers)
        self.assertEqual(wrong.status_code, 409, wrong.text)
        def collect(*args):
            from ..domain.screening_resume import CollectionPending
            if not args[-1].get('responses'):
                args[-1]['responses'] = [{'path': '/users/me', 'query': [], 'data': {'id': 8}, 'read_started_at': datetime.now(timezone.utc).isoformat(), 'observed_at': datetime.now(timezone.utc).isoformat()}]
                raise CollectionPending()
            return ([dict(id='MLM1', seller_id='9', site_id='MLM', title='Dress', available_quantity=20, variations=[])], [], dict(orders_complete=True, provider='isolated-test'))
        with patch.object(type(self.env['meli.optimization.case']), '_screen_collect', collect):
            pending = self.url_open(path, json={'digest': row['digest']}, headers=headers)
            self.assertEqual(pending.json()['data']['job_state'], 'running')
            self.assertNotIn('job_checkpoint', pending.text)
            executed = self.url_open(path, json={'digest': row['digest']}, headers=headers)
        self.assertEqual(executed.status_code, 200, executed.text)
        self.assertEqual(executed.json()['data']['matched'], 1)
        history = self.url_open('/api/meli/optimization/screening/history', data='{}', headers=headers)
        self.assertEqual(history.status_code, 200, history.text)
        self.assertEqual(history.json()['data'][0]['batch_id'], executed.json()['data']['batch_id'])
