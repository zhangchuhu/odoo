"""Session-authenticated operations facade. Never returns worker leases or credentials."""
import re
from ..domain.review_issues import review_issues
from ..domain.operator_progress import public_gallery_progress, public_progress
from ..domain.storefront_links import screening_storefront_url
from datetime import datetime, timezone
from odoo.addons.meli_platform_adapter import transport
from ..domain.title_suggestions import STRATEGY
from ..domain.media_store import public_urls
from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from .optimization import PREFIX, bounded
from ..domain import canonical_hash, global_pool, validate_result
from odoo.addons.meli_bff import service as bff_service
from odoo.addons.meli_bff.protocol import Operation

_PATROL_APPROVAL = object()

TASK_INPUTS = {
    'product.facts': [], 'research.keywords': ['facts_artifact_id', 'site_id'],
    'research.bestseller': ['facts_artifact_id', 'keywords_artifact_id', 'site_id'],
    'gallery.collect': ['reference_item_id', 'selected_variant'],
    'title.generate': ['facts_artifact_id', 'keywords_artifact_id', 'language'],
    'image.generate': ['source_artifact_ids', 'target_artifact_id', 'generation_plan_id'],
    'image.qc': ['image_artifact_id', 'generation_plan_id'],
}


def ranked_public_result(result, company, task, snapshot):
    if not isinstance(result,dict) or 'ranking_manifest' not in result:
        return result
    manifest = result['ranking_manifest']
    if (manifest['company'],manifest['task'],manifest['snapshot']) != (company,task,snapshot):
        return False
    public = {key:result[key] for key in ('status','reason','homepage_gallery_counts','strategy') if key in result}
    public['ranked'] = True
    from ..domain import homepage_selection as hp
    if hp.enabled(manifest):
        public['decision_count'] = manifest.get('decision_count',len(manifest.get('decisions',{})))
    if any(i.get('admission') == 'reserve' for i in result['candidates']):
        reserve = sum(i.get('admission') == 'reserve' for i in result['candidates'])
        public['admissions'] = dict(regular=len(result['candidates'])-reserve,reserve=reserve)
    public['candidates'] = [{key:value for key,value in item.items()
                             if key not in ('photo_sha256','screenshot_sha','first_seen')}
                            for item in result['candidates']]
    return public


