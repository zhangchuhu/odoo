"""Authenticated, idempotent automatic screening. External reads precede DB locks."""
import logging
import re
from datetime import datetime, timezone
from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError, UserError
from odoo.addons.meli_bff.service import authorize
from odoo.addons.meli_bff.protocol import Operation
from odoo.addons.meli_platform_adapter import transport
from .optimization import PREFIX, ExactJson, bounded
from ..domain import product_facts_from_snapshot, validate_result
from ..domain.screening_resume import ReplayReads, CollectionPending, CheckpointExpired, observation_window, bind_mx
from ..domain.screening import (
    ScreeningCheckError, collect_shop, normalize_item_tags, parse_criteria,
    screen_products, screening_check, sku_size, timestamp, collect_mx, mx_criteria, screen_mx,
)
from ..domain.image_publish import resolve_target
from ..domain.variant_groups import traditional_groups, bind_site_variations

_logger = logging.getLogger(__name__)


def result_line(item_id, variant, stock, disposition, case_id=False, *, historical_position=None):
    members = sorted(variant['variant_ids']) if variant else []
    identity = [item_id, members] if historical_position is None else ['legacy', historical_position]
    return {
        'line_key': bounded(identity),
        'item_id': item_id,
        'variant_label': variant['label'] if variant else '',
        'variant_ids': members,
        'stock': stock if type(stock) is int else 0,
        'stock_known': type(stock) is int,
        'disposition': disposition,
        'case_id': case_id,
    }


def result_counts(dispositions, diagnostics):
    created = dispositions.count('created')
    unresolved = dispositions.count('unresolved')
    listed = dispositions.count('listed')
    return dict(matched=len(dispositions), created=created, existing=len(dispositions) - created - listed,
                **({'listed': listed} if listed else {}),
                unresolved=unresolved, diagnostics=diagnostics)


class Screening(models.Model):
    _name = PREFIX + 'screening'
    _inherit = PREFIX + 'protected'
    _description = 'Immutable shop screening request and outcome'
    _internal_only = True
    shop_id = fields.Many2one('meli.independent.store', required=True, ondelete='restrict', index=True)
    request_key = fields.Char(required=True)
    seller_id = fields.Char(required=True)
    criteria = ExactJson(required=True)
    digest = fields.Char(required=True)
    batch_id = fields.Many2one(PREFIX + 'batch', ondelete='restrict')
    outcome = ExactJson()
    private_checkpoint = ExactJson(groups='base.group_system', copy=False)

    def init(self):
        # Migrate only in-flight legacy observations. Final results are unchanged.
        self.env.cr.execute("""
            UPDATE meli_optimization_screening
               SET private_checkpoint=outcome->'job_checkpoint', outcome=outcome-'job_checkpoint'
             WHERE outcome ? 'job_checkpoint' AND private_checkpoint IS NULL
        """)
    _identity = models.Constraint('UNIQUE(company_id, shop_id, request_key)', 'Screening request already exists')