class OperationsWorkbench(models.Model):
    _inherit = PREFIX + 'case'

    title_flow_snapshot_id = fields.Many2one(PREFIX + 'snapshot', readonly=True, ondelete='restrict')

    title_flow_strategy = fields.Char(readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        if 'default_title_flow_snapshot_id' in self.env.context or any('title_flow_snapshot_id' in v for v in vals_list):
            raise AccessError('Title flow is server managed')
        return super().create(vals_list)

    @api.model
    def workbench_title_flow(self, case_id):
        case = self._wb_case(case_id, True)
        case._lock()
        snapshot = self._wb_snapshot(case)
        if not snapshot:
            raise ValidationError('需要商品快照')
        if snapshot.payload.get('site_id') != 'MLM':
            raise ValidationError('标题流程暂仅支持已确认的墨西哥站点 MLM')
        case._set({'title_flow_snapshot_id': snapshot.id, 'title_flow_strategy': STRATEGY})
        task = case._title_flow_advance()
        return {'task_id': task.id if task else False, 'stage': task.task_type if task else 'complete'}

    def _mlm_title_limits(self, snapshot):
        payload = snapshot.payload
        # The completion worker reads only the store already bound to the locked case.
        shop = self.shop_id or self._gallery_shop(self, payload)
        if shop.company_id != self.company_id or shop.site != 'MLM':
            raise ValidationError('店铺与当前商品公司或站点不匹配')
        item_id = payload.get('item_id') or payload.get('id')
        if not isinstance(item_id, str) or not re.fullmatch(r'MLM[0-9]+', item_id):
            raise ValidationError('无法确认标题类目对应的站点商品')
        token = shop._token()
        def read(path):
            response = transport.send('GET', path, token=token, query=(), timeout=12)
            try:
                if response.status not in (200, 206):
                    raise ValidationError('标题类目读取失败，请重试一键标题优化')
                return response.json()
            finally:
                response.close()
        item = read('/marketplace/items/' + item_id)
        category = item.get('category_id')
        if (item.get('id') != item_id or item.get('site_id') != 'MLM'
                or str(item.get('seller_id')) != str(shop.marketplace_seller_id)
                or not isinstance(category, str) or not re.fullmatch(r'MLM[0-9]+', category)):
            raise ValidationError('商品身份或墨西哥站类目无法确认')
        data = read('/categories/' + category)
        limit = (data.get('settings') or {}).get('max_title_length')
        if data.get('id') != category or type(limit) is not int or limit <= 0:
            raise ValidationError('类目标题长度上限缺失，请重试一键标题优化')
        return {'max_title_length': limit, 'title_category_id': category,
                'limit_source': '/categories/' + category,
                'limit_observed_at': datetime.now(timezone.utc).isoformat()}

    def _title_flow_advance(self):
        self.ensure_one()
        self._lock()
        snap = self._wb_snapshot(self)
        if not snap or self.title_flow_snapshot_id != snap:
            return self.env[PREFIX + 'task']
        tasks = self.env[PREFIX + 'task'].sudo().search([('case_id', '=', self.id), ('snapshot_id', '=', snap.id)], order='id desc')
        artifacts = self.env[PREFIX + 'artifact'].sudo()
        prior = {}
        for kind in ('product.facts', 'research.keywords', 'title.generate'):
            existing = tasks.filtered(lambda t: t.task_type == kind)
            if kind != 'product.facts':
                existing = existing.filtered(lambda t: t.payload.get('title_strategy') == (self.title_flow_strategy or None))
            if kind == 'research.keywords' and prior.get('product.facts'):
                existing = existing.filtered(lambda t: t.payload.get('facts_artifact_id') == str(prior['product.facts']))
            if kind == 'title.generate' and prior.get('research.keywords'):
                existing = existing.filtered(lambda t: t.payload.get('facts_artifact_id') == str(prior['product.facts']) and t.payload.get('keywords_artifact_id') == str(prior['research.keywords']))
            task = existing[:1]
            if not task:
                payload = {'schema_version': '1'}
                if kind == 'product.facts': payload['product_snapshot_id'] = str(snap.id)
                elif kind == 'research.keywords': payload.update(facts_artifact_id=str(prior['product.facts']), site_id=snap.payload['site_id'])
                else: payload.update(facts_artifact_id=str(prior['product.facts']), keywords_artifact_id=str(prior['research.keywords']), language='es-MX')
                if kind != 'product.facts' and self.title_flow_strategy:
                    payload['title_strategy'] = self.title_flow_strategy
                    if kind == 'title.generate':
                        payload.update(self._mlm_title_limits(snap))
                old = tasks.filtered(lambda t: t.title_flow_key == str(snap.id) + ':' + kind)
                if old:
                    old._set({'title_flow_key': False})
                    old.flush_recordset(['title_flow_key'])
                created = self.env[PREFIX + 'task'].sudo().create({'case_id': self.id, 'snapshot_id': snap.id, 'task_type': kind, 'payload': payload})
                created._set({'title_flow_key': str(snap.id) + ':' + kind})
                if kind == 'title.generate' and prior.get('research.keywords'):
                    keyword_task = artifacts.browse(prior['research.keywords']).result_task_id
                    detail = keyword_task.status_detail
                    if isinstance(detail, dict) and detail.get('code') == 'title_flow_blocked':
                        keyword_task._set({'status_detail': None})
                return created
            if task.state != 'succeeded' or kind == 'title.generate':
                return task
            if kind == 'research.keywords' and task.result.get('status') == 'empty':
                return task
            digest = canonical_hash(task.result)
            artifact = artifacts.search([('case_id', '=', self.id), ('result_task_id', '=', task.id), ('result_hash', '=', digest)], limit=1)
            if not artifact:
                validate_result(kind, task.result)
                artifact = artifacts._append({'company_id': self.company_id.id, 'case_id': self.id, 'payload': task.result,
                    'digest': bounded(task.result), 'mime_type': 'application/json', 'result_task_id': task.id,
                    'result_snapshot_id': snap.id, 'result_hash': digest})
            prior[kind] = artifact.id
        return self.env[PREFIX + 'task']

    def _wb_case(self, case_id, edit=False):
        self._authorize('editor' if edit else 'worker')
        case = self.browse(int(case_id)).exists()
        if not case:
            raise AccessError('商品流程不存在或无权访问')
        case.ensure_one()
        case._authorize('editor' if edit else 'worker')
        if edit and case.shop_id and case.shop_id.sudo().account_type == 'local':
            raise AccessError('本土店只支持筛选清单，尚未开放优化和发布')
        if self.env.context.get('optimization_scope_v2'):
            if case.company_id != self.env.company:
                raise AccessError('请切回商品所属公司')
            if not case.collection and (case.shop_id.id != self._wb_selection() or (edit and not case.shop_id)):
                raise AccessError('商品不属于当前店铺或尚未核实归属')
        return case

    def _wb_snapshot(self, case):
        return self.env[PREFIX + 'snapshot'].search([('case_id', '=', case.id)], order='id desc', limit=1)

    def _latest_snapshots_by_case(self, cases):
        if not cases:
            return {}
        model = self.env[PREFIX + 'snapshot']
        latest = model._read_group([('case_id', 'in', cases.ids)], ['case_id'], ['id:max'])
        snapshots = model.browse([sid for _, sid in latest])
        snapshots.fetch(['case_id', 'payload'])
        return {snap.case_id.id: snap for snap in snapshots}

    def _wb_source_images(self, case, snapshot):
        payload = snapshot.payload if snapshot and isinstance(snapshot.payload, dict) else {}
        return self._page_source_images(case, {case.id: payload})[case.id]

    def _page_source_images(self, cases, payloads):
        references = {}
        for case in cases:
            refs = payloads[case.id].get('source_image_artifact_ids')
            references[case.id] = ([int(ref) for ref in refs
                                    if type(ref) in (str, int) and str(ref).isdigit()]
                                   if isinstance(refs, list) else [])
        ids = {ref for refs in references.values() for ref in refs}
        if not ids:
            return references
        artifacts = self.env[PREFIX + 'artifact'].search_fetch([
            ('id', 'in', list(ids)), ('case_id', 'in', cases.ids),
            ('company_id', 'in', cases.mapped('company_id').ids),
            ('mime_type', 'in', ['image/png', 'image/jpeg', 'image/webp'])], ['case_id', 'company_id'])
        available = {(a.company_id.id, a.case_id.id, a.id) for a in artifacts}
        return {c.id: [{'artifact_id': ref, 'url': '/web/image/meli.optimization.artifact/%s/data' % ref}
                       for ref in references[c.id] if (c.company_id.id, c.id, ref) in available]
                for c in cases}

    def _page_display(self, cases, payloads, *, include_metrics=True):
        bindings = self._page_bindings(cases, payloads)
        prices = self._page_prices(bindings)
        metrics = self._page_metrics(bindings, payloads) if include_metrics else {}
        images = self._page_source_images(cases, payloads)
        return {c.id: dict(source_images=images[c.id], prices=prices.get(c.id, dict(listing={}, buyer={})),
                           metrics=metrics.get(c.id, {})) for c in cases}

    @api.model
    def workbench_overview(self, query='', page=0, batch_id=False, state='', shop='', site=''):
        self._authorize('worker')
        page = max(0, int(page))
        selected = self._wb_selection()
        domain = [('collection', '=', False), ('company_id', '=', self.env.company.id)]
        if selected is not None:
            domain.append(('shop_id', '=', selected))
            shop = ''
        scope_domain = list(domain)
        query = str(query or '').strip()[:200].casefold()
        if batch_id:
            domain += [('batch_id', '=', int(batch_id))]
        # Snapshot scope filters are observations, never platform account access grants.
        rows = []
        cases = self.search(domain, order='id desc')
        by_case = self._latest_snapshots_by_case(cases)
        task_model = self.env[PREFIX + 'task']
        case_tasks = task_model.search_fetch(
            [('case_id', 'in', cases.ids)], ['case_id', 'state']).grouped(lambda t: t.case_id.id)
        for case in cases:
            snap = by_case.get(case.id)
            payload = snap.payload if snap and isinstance(snap.payload, dict) else {}
            if query and not any(query in str(value or '').casefold() for value in (payload.get('title') or case.name, payload.get('item_id'))):
                continue
            tasks = case_tasks.get(case.id, task_model)
            if shop and payload.get('shop') != shop or site and payload.get('site_id') != site:
                continue
            if state and not any(t.state == state for t in tasks):
                continue
            rows.append({'id': case.id, 'name': case.name, 'revision': case.revision,
                'batch': case.batch_id.name, 'batch_id': case.batch_id.id, 'product': payload,
                'tasks': len(tasks), 'waiting': len(tasks.filtered(lambda t: t.state == 'waiting')),
                'failed': len(tasks.filtered(lambda t: t.state == 'failed'))})
        batch_domain = [('company_id', '=', self.env.company.id)]
        scoped_ids = []
        if selected is None:
            batch_domain.append(('id', 'not in', self.search([('collection', '=', True)]).mapped('batch_id').ids))
        else:
            scoped = self.search(scope_domain)
            scoped_ids = scoped.ids
            saved = self.env[PREFIX + 'screening'].search([
                ('company_id', '=', self.env.company.id), ('batch_id', '!=', False)])
            direct = scoped.mapped('batch_id') - saved.mapped('batch_id')
            owned = saved.filtered(lambda s: s.shop_id.id == selected).mapped('batch_id')
            allowed = (direct | owned).ids
            if batch_id and int(batch_id) not in allowed:
                raise AccessError('批次不属于当前店铺')
            batch_domain.append(('id', 'in', allowed))
        batches = self.env[PREFIX + 'batch'].search(batch_domain, order='id desc')
        screenings = self.env[PREFIX + 'screening'].search([
            ('batch_id', 'in', batches.ids), ('company_id', '=', self.env.company.id),
        ])
        readable_shops = screenings.mapped('shop_id').filtered(lambda shop: shop.has_access('read'))
        screening_batch_ids = screenings.filtered(lambda screen: screen.shop_id in readable_shops).mapped('batch_id').ids
        related = [('case_id', 'in', scoped_ids)] if selected is not None else [('company_id', '=', self.env.company.id)]
        proposals = self.env[PREFIX + 'proposal'].search(related)
        confirmed = self.env[PREFIX + 'confirmation'].search([]).mapped('proposal_id')
        visible_rows = rows[page * 20:(page + 1) * 20]
        payloads = {row['id']: row['product'] for row in visible_rows}
        page_cases = cases.browse(list(payloads))
        display = self._page_display(page_cases, payloads)
        for row in visible_rows:
            row.update(display[row['id']])
            product = row['product']
            variant = product.get('variant_scope') or {}
            row['storefront_url'] = screening_storefront_url(
                product.get('item_id') or product.get('id') or '', product, variant.get('site_variant_ids') or [],
            )
        return {'rows': visible_rows, 'total': len(rows), 'page': page, 'company_id': self.env.company.id,
            'counts': {'cases': self.search_count(scope_domain), 'batches': len(batches),
                'waiting': task_model.search_count(related + [('state', '=', 'waiting')]),
                'failed': task_model.search_count(related + [('state', '=', 'failed')]),
                'pending': len(proposals - confirmed)},
            'batches': batches.read(['name']),
            'screening_batch_ids': screening_batch_ids,
            'shops': sorted({str(r['product'].get('shop')) for r in rows if r['product'].get('shop')}),
            'company': self.env.company.display_name,
            'can_manage_tokens': hasattr(self.env['meli.independent.store'], 'token_dashboard') and (
                self.env.su or self.env.user.has_group('meli_oerp.group_mercadolibre_manager')),
            'homepage_rounds': self.env['ir.config_parameter'].sudo().get_param('meli_optimization.homepage_rounds', '0') == '1',
            'can_edit': self.env.su or self.env.user.has_group('meli_optimization.group_editor'),
            'task_inputs': TASK_INPUTS}

    @api.model
    def workbench_shipping_items(self, shop_id, query='', status='', offset=0, limit=50):
        """Query Mercado Libre platform items through the audited BFF service."""
        self._authorize('worker')
        store = self.env['meli.independent.store'].browse(int(shop_id)).exists()
        if not store:
            raise AccessError('店铺不存在或无权访问')
        store.ensure_one()
        store.check_access('read')
        pairs = []
        query = str(query or '').strip()[:200]
        if query:
            pairs.append(('q', query))
        status = str(status or '').strip()[:50]
        if status:
            pairs.append(('status', status))
        limit = max(1, min(50, int(limit)))
        offset = max(0, int(offset))
        pairs.append(('limit', str(limit)))
        if offset:
            pairs.append(('offset', str(offset)))
        result = bff_service.execute(self.env, Operation('items', 'GET', store.id), pairs, b'')
        try:
            if not 200 <= result.status < 300:
                return {'success': False, 'error': 'Upstream status %s' % result.status}
            data = result.json()
        finally:
            result.close()
        results = data.get('results') if isinstance(data, dict) else None
        paging = data.get('paging') if isinstance(data, dict) else {}
        rows = []
        if isinstance(results, list):
            for item in results:
                if not isinstance(item, dict):
                    continue
                rows.append({
                    'item_id': str(item.get('id') or ''),
                    'title': str(item.get('title') or ''),
                    'seller_sku': str(item.get('seller_custom_field') or ''),
                    'price': item.get('price'),
                    'currency_id': item.get('currency_id'),
                    'available_quantity': item.get('available_quantity'),
                    'status': item.get('status'),
                })
        total = paging.get('total') if isinstance(paging, dict) else len(rows)
        return {'success': True, 'rows': rows, 'total': total, 'offset': offset, 'limit': limit}

    @api.model
    def workbench_detail(self, case_id):
        case = self._wb_case(case_id)
        snap = self._wb_snapshot(case)
        tasks = self.env[PREFIX + 'task'].search([('case_id', '=', case.id), ('research_archived', '=', False)], order='id desc')
        # Attempt is internal-only: expose only epoch and creation time, scoped to
        # tasks already visible through this authorized case. Never expose lease data.
        attempts = self.env[PREFIX + 'attempt'].sudo().search([('task_id', 'in', tasks.ids), ('company_id', '=', case.company_id.id)], order='epoch asc')
        attempt_rows = {}
        for attempt in attempts:
            attempt_rows.setdefault(attempt.task_id.id, []).append({'epoch': attempt.epoch, 'created_at': fields.Datetime.to_string(attempt.create_date)})
        imports = {}
        library_ids = {}
        gallery_states = {}
        reserve_imports = {}
        for event in self.env[PREFIX + 'event'].sudo().search([
                ('task_id','in',tasks.ids), ('company_id','=',case.company_id.id), ('kind','=','candidate_import')]):
            receipt = event.receipt or {}
            identity = receipt.get('identity')
            if isinstance(identity,str) and identity.startswith(('shein-us:', 'mercado-libre-mx:MLM')) and receipt.get('library_id'):
                at = event.create_date.replace(tzinfo=timezone.utc).isoformat(timespec='microseconds') if event.create_date else None
                imports.setdefault(event.task_id.id, {}).setdefault(identity,at)
                library_ids.setdefault(event.task_id.id, {}).setdefault(identity, receipt['library_id'])
                candidates = ((event.payload or {}).get('result') or {}).get('candidates') or []
                if candidates and candidates[0].get('admission') == 'reserve':
                    reserve_imports.setdefault(event.task_id.id,set()).add(identity)
                state = receipt.get('gallery_state')
                if not state and (receipt.get('gallery_evidence_sha256') or receipt.get('screenshot_artifact_id')):
                    state = 'complete'
                if state in ('primary_only', 'complete'):
                    items = gallery_states.setdefault(event.task_id.id, {})
                    key = receipt['library_id']
                    if items.get(key) != 'complete':
                        items[key] = state
        gallery_counts = {
            task_id: {'primary_only': list(items.values()).count('primary_only'),
                      'complete': list(items.values()).count('complete')}
            for task_id, items in gallery_states.items()
        }

        attempts_by_epoch = {(task_id, row['epoch']): row for task_id, rows in attempt_rows.items() for row in rows}
        failures = self.env[PREFIX + 'event'].sudo().search([
            ('task_id', 'in', tasks.ids), ('company_id', '=', case.company_id.id), ('kind', 'in', ['wait', 'fail']),
        ], order='id')
        for failure in failures:
            # Submission keys acquire an epoch prefix starting with the second lease.
            parts = failure.submission_key.split(':', 2)
            epoch = int(parts[1]) if len(parts) == 3 and parts[0] == 'epoch' and parts[1].isascii() and parts[1].isdecimal() else 1
            row = attempts_by_epoch.get((failure.task_id.id, epoch))
            if row is not None and isinstance(failure.payload, dict):
                row['failure'] = {'at': fields.Datetime.to_string(failure.create_date),
                                  'code': failure.payload.get('code'), 'message': failure.payload.get('message')}
        proposals = self.env[PREFIX + 'proposal'].search([('case_id', '=', case.id)], order='id desc')
        confirmations = self.env[PREFIX + 'confirmation'].search([('proposal_id', 'in', proposals.ids)])
        artifacts = self.env[PREFIX + 'artifact'].search_read([('case_id', '=', case.id)], ['digest', 'mime_type', 'payload', 'result_task_id', 'result_snapshot_id', 'result_hash', 'library_origin_id', 'library_artifact_id'])
        return {'id': case.id, 'name': case.name, 'revision': case.revision, 'batch': case.batch_id.name,
            'prices': self._local_product_prices(case, snap.payload if snap else {}),
            'shop_id':case.shop_id.id or False, 'variant_scoped':bool(case.variant_identity),
            'collection': case.collection, 'collection_started': bool(case.collection and snap and case.collection_started_snapshot_id == snap), 'snapshot': {'id': snap.id, 'retired_homepage': global_pool.retired(snap.payload), 'payload': snap.payload, 'digest': snap.digest, 'source_images': self._wb_source_images(case, snap)} if snap else None,
            'retry_events': self.env[PREFIX + 'event'].search_read([('task_id', 'in', tasks.ids), ('kind', '=', 'unknown_research_retry')], ['kind', 'task_id', 'receipt'], order='id asc'),
            'tasks': [{'id': t.id, 'task_type': t.task_type, 'state': t.state,
                'lease_epoch': t.lease_epoch,
                'retired_homepage': bool(t._is_retired_homepage_task()),
                'confirmed_imports':len(imports.get(t.id,{})), 'reserve_imports':len(reserve_imports.get(t.id,())),
                'lease_expired': bool(t.state == 'running' and t.lease_expires_at and t.lease_expires_at <= fields.Datetime.now()),
                'snapshot_id': t.snapshot_id.id, 'result': ranked_public_result(t.result, t.company_id.id, t.id, t.snapshot_id.id),
                'generation_plan_id': t.payload.get('generation_plan_id') if t.task_type == 'image.generate' else False,
                'review_issues': review_issues(((t.status_detail or {}).get('review_evidence') or {}).get('report'))
                                 if t.task_type == 'image.generate' else [],
                'usage': (((t.result or {}).get('visual_qc') or {}).get('report') or
                          ((t.status_detail or {}).get('review_evidence') or {}).get('report') or {}).get('usage')
                         if t.task_type == 'image.generate' else None,
                'target_artifact_id': t.payload.get('target_artifact_id') if t.task_type == 'image.generate' else False,
                'result_hash': canonical_hash(t.result), 'status_detail': t.status_detail, 'shein_home':t.task_type=='research.bestseller' and ((t.snapshot_id.payload or {}).get('collection_config') or {}).get('strategy')=='shein-home-v1',
                'gallery_counts':gallery_counts.get(t.id),
                'research_operator_progress':public_progress(t.research_operator_progress,imports.get(t.id),finished=t.state=='succeeded'),
                'research_heartbeat_at':fields.Datetime.to_string(t.research_heartbeat_at),
                'research_gallery_progress':public_gallery_progress(
                    t.research_gallery_progress, library_ids.get(t.id), finished=t.state=='succeeded'), 'attempts': attempt_rows.get(t.id, [])} for t in tasks],
            'styling_modes': case._styling_modes(case.shop_id.id),
            'styling_plans': case._styling_summaries(),
            'styling_versions': case._manual_styling_versions(),
            'image_plan_routes': case._image_plan_routes(snap, artifacts),
            'artifacts': artifacts,
            'media': public_urls(self.env.cr, self.env.company.id, [a['id'] for a in artifacts]),
            'proposals': [{'id': p.id, 'digest': p.digest, 'payload': p.payload,
                'current': p.input_revision == case.revision,
                'confirmed': p in confirmations.mapped('proposal_id')} for p in proposals],
            'events': self.env[PREFIX + 'event'].search_read([('task_id', 'in', tasks.ids)], ['kind', 'task_id', 'create_date', 'receipt'], order='id desc', limit=100)}

    def _wb_product(self, values):
        if not isinstance(values, dict):
            raise ValidationError('商品字段无效')
        result = {}
        for key in ('shop', 'item_id', 'title', 'seller_sku', 'image_url', 'site_id'):
            result[key] = str(values.get(key) or '').strip()[:2000]
        if not all(result[k] for k in ('shop', 'item_id', 'title')):
            raise ValidationError('请填写店铺、商品 ID 和原标题')
        result['site_id'] = result['site_id'] or 'MLM'
        quantity = values.get('available_quantity')
        if quantity in ('', None):
            quantity = None
        elif type(quantity) is not int or quantity < 0:
            raise ValidationError('库存必须为空或非负整数')
        result.update(available_quantity=quantity, value_status='unknown' if quantity is None else 'known', source='manual')
        return result

    @api.model
    def workbench_create(self, values):
        self._authorize()
        selected = self._wb_selection()
        if selected is not None:
            store = self._wb_store(selected)
            values = dict(values, shop=store.name, site_id=store.site)
        payload = self._wb_product(values)
        batch_id = values.get('batch_id')
        if selected is not None and batch_id:
            raise AccessError('手动新建请使用独立批次')
        if batch_id:
            batch = self.env[PREFIX + 'batch'].browse(int(batch_id)).exists()
            batch.ensure_one()
            batch._authorize()
        else:
            batch = self.env[PREFIX + 'batch'].create({'name': str(values.get('batch_name') or '手动优化批次')[:200]})
        case = self.create({'name': payload['item_id'] + ' · ' + payload['title'], 'batch_id': batch.id, 'shop_id': selected or False})
        self.env[PREFIX + 'snapshot'].create({'case_id': case.id, 'payload': payload})
        return self.workbench_detail(case.id)

    @api.model
    def workbench_snapshot(self, case_id, values):
        case = self._wb_case(case_id, True)
        if case.variant_identity:
            raise ValidationError('变体商品请通过平台同步更新快照')
        self.env[PREFIX + 'snapshot'].create({'case_id': case.id, 'payload': self._wb_product(values)})
        return self.workbench_detail(case.id)

    @api.model
    def workbench_task(self, case_id, task_type, values):
        case = self._wb_case(case_id, True)
        if task_type == 'image.qc':
            raise ValidationError('图片质检已包含在逐图生成任务中')
        case._lock()
        snap = self._wb_snapshot(case)
        if not snap or task_type not in TASK_INPUTS or not isinstance(values, dict):
            raise ValidationError('需要快照和已支持的任务类型')
        if (case.collection and task_type in ('product.facts', 'research.keywords', 'research.bestseller')
                and case.collection_started_snapshot_id != snap):
            raise ValidationError('请先点击一键开始采集')
        payload = {'schema_version': '1'}
        for key in TASK_INPUTS[task_type]:
            value = values.get(key)
            if key.endswith('_artifact_id') or key in ('generation_plan_id', 'source_artifact_ids'):
                refs = value if isinstance(value, list) else [value]
                if not refs or any(not str(ref).isdigit() for ref in refs):
                    raise ValidationError('请选择本商品流程的产物')
                for ref in refs:
                    artifact = self.env[PREFIX + 'artifact'].browse(int(ref)).exists()
                    artifact._authorize('worker')
                    if not artifact or artifact.case_id != case:
                        raise ValidationError('产物必须属于当前商品流程')
                value = [str(ref) for ref in refs] if key == 'source_artifact_ids' else str(value)
            payload[key] = value
        if task_type == 'product.facts':
            payload['product_snapshot_id'] = str(snap.id)
        task=self.env[PREFIX + 'task'].create({'case_id': case.id, 'snapshot_id': snap.id,
            'task_type': task_type, 'payload': payload})
        if case.collection and task_type == 'research.bestseller' and self.env['ir.config_parameter'].sudo().get_param('meli_optimization.scoped_auto_research','0') == '1':
            task.prepare_scoped_research()
        return task.id

    @api.model
    def workbench_archive(self, case_id, task_id, result_hash):
        case = self._wb_case(case_id, True)
        case._lock()
        task = self.env[PREFIX + 'task'].browse(int(task_id)).exists()
        task._authorize()
        snapshot = self._wb_snapshot(case)
        if not task or task.case_id != case or task.snapshot_id != snapshot or task.state != 'succeeded' or task.task_type not in ('product.facts', 'research.keywords') or canonical_hash(task.result) != result_hash:
            raise ValidationError('仅可归档当前商品快照的已完成事实或关键词结果，请刷新')
        validate_result(task.task_type, task.result)
        artifacts = self.env[PREFIX + 'artifact']
        existing = artifacts.search([('case_id', '=', case.id), ('result_task_id', '=', task.id), ('result_hash', '=', result_hash)], limit=1)
        if existing:
            return existing.id
        return artifacts._append({'company_id': case.company_id.id, 'case_id': case.id,
            'payload': task.result, 'digest': bounded(task.result), 'mime_type': 'application/json',
            'result_task_id': task.id, 'result_snapshot_id': snapshot.id, 'result_hash': result_hash}).id

    @api.model
    def workbench_collection_original(self, case_id, snapshot_id):
        case = self._wb_case(case_id, True)
        snap = self._wb_snapshot(case)
        if (not case.collection or case.company_id != self.env.company or not snap or snap.id != snapshot_id
                or not (global_pool.retired(snap.payload) or any(
                    t._is_retired_homepage_task() for t in self.env[PREFIX+'task'].search([
                        ('case_id','=',case.id), ('snapshot_id','=',snap.id)])))):
            raise ValidationError('仅支持当前公司的历史采集快照')
        ids = snap.payload.get('source_image_artifact_ids') or []
        image = self.env[PREFIX+'artifact'].browse(ids[:1]).exists()
        if not image or image.case_id != case or image.company_id != case.company_id or not image.data:
            raise ValidationError('原图不可用，请重新选择商品')
        return dict(image_data=image.data.decode() if isinstance(image.data,bytes) else image.data,
                    image_mime=image.mime_type)

    @api.model
    def workbench_homepage_decisions(self, case_id, task_id, page):
        from ..domain import homepage_selection as hp
        case = self._wb_case(case_id)
        task = self.env[PREFIX + 'task'].browse(int(task_id)).exists()
        if not task or task.case_id != case or task.task_type != 'research.bestseller':
            raise ValidationError('任务归属无效')
        task._authorize('worker')
        result = task._expanded_homepage_result(task.result) if task.result else {}
        manifest = result.get('ranking_manifest')
        if (not hp.enabled(manifest) or type(page) is not int or not 0 <= page <= len(manifest['decisions'])//20
                or (manifest['company'],manifest['task'],manifest['snapshot']) != (case.company_id.id,task.id,task.snapshot_id.id)):
            raise ValidationError('评分记录不可用')
        return hp.decision_page(result,page)

    @api.model
    def workbench_control(self, case_id, task_id, operation):
        case = self._wb_case(case_id, True)
        task = self.env[PREFIX + 'task'].browse(int(task_id)).exists()
        task._authorize()
        if not task or task.case_id != case or operation not in ('resume', 'cancel'):
            raise ValidationError('任务归属或操作无效')
        return task.resume() if operation == 'resume' else task.cancel()

    @api.model
    def workbench_propose(self, case_id, task_id, result_hash, kind, indices):
        case = self._wb_case(case_id, True)
        case._lock()
        task = self.env[PREFIX + 'task'].browse(int(task_id)).exists()
        task._authorize()
        snap = self._wb_snapshot(case)
        if not task or task.case_id != case or task.snapshot_id != snap or task.state != 'succeeded' or canonical_hash(task.result) != result_hash:
            raise ValidationError('候选不属于当前商品、快照或结果版本，请刷新')
        if not isinstance(indices, list) or not indices or any(type(i) is not int or i < 0 for i in indices) or len(set(indices)) != len(indices):
            raise ValidationError('请选择有效且不重复的候选')
        if kind == 'title' and task.task_type == 'title.generate' and len(indices) == 1:
            choices = task.result['candidates']
            if max(indices) >= len(choices):
                raise ValidationError('候选不存在')
            desired = choices[indices[0]]['text']
            before = snap.payload.get('title')
        elif kind == 'images' and task.task_type == 'image.generate':
            choices = [task.result['image']]
            if max(indices) >= len(choices):
                raise ValidationError('图片不存在')
            desired = [choices[i] for i in indices]
            for image in desired:
                reference = str(image.get('artifact_id', ''))
                artifact = self.env[PREFIX + 'artifact'].browse(int(reference)).exists() if reference.isdigit() else self.env[PREFIX + 'artifact']
                if not artifact:
                    raise ValidationError('图片必须有已归档的产物证据')
                artifact._authorize('worker')
                if artifact.case_id != case or artifact.digest != image.get('sha256') or artifact.mime_type != image.get('mime_type') or not artifact.data:
                    raise ValidationError('图片产物归属、摘要或媒体类型不匹配')
            case._require_passed_image_qc(task, desired)
            before = snap.payload.get('image_url')
        elif kind == 'reference' and task.task_type == 'research.bestseller' and len(indices) == 1:
            choices = task.result['candidates']
            if max(indices) >= len(choices):
                raise ValidationError('参考商品不存在')
            desired, before = choices[indices[0]], None
        else:
            raise ValidationError('候选类型无效')
        payload = {'action': kind, 'before_value': before, 'desired_value': desired,
            'snapshot_id': snap.id, 'task_id': task.id, 'result_hash': result_hash,
            'indices': indices, 'scope': snap.payload.get('item_id'), 'execution_available': False}
        if kind == 'images':
            payload['quality_resolution'] = (task.result.get('visual_qc') or {}).get('status', 'passed')
        bounded(payload)
        proposal = self.env[PREFIX + 'proposal'].create({'case_id': case.id, 'payload': payload})
        return {'id': proposal.id, 'digest': proposal.digest, 'payload': payload}

    def _source_chart_image(self, plan_id, snapshot, task_id, ref, *, check_data=True):
        # A chart is an original, never a generated candidate or a QC exemption.
        self.ensure_one()
        if type(task_id) is not int or task_id <= 0 or not isinstance(ref, str) or not re.fullmatch('[1-9][0-9]{0,9}', ref):
            raise ValidationError('尺码表来源无效')
        task = self.env[PREFIX + 'task'].browse(task_id).exists()
        if (not task or task.case_id != self or task.company_id != self.company_id or task.snapshot_id != snapshot
                or task.task_type != 'image.generate' or task.state != 'succeeded'
                or task.payload.get('generation_plan_id') != str(plan_id)):
            raise ValidationError('尺码表识别任务与生成计划不匹配')
        selection = task._garment_selection()
        report = ((task.result or {}).get('visual_qc') or {}).get('report') or {}
        if (not selection or ref in selection['target_artifact_ids']
                or (report.get('usage') or {}).get('excluded', {}).get(ref) != 'size_chart'):
            raise ValidationError('只能使用本计划服装参考图中已识别的尺码表')
        manifest = next((row for row in selection['source_manifest'] if row['artifact_id'] == ref), None)
        artifact = self.env[PREFIX + 'artifact'].browse(int(ref)).exists()
        if (not manifest or not artifact or artifact.case_id != self or artifact.company_id != self.company_id
                or artifact.digest != manifest['digest'] or artifact.mime_type not in ('image/jpeg', 'image/png', 'image/webp')
                or (check_data and not artifact.data)):
            raise ValidationError('服装尺码表原图归属或摘要不匹配')
        return dict(image_id='source-chart-' + ref, role='size_chart', source='garment_reference',
                    source_task_id=task.id, artifact_id=ref, sha256=artifact.digest, mime_type=artifact.mime_type)

    def _default_source_charts(self, tasks):
        # Callers without an explicit selection get each detected original once, in source order.
        witnesses = {}
        rendered = set()
        for task in tasks:
            report = ((task.result or {}).get('visual_qc') or {}).get('report') or {}
            if report.get('renderer') == 'size-chart-v1':
                rendered.add(str(report.get('reference_id')))
            for ref, reason in (report.get('usage') or {}).get('excluded', {}).items():
                if reason == 'size_chart':
                    witnesses.setdefault(ref, task.id)
        source_charts = []
        for ref in tasks[0].payload.get('source_artifact_ids', []):
            if ref in witnesses and ref not in rendered:
                source_charts.append(dict(index=len(tasks) + len(source_charts), artifact_id=ref, task_id=witnesses[ref]))
        return source_charts

    def _first_gallery_sync(self, source, current, plan):
        """Only the first download of the exact, already identified SKU gallery.
        Generation must have used exclusively frozen company garment images.
        """
        self.ensure_one()
        if (not self.variant_identity or not source or not current or not isinstance(plan, dict)
                or source.case_id != self or current.case_id != self or source.company_id != self.company_id
                or plan.get('case_id') != self.id or plan.get('snapshot_id') != source.id
                or plan.get('selection_version') != 2 or plan.get('input_revision') != self.revision - 1):
            return False
        old, new = source.payload, current.payload
        gallery_fields = {'site_gallery', 'pictures', 'source_image_artifact_ids'}
        if (any(old.get(k) for k in gallery_fields)
                or any(old.get(k) != new.get(k) for k in (old.keys() | new.keys()) - gallery_fields)):
            return False
        scope = old.get('variant_scope') or {}
        pictures = scope.get('picture_ids')
        refs = new.get('source_image_artifact_ids') or []
        manifest = plan.get('source_manifest') or []
        return bool(scope.get('model') == 'traditional' and scope.get('site_variant_ids')
                    and scope.get('variant_ids') == self.variant_members and old.get('item_id') == self.variant_item_id
                    and pictures and len(pictures) == len(refs)
                    and [p.get('id') for p in new.get('pictures') or []] == pictures
                    and new.get('site_gallery') == dict(source='site_variations', item_id=self.variant_item_id,
                                                        site_variant_ids=scope['site_variant_ids'], picture_ids=pictures)
                    and manifest and [m['artifact_id'] for m in manifest] == plan.get('source_artifact_ids')
                    and all(m.get('origins') and all(origin.get('garment_id') and not origin.get('snapshot_id')
                                                    for origin in m['origins']) for m in manifest))

    def _image_plan_routes(self, snapshot, artifacts):
        if not snapshot:
            return {}
        plans = {a['id']: a['payload'] for a in artifacts if isinstance(a.get('payload'), dict)
                 and a['payload'].get('operation') == 'garment_swap'}
        if not plans:
            return {}
        patrols = self.env[PREFIX + 'patrol.usage'].sudo().search([
            ('company_id', '=', self.company_id.id), ('case_id', '=', self.id),
            ('origin', '=', 'patrol'), ('plan_id', 'in', list(plans))])
        lines = {u.plan_id.id: u.line_id for u in patrols if u.line_id and u.attempt == u.line_id.attempt}
        patrol_ids = set(patrols.plan_id.ids)
        publish_enabled = bool(patrol_ids) and self._store_feature('patrol_publish_enabled')
        routes = {}
        for pid, plan in plans.items():
            sid = plan.get('snapshot_id')
            if type(sid) is not int or not 0 < sid <= 2147483647 or plan.get('case_id') != self.id:
                continue
            line = lines.get(pid)
            if sid != snapshot.id:
                if pid in patrol_ids and (not line or line.state not in ('review', 'generating')):
                    continue
                if plan.get('input_revision') != self.revision - 1 or plan.get('selection_version') != 2:
                    continue
                source = self.env[PREFIX + 'snapshot'].search([('id', '=', sid), ('case_id', '=', self.id)], limit=1)
                if not self._first_gallery_sync(source, snapshot, plan):
                    continue
            if pid in patrol_ids:
                routes[str(pid)] = dict(snapshot_id=sid, line_id=line.id if line else False,
                                        state=line.state if line else 'retired', patrol=True,
                                        publish_enabled=publish_enabled)
            elif sid != snapshot.id:
                routes[str(pid)] = dict(snapshot_id=sid)
        return routes

    @api.model
    def workbench_image_plan_propose(self, case_id, plan_id, task_ids, source_charts=None):
        case = self._wb_case(case_id, True)
        case._lock()
        if type(plan_id) is not int or plan_id <= 0 or not isinstance(task_ids, list) or not task_ids or any(type(i) is not int or i <= 0 for i in task_ids) or len(set(task_ids)) != len(task_ids):
            raise ValidationError('请选择有效且不重复的图片任务')
        tasks = self.env[PREFIX + 'task'].browse(task_ids).exists()
        if len(tasks) != len(task_ids):
            raise ValidationError('图片任务不存在')
        snapshot = case._wb_snapshot(case)
        payload = {'action': 'images', 'generation_plan_id': plan_id, 'snapshot_id': snapshot.id,
                   'task_ids': task_ids, 'result_hashes': [canonical_hash(t.result) for t in tasks],
                   'desired_value': [t.result.get('image') if isinstance(t.result, dict) else None for t in tasks],
                   'quality_resolutions': [(t.result.get('visual_qc') or {}).get('status', 'passed') for t in tasks],
                   'before_value': snapshot.payload.get('image_url'),
                   'scope': snapshot.payload.get('item_id'), 'execution_available': False}
        payload.update(case._manual_version_stamp(plan_id))
        plan = self.env[PREFIX + 'artifact'].browse(plan_id).exists()
        if plan and plan.case_id == case and (plan.payload or {}).get('styling_mode', 'strict') != 'strict':
            payload['styling_digest'] = case._styling_summary(plan)['digest']
        generation_snapshot = tasks[0].snapshot_id
        if generation_snapshot != snapshot:
            plan = self.env[PREFIX + 'artifact'].browse(plan_id).exists()
            if not plan or plan.case_id != case or not case._first_gallery_sync(generation_snapshot, snapshot, plan.payload):
                raise ValidationError('生成计划或商品快照已失效')
            payload['source_snapshot_id'] = generation_snapshot.id
        if source_charts is None:
            source_charts = self._default_source_charts(tasks)
        if not isinstance(source_charts, list):
            raise ValidationError('尺码表选择无效')
        last = -1
        for slot in source_charts:
            if (not isinstance(slot, dict) or type(slot.get('index')) is not int
                    or not last < slot['index'] <= len(payload['desired_value'])):
                raise ValidationError('尺码表位置无效')
            last = slot['index']
            chart = case._source_chart_image(plan_id, generation_snapshot, slot.get('task_id'), slot.get('artifact_id'))
            payload['desired_value'].insert(last, chart)
            payload['quality_resolutions'].insert(last, 'source_chart')
        case._validate_image_plan_proposal(payload)
        bounded(payload)
        proposal = self.env[PREFIX + 'proposal'].create({'case_id': case.id, 'payload': payload})
        return {'id': proposal.id, 'digest': proposal.digest, 'payload': payload}

    @api.model
    def workbench_refresh_image_proposal(self, case_id, proposal_id, expected_revision):
        case = self._wb_case(case_id, True)
        case._lock()
        if type(expected_revision) is not int or case.revision != expected_revision:
            raise ValidationError('商品已变化，请刷新后重试')
        if type(proposal_id) is not int or proposal_id <= 0:
            raise ValidationError('图片方案无效')
        proposals = self.env[PREFIX + 'proposal']
        source = proposals.browse(proposal_id).exists()
        if not source or source.case_id != case:
            raise ValidationError('图片方案不属于当前商品')
        source._authorize()
        payload = source.payload
        snap = self._wb_snapshot(case)
        if (payload.get('action') != 'images' or not payload.get('task_ids')
                or payload.get('snapshot_id') == snap.id):
            raise ValidationError('请先同步原图，再重新核对旧图片方案')
        refreshed = dict(payload, snapshot_id=snap.id,
                         source_snapshot_id=payload.get('source_snapshot_id', payload['snapshot_id']),
                         refreshes_proposal_id=source.id)
        case._validate_image_plan_proposal(refreshed)
        existing = proposals.search([('case_id', '=', case.id), ('input_revision', '=', case.revision)])
        proposal = existing.filtered(lambda p: p.digest == canonical_hash(refreshed))[:1]
        if not proposal:
            proposal = proposals.create({'case_id': case.id, 'payload': refreshed})
        return {'id': proposal.id, 'digest': proposal.digest}

    def _check_image_plan_gallery_append(self, source, current):
        from ..domain.variant_groups import gallery_append_preserves_inputs
        if not self.variant_identity or not source or source.case_id != self or source.company_id != self.company_id:
            raise ValidationError('原图片方案的快照身份无效')
        artifacts = self.env[PREFIX + 'artifact']

        def digests(snap):
            refs = snap.payload.get('source_image_artifact_ids') or []
            if not isinstance(refs, list) or any(type(ref) is not str or not ref.isdecimal() for ref in refs):
                return []
            images = artifacts.browse([int(ref) for ref in refs]).exists()
            if len(images) != len(refs) or any(img.case_id != self or img.company_id != self.company_id for img in images):
                return []
            return images.mapped('digest')

        if not gallery_append_preserves_inputs(source.payload, current.payload, digests(source), digests(current)):
            raise ValidationError('原图、顺序或商品事实已经改变，请基于新快照重新生成图片方案')

    def _validate_image_plan_proposal(self, payload, *, check_data=True):
        # Publication verifies selected bytes in _image_publish_prepare_image. Rechecking
        # the frozen task/QC metadata must not download the entire plan from COS per step.
        self.ensure_one()
        ids, hashes, images = payload.get('task_ids'), payload.get('result_hashes'), payload.get('desired_value')
        resolutions = payload.get('quality_resolutions')
        plan_id = payload.get('generation_plan_id')
        if (type(plan_id) is not int or plan_id <= 0 or not isinstance(ids, list) or not ids
                or any(type(i) is not int or i <= 0 for i in ids) or len(set(ids)) != len(ids)
                or not isinstance(hashes, list) or not isinstance(images, list) or not isinstance(resolutions, list)
                or len(ids) != len(hashes) or len(images) != len(resolutions)
                or len(images) != len(ids) + resolutions.count('source_chart')):
            raise ValidationError('图片方案来源无效')
        plan = self.env[PREFIX + 'artifact'].browse(plan_id).exists()
        data = plan.payload if plan else None
        snap = self._wb_snapshot(self)
        generation_snapshot = snap
        if 'source_snapshot_id' in payload:
            source_id = payload['source_snapshot_id']
            if type(source_id) is not int or source_id <= 0 or source_id == snap.id:
                raise ValidationError('原图片方案的快照身份无效')
            generation_snapshot = self.env[PREFIX + 'snapshot'].browse(source_id).exists()
            if not self._first_gallery_sync(generation_snapshot, snap, data):
                self._check_image_plan_gallery_append(generation_snapshot, snap)
        if (not plan or plan.case_id != self or plan.company_id != self.company_id or not isinstance(data, dict)
                or plan.digest != canonical_hash(data) or data.get('operation') != 'garment_swap'
                or data.get('case_id') != self.id or data.get('snapshot_id') != generation_snapshot.id or payload.get('snapshot_id') != snap.id
                or not isinstance(data.get('target_artifact_ids'), list)):
            raise ValidationError('生成计划或商品快照已失效')
        self._check_manual_version(plan, payload)
        if data.get('styling_mode', 'strict') != 'strict':
            if not all(isinstance(image, dict) and image.get('artifact_id') and image.get('sha256') for image in images):
                raise ValidationError('图片方案来源无效')
            if payload.get('styling_digest') != self._styling_summary(plan)['digest']:
                raise ValidationError('搭配核对结果已变化，请重新预览')
            self._check_styling_approval(plan, [dict(artifact_id=i['artifact_id'], digest=i['sha256'])
                    for i, resolution in zip(images, resolutions) if resolution != 'source_chart'])
        targets = set()
        generated = iter(zip(ids, hashes))
        chart_digests = set()
        for image, resolution in zip(images, resolutions):
            if resolution == 'source_chart':
                if not isinstance(image, dict):
                    raise ValidationError('尺码表来源无效')
                witness = image.get('source_task_id')
                original = self._source_chart_image(plan_id, generation_snapshot, witness, image.get('artifact_id'),
                                                    check_data=check_data)
                if image != original or original['sha256'] in chart_digests:
                    raise ValidationError('尺码表原图已变化或重复')
                chart_digests.add(original['sha256'])
                # An operator can deselect the composition which identified the chart.
                if witness not in ids:
                    task = self.env[PREFIX + 'task'].browse(witness)
                    self._require_passed_image_qc(task, [task.result['image']], snapshot=generation_snapshot,
                                                  check_data=check_data)
                continue
            task_id, result_hash = next(generated)
            task = self.env[PREFIX + 'task'].browse(task_id).exists()
            if (not task or task.task_type != 'image.generate' or task.case_id != self or task.company_id != self.company_id
                    or task.snapshot_id != generation_snapshot or str(task.payload.get('generation_plan_id')) != str(plan_id)
                    or canonical_hash(task.result) != result_hash or not isinstance(image, dict)
                    or resolution != (task.result.get('visual_qc') or {}).get('status', 'passed')):
                raise ValidationError('图片任务、计划或结果已变化')
            target = str(task.payload.get('target_artifact_id') or '')
            if not target or target in targets or target not in [str(x) for x in data['target_artifact_ids']]:
                raise ValidationError('目标构图不存在或重复')
            targets.add(target)
            self._require_passed_image_qc(task, [image], snapshot=generation_snapshot, check_data=check_data)

    @api.model
    def workbench_confirm(self, case_id, proposal_id, digest):
        case = self._wb_case(case_id, True)
        proposal = self.env[PREFIX + 'proposal'].browse(int(proposal_id)).exists()
        proposal._authorize()
        if not proposal or proposal.case_id != case:
            raise ValidationError('方案不属于当前商品')
        if proposal.payload.get('action') == 'images' and proposal.payload.get('task_ids'):
            case._validate_image_plan_proposal(proposal.payload)
        elif proposal.payload.get('action') == 'images':
            task = self.env[PREFIX + 'task'].browse(int(proposal.payload.get('task_id') or 0)).exists()
            if not task or task.case_id != case or task.snapshot_id != case._wb_snapshot(case) or task.task_type != 'image.generate' or canonical_hash(task.result) != proposal.payload.get('result_hash'):
                raise ValidationError('图片方案已过期或来源无效')
            case._require_passed_image_qc(task, proposal.payload.get('desired_value') or [])
        return proposal.confirm(digest).id

    def _require_passed_image_qc(self, task, images, *, snapshot=None, check_data=True):
        self.ensure_one()
        from ..domain import validate_internal_image_qc, DomainError
        if task.state != 'succeeded' or task.case_id != self or task.snapshot_id != (snapshot if snapshot is not None else self._wb_snapshot(self)):
            raise ValidationError('生成任务或商品快照无效')
        try:
            validate_internal_image_qc(task.result, allow_legacy=True)
            task._check_garment_result(task.result, proposal=True)
            task._validate_manual_review_decision(task.result, snapshot=snapshot)
        except DomainError as exc:
            raise ValidationError('图片需要通过当前任务的内部质检') from exc
        for image in images:
            ref = str(image.get('artifact_id') or '')
            result_image = task.result.get('image') or {}
            artifact = self.env[PREFIX + 'artifact'].browse(int(ref)).exists() if ref.isdigit() else self.env[PREFIX + 'artifact']
            if (image != result_image or not artifact or task._is_garment_input(artifact) or artifact.case_id != self or artifact.company_id != self.company_id
                    or (check_data and not artifact.data) or artifact.digest != image.get('sha256') or artifact.mime_type != image.get('mime_type')):
                raise ValidationError('生成图片与质检报告不匹配')


class ResultArtifact(models.Model):
    _inherit = PREFIX + 'artifact'

    result_task_id = fields.Many2one(PREFIX + 'task', readonly=True, ondelete='restrict', index=True)
    result_snapshot_id = fields.Many2one(PREFIX + 'snapshot', readonly=True, ondelete='restrict')
    result_hash = fields.Char(readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        provenance = {'result_task_id', 'result_snapshot_id', 'result_hash'}
        if any(provenance.intersection(values) for values in vals_list) or any('default_' + key in self.env.context for key in provenance):
            raise AccessError('Result provenance is assigned only by checked archival')
        return super().create(vals_list)


class ImageProposalConfirmation(models.Model):
    _inherit = PREFIX + 'proposal'

    def _check_patrol_approval(self, payload):
        # Also guard direct ORM creation, copying and confirmation, including the
        # single-image path which identifies the plan only through its task.
        if (self.env.context.get('_patrol_approval') is _PATROL_APPROVAL
                or not isinstance(payload, dict) or payload.get('action') != 'images'):
            return
        plan = payload.get('generation_plan_id')
        task = payload.get('task_id')
        if not payload.get('task_ids') and str(task or '').isdigit():
            task = self.env[PREFIX + 'task'].browse(int(task)).exists()
            plan = (task.payload or {}).get('generation_plan_id')
            if str(plan or '').isdigit():
                # A single task has neither a group review nor a version stamp.
                # Resolve its actual plan even when a caller advertises a different ID.
                source = self.env[PREFIX + 'artifact'].browse(int(plan)).exists()
                if (not source or source.case_id != task.case_id
                        or (source.payload or {}).get('styling_mode', 'strict') != 'strict'
                        or task.case_id._manual_version_stamp(source.id)):
                    raise ValidationError('请在整组图片方案中确认所选版本')
        if str(plan or '').isdigit() and self.env[PREFIX + 'patrol.usage'].sudo().search_count([
                ('origin', '=', 'patrol'), ('plan_id', '=', int(plan))], limit=1):
            raise AccessError('巡检生成的图片请在换图审批中确认')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._check_patrol_approval(vals.get('payload', self.env.context.get('default_payload')))
        return super().create(vals_list)

    def confirm(self, digest):
        self._authorize()
        self.ensure_one()
        self._check_patrol_approval(self.payload)
        if (self.payload or {}).get('action') == 'images':
            self.case_id._bump_qc_revision()
        self.case_id._lock()
        payload = self.payload or {}
        if payload.get('action') == 'images' and payload.get('task_ids'):
            self.case_id._validate_image_plan_proposal(payload)
        elif payload.get('action') == 'images':
            ref = payload.get('task_id')
            task = self.env[PREFIX + 'task'].browse(int(ref)).exists() if str(ref or '').isdigit() else self.env[PREFIX + 'task']
            if (not task or task.case_id != self.case_id or task.snapshot_id != self.case_id._wb_snapshot(self.case_id)
                    or task.task_type != 'image.generate' or task.state != 'succeeded'
                    or canonical_hash(task.result) != payload.get('result_hash')
                    or (payload.get('quality_resolution') is not None and payload.get('quality_resolution') != (task.result.get('visual_qc') or {}).get('status', 'passed'))
                    or payload.get('desired_value') != [task.result.get('image')]):
                raise ValidationError('图片方案已过期或来源无效')
            self.case_id._require_passed_image_qc(task, payload['desired_value'])
        return super().confirm(digest)


class TitleFlowTask(models.Model):
    _inherit = PREFIX + 'task'

    title_flow_key = fields.Char(readonly=True, index=True)
    _unique_title_flow_key = models.Constraint('UNIQUE(title_flow_key)', 'Title flow stage already exists')

    @api.model_create_multi
    def create(self, vals_list):
        if 'default_title_flow_key' in self.env.context or any('title_flow_key' in v for v in vals_list):
            raise AccessError('Title flow key is server managed')
        return super().create(vals_list)

    def complete(self, token, epoch, key, body):
        self._authorize('worker')
        self._lock()
        was_succeeded = self.state == 'succeeded'
        receipt = super().complete(token, epoch, key, body)
        if not was_succeeded and self.task_type in ('product.facts', 'research.keywords') and self.state == 'succeeded':
            try:
                with self.env.cr.savepoint():
                    self.case_id.sudo()._title_flow_advance()
            except (UserError, OSError, transport.BffError) as exc:
                if self.task_type != 'research.keywords' or not self.payload.get('title_strategy'):
                    raise
                self._set({'status_detail': {'code': 'title_flow_blocked',
                           'message': '关键词已保存，创建标题任务失败，请重试一键标题优化：' + str(exc)[:240]}})
        return receipt