class ScreeningWorkbench(models.Model):
    _inherit = PREFIX + 'case'
    shop_id = fields.Many2one('meli.independent.store', readonly=True, ondelete='restrict', index=True)

    @api.model_create_multi
    def create(self, vals_list):
        for values in vals_list:
            shop_id = values.get('shop_id', self.env.context.get('default_shop_id'))
            if shop_id:
                shop = self.env['meli.independent.store'].browse(shop_id).exists()
                if not shop or shop.company_id != self.env.company:
                    raise AccessError('商品的店铺归属必须与优化公司一致')
                shop.check_access('read')
                if shop.account_type == 'local':
                    raise AccessError('本土店只支持筛选清单，尚未开放优化和发布')
        return super().create(vals_list)

    def _screen_shop(self, shop_id):
        # CBT-only consumers (gallery, variants, imports) must opt in explicitly.
        shop = self._read_screen_shop(shop_id)
        if shop.account_type == 'local':
            raise AccessError('本土店只支持商品和订单只读筛选')
        return shop

    def _read_screen_shop(self, shop_id):
        self._authorize()
        shop = authorize(self.env, Operation('shop', 'GET', int(shop_id)))
        if shop.account_type == 'local':
            if shop.company_id != self.env.company or shop.site != 'MLM':
                raise AccessError('本土店铺归属或站点不符')
            try:
                shop._mx_read_guard('screening')
            except UserError as exc:
                raise AccessError('本土店尚未启用只读筛选') from exc
            if not shop.sudo()._usable():
                raise ValidationError('本土店尚未同步有效凭据')
            return shop
        if not all(re.fullmatch(r'[1-9][0-9]{0,19}', value or '') for value in (shop.seller_id, shop.marketplace_seller_id)):
            raise ValidationError('店铺缺少已验证的站点 Seller ID')
        return shop

    @api.model
    def screening_preview(self, shop_id, request_key, criteria):
        if isinstance(request_key, str) and request_key.startswith('multi.'):
            raise ValidationError('批量预览请使用批量筛选入口')
        return self._screening_preview(shop_id, request_key, criteria)

    def _screening_preview(self, shop_id, request_key, criteria):
        shop = self._read_screen_shop(shop_id)
        local = shop.account_type == 'local'
        seller = shop._effective_seller_id()
        if not isinstance(request_key, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', request_key):
            raise ValidationError('稳定 request_key 必须为 1–128 位字母、数字或 _.:-')
        self.env.cr.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', [f'screen:{shop.company_id.id}:{shop.id}:{request_key}'])
        model = self.env[PREFIX + 'screening'].with_company(shop.company_id)
        existing = model.search([('shop_id', '=', shop.id), ('request_key', '=', request_key)], limit=1)
        try:
            if local:
                if existing and isinstance(criteria, dict) and 'end' not in criteria:
                    criteria = dict(criteria, end=existing.criteria['end'])
                criteria = mx_criteria(criteria, datetime.now(timezone.utc))
            else:
                criteria = parse_criteria(criteria)
            if criteria['site_id'] != shop.site or ('end' in criteria and timestamp(criteria['end']) > datetime.now(timezone.utc)):
                raise ValueError('Shop site mismatch or future sales window')
        except (ValueError, TypeError, KeyError, OverflowError) as exc:
            raise ValidationError(str(exc)) from exc
        digest = bounded(dict(criteria=criteria, shop_id=shop.id, seller_id=seller, company_id=shop.company_id.id))
        if existing and existing.digest != digest:
            raise ValidationError('同一请求身份不可改变筛选条件，请使用新的 request_key')
        row = existing or model._append(dict(company_id=shop.company_id.id, shop_id=shop.id, seller_id=seller, request_key=request_key, criteria=criteria, digest=digest))
        if local:
            semantics = ('listing available_quantity >= stock_min AND distinct paid order IDs per listing '
                         'in [start,end) UTC <= orders_max; read-only list, no publication')
        elif 'sales_max' in criteria:
            semantics = ('product sales_units <= sales_max AND sum(each picture-variant group SKU available_quantity) >= stock_min; '
                         'paid orders created in [start,end); cancellations excluded, returns/refunds not deducted')
        else:
            semantics = 'sum(each picture-variant group SKU available_quantity) >= stock_min; orders are not read'
        semantics += '; unknown excluded'
        if criteria.get('require_all_skus_in_stock'):
            semantics += ('; every listed SKU in the group has verified SIZE and stock > 0; '
                          'no variations requires explicit one-size; unlisted intended sizes are not inferred')
        return dict(id=row.id, digest=row.digest, shop_id=shop.id, company_id=shop.company_id.id, seller_id=row.seller_id,
            criteria=row.criteria, semantics=semantics,
            execute_tool='optimization_screen_execute', batch_id=row.batch_id.id or None)

    def _screen_reader(self, shop, checkpoint=None):
        with screening_check('authorization', 'shop_token_unavailable', 'The shop token could not be read'):
            token = self._screen_run_token(shop) if self.env.context.get('_screening_run') else shop._token()
        def get(path, query=()):
            if path == '/users/me' or path == '/marketplace/users/' + shop.seller_id:
                stage = 'authorization'
            elif path == '/marketplace/orders/search':
                stage = 'order_search'
            elif path.startswith('/marketplace/orders/'):
                stage = 'order_details'
            elif path.endswith('/items/search'):
                stage = 'listing_search'
            else:
                stage = 'parent_details' if path.startswith('/marketplace/items/CBT') else 'product_details'
            if checkpoint is not None:
                checkpoint['stage'] = stage
            try:
                response = transport.send('GET', path, token=token, query=query, timeout=30)
            except (OSError, transport.BffError) as exc:
                raise ScreeningCheckError(stage, 'platform_request_failed', 'Platform request could not be completed',
                                          {'exception_type': type(exc).__name__}) from exc
            if not 200 <= response.status < 300:
                status = response.status
                details = {'http_status': status}
                for key, value in getattr(response, 'headers', ()) or ():
                    if key.lower() == 'retry-after':
                        from email.utils import parsedate_to_datetime
                        try:
                            delay = int(value) if value.isdecimal() else int(
                                (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()) + 1
                            if 0 < delay < 2147483647:
                                details['retry_after'] = delay
                        except (ValueError, TypeError, OverflowError):
                            pass
                response.close()
                raise ScreeningCheckError(stage, 'platform_http_error', f'Platform returned HTTP {status}', details)
            with screening_check(stage, 'invalid_platform_response', 'Platform response could not be decoded'):
                try:
                    if path.endswith('/attributes'):
                        try:
                            return response.peek_json_array()
                        finally:
                            response.close()
                    return response.json()
                except transport.BffError as exc:
                    raise ScreeningCheckError(stage, 'invalid_platform_response', 'Platform response could not be decoded',
                                              {'exception_type': type(exc).__name__}) from exc
        if checkpoint is not None:
            get = ReplayReads(checkpoint, get).get
        return get

    def _screen_verify_identity(self, shop, get):
        identity = get('/users/me')
        if str(identity.get('id')) != shop.seller_id:
            raise ScreeningCheckError('authorization', 'seller_mismatch', '授权令牌与店铺主 Seller 不匹配')
        mapping = get('/marketplace/users/' + shop.seller_id)
        markets = mapping.get('marketplaces')
        if str(mapping.get('user_id')) != shop.seller_id or not isinstance(markets, list):
            raise ScreeningCheckError('authorization', 'invalid_site_mapping', '无法验证店铺主账户与站点映射')
        matches = [m for m in markets if isinstance(m, dict) and str(m.get('user_id')) == shop.marketplace_seller_id
            and m.get('site_id') == shop.site and (not shop.logistic_type or m.get('logistic_type') == shop.logistic_type)]
        if len(matches) != 1:
            raise ScreeningCheckError('authorization', 'site_mapping_changed', '站点 Seller、站点或物流映射已改变')

    def _screen_collect(self, shop, criteria, checkpoint=None):
        if shop.account_type == 'local':
            try:
                client = shop._mx_client('screening')
            except UserError as exc:
                raise AccessError('本土店尚未同步有效凭据') from exc
            if checkpoint is not None:
                bind_mx(checkpoint, shop.company_id.id, shop.id, shop.seller_id, criteria)
                read = client._read

                def fetch(path, query):
                    if path == '/users/me':
                        checkpoint['stage'] = 'authorization'
                    elif path.startswith('/orders/'):
                        checkpoint['stage'] = 'order_search' if path == '/orders/search' else 'order_details'
                    else:
                        checkpoint['stage'] = 'listing_search' if path.endswith('/items/search') else 'product_details'
                    return read(path, query)

                client._read = ReplayReads(checkpoint, fetch).get
            return collect_mx(client, criteria)
        get = self._screen_reader(shop, checkpoint)
        self._screen_verify_identity(shop, get)
        products,orders,source=collect_shop(get, shop.marketplace_seller_id, criteria)
        product_criteria=dict(criteria,require_all_skus_in_stock=False)
        with screening_check('apply_criteria', 'invalid_screening_evidence', 'Sales or inventory evidence could not be evaluated'):
            matched={p['id'] for p in screen_products(products,orders,product_criteria,shop.marketplace_seller_id,source.get('orders_complete'))['matches']}
        verified=[]
        for product in products:
            if product['id'] not in matched:continue
            try:
                parent_id=product.get('cbt_item_id')
                if not isinstance(parent_id,str) or not re.fullmatch(r'CBT[0-9]+',parent_id):raise ValueError('缺少母商品身份')
                parent=normalize_item_tags(get('/marketplace/items/'+parent_id))
                target=resolve_target(product,parent,product['id'],shop.site,shop.seller_id,shop.marketplace_seller_id,shop.logistic_type)
                if target['model']!='traditional':raise ValueError('User Product 图片变体尚未核验')
                groups=traditional_groups(parent)
                if any(not g['selectable'] for g in groups):raise ValueError('图片变体归属不完整')
                if product.get('variations') or parent.get('variations'):
                    groups=bind_site_variations(groups,product.get('variations'))
                else:
                    quantity=product.get('available_quantity')
                    groups[0]['stock']=quantity if type(quantity) is int and quantity>=0 else None
                product['_verified_variant_groups']=groups
                product['_verified_parent_id']=parent_id
                verified.append((product,parent_id,parent))
            except ScreeningCheckError:
                raise
            except (ValueError,TypeError,KeyError) as exc:
                product['_variant_error']=str(exc)[:300]
        for product,parent_id,previous_parent in verified:
            if normalize_item_tags(get('/marketplace/items/'+parent_id)) != previous_parent:
                product.pop('_verified_variant_groups',None)
                product['_variant_error']='母商品变体或图片在采集期间发生变化'
        source['variant_groups_checked']=True
        return products,orders,source

    @api.model
    def screening_execute(self, preview_id, digest):
        self._authorize()
        if self.env[PREFIX + 'screening.run.line'].sudo().search_count([('screening_id', '=', int(preview_id))]):
            raise AccessError('批量筛选必须先确认，由后台统一执行')
        outcome = self._screening_execute_step(preview_id, digest)
        if not outcome.get('read_only'):
            return outcome
        # The authorized caller may inspect the frozen list. Company-wide
        # optimization history only stores a summary, never the per-item counts.
        lines = self.env[PREFIX + 'screening.line'].sudo().search([
            ('screening_id', '=', int(preview_id)), ('company_id', '=', self.env.company.id),
            ('disposition', '=', 'listed'),
        ], order='id')
        return dict(outcome, items=[dict(item_id=line.item_id, stock=line.stock,
                                         order_count=line.order_count, sales_units=line.sales_units)
                                    for line in lines])

    def _screening_execute_step(self, preview_id, digest, *, run_line=None):
        self._authorize()
        row = self.env[PREFIX + 'screening'].browse(int(preview_id)).exists()
        if not row:
            raise AccessError('筛选预览不存在或无权访问')
        row._authorize()
        shop = self._read_screen_shop(row.shop_id.id)
        local = shop.account_type == 'local'
        if (row.company_id != shop.company_id or row.seller_id != shop._effective_seller_id()
                or row.criteria['site_id'] != shop.site or local != ('orders_max' in row.criteria)):
            raise AccessError('店铺归属或授权已改变，请重新预览')
        if digest != row.digest:
            raise ValidationError('请先展示解析后的预览，并传入原始 digest')
        if row.batch_id:
            return row.outcome
        # One bounded read per step. Nonblocking cross-process lock prevents
        # duplicate fetches; no detached work survives the HTTP request.
        self.env.cr.execute('SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))', [f'screen-step:{row.id}'])
        if not self.env.cr.fetchone()[0]:
            return {'preview_id': row.id, 'job_state': 'running', 'code': 'step_in_progress', 'resume_action': 'execute_same_preview'}
        row.invalidate_recordset()
        if row.batch_id:
            return row.outcome
        previous = row.outcome if isinstance(row.outcome, dict) else {}
        checkpoint = {}
        if previous.get('job_state') == 'running':
            checkpoint = row.sudo().private_checkpoint or previous.get('job_checkpoint', {})
        started = previous.get('started_at') if checkpoint else datetime.now(timezone.utc).isoformat()
        try:
            if checkpoint.get('responses') and checkpoint.get('variant_schema') != 1:
                raise CheckpointExpired('旧检查点不包含变体图片身份')
            checkpoint['variant_schema']=1
            observation_window(checkpoint)
            collector = self.with_context(_screening_run=True) if run_line else self
            products, orders, source = collector._screen_collect(shop, row.criteria, checkpoint)
            window = observation_window(checkpoint)
            source = dict(source, collection_started_at=started, **{k: v for k, v in window.items() if k != 'collection_started_at'})
            source['collection_started_at'] = window.get('collection_started_at', started)
            criteria_for_products=dict(row.criteria,require_all_skus_in_stock=False) if source.get('variant_groups_checked') else row.criteria
            evaluate = screen_mx if local else screen_products
            result = evaluate(products, orders, criteria_for_products, row.seller_id, source.get('orders_complete'))
            if source.get('variant_groups_checked'):
                expanded=[]
                filter_sales = 'sales_max' in row.criteria
                for product in result['matches']:
                    groups=product.get('_verified_variant_groups')
                    if not isinstance(groups,list) or not groups:
                        result['unknown'].append({'item_id':product['id'],'reason':'variant_identity_unverified','detail':product.get('_variant_error') or '变体身份不可核验'})
                        continue
                    for group in groups:
                        if group.get('stock') is None:
                            result['unknown'].append({'item_id':product['id'],'reason':'variant_stock_unknown','detail':group['label']});continue
                        if group['stock'] < row.criteria['stock_min']:continue
                        child={k:v for k,v in product.items() if not k.startswith('_')}
                        child['available_quantity']=group['stock']
                        if filter_sales:
                            child['sales_scope']='product'
                        child['variations']=[v for v in product['variations'] if str(v.get('id')) in group.get('site_variant_ids',[])]
                        if row.criteria.get('require_all_skus_in_stock'):
                            members=child['variations'] or [product]
                            evidence=[]
                            for sku in members:
                                size=sku_size(sku,one_size=not child['variations'])
                                qty=sku.get('available_quantity')
                                if size is None or type(qty) is not int or qty<0:break
                                evidence.append({'sku_id':str(sku['id']),'size':size,'available_quantity':qty})
                            if len(evidence)!=len(members):
                                result['unknown'].append({'item_id':product['id'],'reason':'variant_size_unknown','detail':group['label']});continue
                            if any(x['available_quantity']==0 for x in evidence):continue
                            child['sku_size_evidence']=evidence
                        child['pictures']=[{'id':p,'secure_url':u} for p,u in zip(group['picture_ids'],group['picture_urls'])]
                        child['thumbnail']=group['picture_urls'][0] if group['picture_urls'] else None
                        child['_variant_scope']={'model':'traditional','parent_id':product['_verified_parent_id'],'key':group['key'],
                            'label':group['label'],'variant_ids':group['variant_ids'],'site_variant_ids':group.get('site_variant_ids',[]),
                            'picture_ids':group['picture_ids'],'sizes':group['sizes'],'attribute_signature':group.get('attribute_signature')}
                        expanded.append(child)
                result['matches']=expanded
        except CheckpointExpired:
            state = {'preview_id': row.id, 'job_state': 'failed', 'code': 'checkpoint_expired',
                'message': '采集观察已超过 2 小时，或旧检查点缺少可信读取时间；未创建批次。再次执行同一预览才会重新采集。', 'resume_action': 'execute_same_preview_recollects'}
            row._set({'outcome': state})
            row.sudo()._set({'private_checkpoint': None})
            return state
        except CollectionPending:
            state = {'preview_id': row.id, 'job_state': 'running', 'completed_reads': len(checkpoint.get('responses', [])), 'started_at': started,
                'resume_action': 'execute_same_preview', 'stage': checkpoint.get('stage')}
            row._set({'outcome': state})
            row.sudo()._set({'private_checkpoint': checkpoint})
            return state
        except (ValueError, TypeError, KeyError, AttributeError, ValidationError, transport.BffError) as exc:
            # Discard incomplete observations. Retrying recollects the same frozen
            # window with fresh reads; no partial result can be mistaken for zero.
            error = exc if isinstance(exc, ScreeningCheckError) else ScreeningCheckError(
                'evaluate', 'screening_evaluation_failed', 'Screening evidence could not be evaluated',
                {'exception_type': type(exc).__name__})
            diagnostic = {'at': datetime.now(timezone.utc).isoformat(), 'stage': error.stage,
                          'code': error.code, 'message': str(error), 'details': error.details}
            completed_reads = len(checkpoint.get('responses', []))
            _logger.warning('Screening preview %s shop %s failed after %s reads: %s',
                            row.id, shop.id, completed_reads, diagnostic)
            state = {'preview_id': row.id, 'job_state': 'failed', 'code': 'collection_failed',
                'completed_reads': completed_reads, 'diagnostic': diagnostic,
                'message': '完整销售/库存证据不可验证；未创建批次。核验账户权限或数据变化后重试原预览。', 'resume_action': 'execute_same_preview_recollects'}
            row._set({'outcome': state})
            row.sudo()._set({'private_checkpoint': None})
            return state
        observed_at = window.get('observed_at', datetime.now(timezone.utc).isoformat())
        committed_at = datetime.now(timezone.utc).isoformat()
        with self.env.cr.savepoint():
            row._lock()
            if row.batch_id:
                return row.outcome
            # Authorization is rechecked at the persistence boundary.
            self._read_screen_shop(shop.id)
            if run_line or local:
                # Detect a binding change committed during the remote read.
                self.env.cr.execute('SELECT id FROM meli_independent_store WHERE id=%s FOR SHARE', [shop.id])
                shop.invalidate_recordset()
                if run_line:
                    self._check_screen_line(run_line)
                if local and (shop.account_type != 'local' or shop.seller_id != row.seller_id
                              or shop.company_id != row.company_id):
                    raise AccessError('本土店绑定已改变')
            scoped = self.with_company(shop.company_id)
            batch = self.env[PREFIX + 'batch'].with_company(shop.company_id).create({'name': f'自动筛选 · {shop.name} · {row.request_key}'})
            cases = []
            lines = []
            for product in result['matches']:
                if local:
                    line = result_line(product['id'], None, product['available_quantity'], 'listed')
                    lines.append(dict(line, listing_title=product.get('title'), order_count=product['order_count'],
                                      sales_units=product['sales_units']))
                    continue
                scope=product.get('_variant_scope')
                if scope:
                    fence=f'{shop.company_id.id}:{shop.id}:{product["id"]}'
                    self.env.cr.execute('''INSERT INTO meli_optimization_variant_creation_fence (target_key,version) VALUES (%s,1)
                        ON CONFLICT (target_key) DO UPDATE SET version=meli_optimization_variant_creation_fence.version+1''',[fence])
                    existing=scoped.sudo().search([('company_id','=',shop.company_id.id),('shop_id','=',shop.id),('variant_item_id','=',product['id'])])
                    members=set(scope['variant_ids'])
                    overlaps = existing.filtered(lambda c: bool(members.intersection(c.variant_members or []))
                                                 or (not members and c.variant_members == []))
                    if overlaps:
                        exact = len(overlaps) == 1 and set(overlaps.variant_members or []) == members
                        lines.append(result_line(product['id'], scope, product['available_quantity'],
                                                 'existing' if exact else 'unresolved',
                                                 overlaps.id if exact else False))
                        continue
                case = scoped.create({'name': product['id'] + (' · '+scope['label'] if scope else '') + ' · ' + str(product.get('title') or ''), 'batch_id': batch.id, 'shop_id': shop.id})
                if scope:
                    identity=bounded({'company_id':shop.company_id.id,'shop_id':shop.id,'item_id':product['id'],'members':scope['variant_ids']})
                    case._set({'variant_identity':identity,'variant_item_id':product['id'],'variant_members':scope['variant_ids']})
                payload = dict({k:v for k,v in product.items() if not k.startswith('_')}, item_id=product['id'], shop=shop.name, shop_id=shop.id, company_id=shop.company_id.id,
                    seller_id=row.seller_id, source=source, observed_at=observed_at, screening_criteria=row.criteria,
                    screening_id=row.id, screening_digest=row.digest, value_status='known' if product.get('available_quantity') is not None else 'unknown')
                if scope:payload['variant_scope']=scope
                snapshots=self.env[PREFIX + 'snapshot'].with_company(shop.company_id)
                if scope:
                    from .variant_workbench import _VARIANT_SNAPSHOT_GUARD
                    snapshots=snapshots.with_context(_variant_snapshot_guard=_VARIANT_SNAPSHOT_GUARD)
                snapshot = snapshots.create({'case_id': case.id, 'payload': payload})
                # Local observation arrangement is part of persistence, not a
                # provider job. Use the same builder and checked archival as the
                # manual worker flow, without claiming a worker lease.
                task_id = scoped.workbench_task(case.id, 'product.facts', {})
                task = self.env[PREFIX + 'task'].browse(task_id)
                facts = product_facts_from_snapshot({'snapshot_id': snapshot.id, 'payload': snapshot.payload})
                validate_result('product.facts', facts)
                result_hash = bounded(facts)
                task._transition('running')
                task._set({'result': facts})
                task._transition('succeeded')
                receipt = {'task_id': task.id, 'submission_key': 'screening-facts',
                    'state': 'succeeded', 'accepted': True, 'execution': 'local_snapshot', 'screening_id': row.id}
                self.env[PREFIX + 'event']._append({'company_id': shop.company_id.id, 'task_id': task.id,
                    'submission_key': 'screening-facts', 'kind': 'complete', 'payload': facts,
                    'digest': bounded({'body': facts, 'execution': 'local_snapshot', 'screening_id': row.id}),
                    'receipt': receipt, 'worker_uid': self.env.uid})
                scoped.workbench_archive(case.id, task.id, result_hash)
                # Preserve immediately usable observations while a separate
                # queued task enriches this exact immutable snapshot with vision.
                self.env[PREFIX + 'task'].with_company(shop.company_id).create({
                    'case_id': case.id, 'snapshot_id': snapshot.id,
                    'task_type': 'product.facts', 'payload': {
                        'schema_version': '1', 'product_snapshot_id': str(snapshot.id),
                        'screening_visual_enrichment': row.id,
                    },
                })
                cases.append(case.id)
                lines.append(result_line(product['id'], scope, product.get('available_quantity'), 'created', case.id))
            row._save_result_list(lines, 'saved')
            outcome = dict(preview_id=row.id, batch_id=batch.id, case_ids=cases, matched=len(cases), result_list_counts=result_counts([line['disposition'] for line in lines], len(result['unknown'])), unknown=result['unknown'], evaluated=result['evaluated'], source=source, observed_at=observed_at, committed_at=committed_at)
            if local:
                outcome.update(matched=len(lines), read_only=True)
            bounded(outcome)
            row._set({'batch_id': batch.id, 'outcome': outcome})
            row.sudo()._set({'private_checkpoint': None})
            return outcome

    @api.model
    def screening_history(self):
        self._authorize('worker')
        return [{'id': r.id, 'shop_id': r.shop_id.id, 'criteria': r.criteria, 'digest': r.digest, 'batch_id': r.batch_id.id or None, 'outcome': {k: v for k, v in (r.outcome or {}).items() if k != 'job_checkpoint'}}
            for r in self.env[PREFIX + 'screening'].search([('request_key', 'not like', 'multi.%')], order='id desc', limit=100)]
