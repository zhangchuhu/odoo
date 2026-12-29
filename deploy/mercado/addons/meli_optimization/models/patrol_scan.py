"""One read-only shop scan. Each worker turn commits a page, listing or variant."""
from copy import deepcopy
from datetime import timedelta
from functools import cache
import re

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from ..domain import canonical_hash
from ..domain.image_publish import collect_preflight
from ..domain.patrol_filter import evaluate, OrderEvidenceError, paid_pairs
from ..domain.patrol_target import verified_targets
from ..domain.screening import listing_page, ScreeningCheckError, timestamp
from .effect_sources import paid_order_query
from .garment_generation import _id
from .optimization import PREFIX
from .patrol_policy import _identity, _PAGE, _utc
from .patrol_run import LINE, RUN


_MS = timedelta(milliseconds=1)
_WEEK = timedelta(days=7)


def _catalog(run, cp, get):
    offset = cp['offset']
    page = listing_page(get, run.marketplace_seller_id, offset, active=True)
    items = [row['id'] for row in page['rows']]
    if (any(not isinstance(i, str) or not re.fullmatch(r'MLM[0-9]+', i) for i in items)
            or len(set(items)) != len(items) or cp.setdefault('total', page['total']) != page['total']):
        raise ValueError
    if cp['stage'] == 'catalog':
        if set(items).intersection(cp['items']):
            raise ValueError
        cp['items'].extend(items)
    elif cp['items'][offset:offset + len(items)] != items:
        raise ScreeningCheckError('verify_catalog', 'listing_search_changed', '商品清单已变化')
    cp['offset'] = page['next'] or 0
    if page['next'] is None:
        cp['stage'] = 'observe' if cp['stage'] == 'catalog' else 'verify'


def _groups(run, item_id, get):
    item = get('/marketplace/items/' + item_id)
    if (item.get('id') != item_id or str(item.get('seller_id')) != run.marketplace_seller_id
            or item.get('site_id') != run.site or not item.get('status')):
        raise ScreeningCheckError('listing', 'item_scope_mismatch', '商品身份或在售状态无法核验')
    info = dict(_identity(run), account_type='global', company_id=run.company_id.id, shop_id=run.shop_id.id)
    if item['status'] != 'active':
        raise ScreeningCheckError('listing', 'listing_status_changed', '在售清单与商品状态不符')
    if 'user_product_listing' in (item.get('tags') or []) or item.get('catalog_listing'):
        return [dict(target=dict(info, item_id=item_id), sku_qty={}, reason='unsupported_model')]
    try:
        scope = collect_preflight(get, item_id, run.site, run.seller_id, run.marketplace_seller_id, run.logistic_type)
        parent = get('/marketplace/items/' + scope['parent_id'])
        groups = verified_targets(info, item, parent, scope)
        # Parent and site IDs and display order differ. Only pair a size with its own site SKU.
        sizes = {str(v['id']): next((a.get('value_name') for a in v.get('attribute_combinations', [])
                                    if a.get('id') == 'SIZE'), None) for v in item.get('variations', [])}
        for group in groups:
            group['sku_sizes'] = {sku: sizes.get(sku) for sku in group['sku_qty']}
        return groups
    except ScreeningCheckError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError):
        # No unverified parent metadata belongs on an operator-visible line.
        return [dict(target=dict(info, item_id=item_id), sku_qty={}, reason='group_unverified')]


def _listing(run, cp, get):
    index = cp['offset']
    if index < len(cp['items']):
        item_id = cp['items'][index]
        groups = _groups(run, item_id, get)
        digest = canonical_hash(groups)
        if cp['stage'] == 'observe':
            cp.setdefault('digests', []).append(digest)
        else:
            if cp['digests'][index] != digest:
                raise ScreeningCheckError('verify', 'product_details_changed', '商品变体或库存变化')
            for group in groups:
                target = group['target']
                members = target.get('members', [])
                identity = canonical_hash(dict(company_id=run.company_id.id, shop_id=run.shop_id.id,
                                               item_id=item_id, members=members))
                run.env[LINE]._append(dict(
                    company_id=run.company_id.id, run_id=run.id, item_id=item_id, parent_id=target.get('parent_id'),
                    variant_key=target.get('variant_key') or '__listing__', signature=target.get('signature'),
                    variant_identity=identity if target.get('variant_key') else False, members=members,
                    site_members=target.get('site_members', []), sku_qty=group['sku_qty'],
                    decision=dict(target=target, sku_sizes=group.get('sku_sizes', {}),
                                  read_at=fields.Datetime.to_string(fields.Datetime.now())),
                    reasons=[group['reason']] if group['reason'] else []))
        cp['offset'] += 1
    if cp['offset'] == len(cp['items']):
        if cp['stage'] == 'observe':
            end = _utc(run.started_at)
            cp.update(stage='orders', offset=0, windows=[[(end - _WEEK).isoformat(), end.isoformat()]],
                      splits=[], orders={})
        else:
            orders = cp['orders']
            cp.clear()
            cp.update(stage='evaluate', orders=orders)


class _MoreDetails(Exception):
    pass


def _order_page(run, cp, get):
    """A bounded number of detail reads. Only replay validated detail fields within this page."""
    start, end = map(timestamp, cp['windows'][0])
    offset = cp['offset']
    query = paid_order_query(run.marketplace_seller_id, run.site, start, end)
    raw = get('/marketplace/orders/search', query + [('offset', str(offset))])
    if (str(raw.get('seller_id', run.marketplace_seller_id)) != run.marketplace_seller_id
            or raw.get('site_id', run.site) != run.site or raw.get('site', run.site) != run.site):
        raise OrderEvidenceError('order_scope_mismatch')
    paging, rows = raw['paging'], raw['results']
    total = paging['total']
    if (type(total) is not int or total < 0 or paging['limit'] != 50
            or type(paging.get('offset', offset)) is not int or paging.get('offset', offset) != offset
            or not isinstance(rows, list) or len(rows) > 50 or offset + len(rows) > total
            or cp.get('window_total', total) != total):
        raise OrderEvidenceError('pagination_incomplete')
    splits = cp['splits']
    if total > 1000:
        half = ((end - start) // _MS) // 2
        if not half:
            raise OrderEvidenceError('order_window_exceeded')
        mid = start + half * _MS
        splits.append(dict(end=end.isoformat(), remaining=total))
        cp['windows'][:1] = [[start.isoformat(), mid.isoformat()], [mid.isoformat(), end.isoformat()]]
        return
    if not rows and offset < total:
        raise OrderEvidenceError('pagination_incomplete')
    cp['window_total'] = total
    details = cp.setdefault('details', {})
    if details and cp['page_digest'] != canonical_hash(rows):
        raise OrderEvidenceError('order_search_changed')
    budget = len(details) + 5

    def detail(oid):
        if oid not in details:
            if len(details) == budget:
                raise _MoreDetails
            data = get('/marketplace/orders/' + oid)
            # Never checkpoint raw responses, customer data or credentials.
            entry = {k: data[k] for k in ('id', 'site_id', 'status', 'date_created') if k in data}
            entry.update(seller=dict(id=data['seller']['id']), context=dict(site=data['context']['site']))
            if isinstance(data.get('order_items'), list):
                entry['order_items'] = [dict(item=dict(id=row['item']['id'])) for row in data['order_items']]
            details[oid] = entry
        return details[oid]

    seen = set(cp.get('seen', []))
    scope = dict(site=run.site, seller_id=run.marketplace_seller_id, start=start, end=end,
                 wanted=set(cp['items']), seen=seen)
    try:
        pairs = paid_pairs(rows, detail, scope)
    except _MoreDetails:
        cp['page_digest'] = canonical_hash(rows)
        return
    for item, _ in pairs:
        cp['orders'][item] = cp['orders'].get(item, 0) + 1
    cp.pop('details')
    cp.pop('page_digest', None)
    cp.update(seen=sorted(seen), offset=offset + len(rows))
    if cp['offset'] == total:
        # Depth-first traversal. Every leaf contributes to its open ancestors.
        # Close each parent at its own boundary, before proceeding to a sibling.
        cp.pop('window_total')
        for parent in splits:
            parent['remaining'] -= total
            if parent['remaining'] < 0:
                raise OrderEvidenceError('order_search_changed')
        while splits and splits[-1]['end'] == end.isoformat():
            if splits.pop()['remaining']:
                raise OrderEvidenceError('order_search_changed')
        cp['windows'].pop(0)
        cp['offset'] = 0
        if not cp['windows']:
            cp.pop('seen')
            cp['stage'] = 'verify_catalog'


def _last_progress_time(progress):
    # Either field can describe an intermediate step of a multi-step publication.
    times = []
    for key in ('reconciled_at', 'last_completed_at'):
        value = progress.get(key)
        if isinstance(value, str) and len(value) == 19:
            try:
                times.append(fields.Datetime.to_datetime(value))
            except ValueError:
                continue
    return max(times, default=None)


def _published_scope(target, publication):
    """Ignore siblings. Ambiguous overlap cannot prove either a change or its absence."""
    preview = publication.preview
    scope = preview['target']
    if (preview.get('shop_id') != target['shop_id'] or preview.get('seller_id') != target['seller_id']
            or scope.get('model') != 'traditional' or scope.get('item_id') != target['item_id']
            or scope.get('parent_id') != target['parent_id']):
        raise ValueError
    selected = scope.get('selected_variant_id')
    group = scope.get('selected_group_variant_ids')
    if not selected and not group:
        if scope.get('variants'):
            raise ValueError
        return True
    members = group if group is not None else [selected]
    if (not isinstance(members, list) or not all(isinstance(m, str) and m.isdecimal() for m in members)
            or selected not in members or not target['members']):
        raise ValueError
    return bool(set(members).intersection(target['members']))


class PatrolScan(models.Model):
    _inherit = PREFIX + 'case'

    def _patrol_last_change(self, target: dict) -> dict:
        company, shop, item = target['company_id'], target['shop_id'], target['item_id']
        self._patrol_shop(shop)
        if self.env.company.id != company:
            raise ValidationError('巡检公司不匹配')
        publications = self.env[PREFIX + 'image.publication'].sudo()
        publications.flush_model(['company_id', 'case_id', 'state', 'preview'])
        self.flush_model(['shop_id', 'variant_item_id'])
        self.env[PREFIX + 'snapshot'].flush_model(['case_id', 'payload'])
        self.env.cr.execute("""
            SELECT p.id FROM meli_optimization_image_publication p
            JOIN meli_optimization_case c ON c.id = p.case_id
            WHERE p.company_id = %s AND c.shop_id = %s AND p.state = 'published'
              AND (c.variant_item_id = %s OR p.preview->'target'->>'item_id' = %s
                   OR EXISTS (SELECT FROM meli_optimization_snapshot s WHERE s.case_id = c.id
                              AND s.payload->>'item_id' = %s
                              AND (p.preview->>'snapshot_id' IS NULL OR s.id::text = p.preview->>'snapshot_id')))
        """, [company, shop, item, item, item])
        rows = publications.browse([row[0] for row in self.env.cr.fetchall()])
        observations = self.env[PREFIX + 'effect.observation'].sudo().search([
            ('company_id', '=', company), ('shop_id', '=', shop), ('item_id', '=', item),
            ('publication_id', 'in', rows.ids)])
        effects = {o.publication_id.id: o for o in observations}
        latest, pictures, unknown = None, None, False
        for row in rows:
            try:
                if not _published_scope(target, row):
                    continue
                obs = effects.get(row.id)
                progress = row.progress or {}
                verified = obs.verified_at if obs else _last_progress_time(progress)
                if not verified:
                    raise ValueError
                after = (obs.evidence.get('after') if obs else None) or progress.get('uploaded')
                if latest == verified and after != pictures:
                    unknown = True
                if not latest or verified > latest:
                    latest, pictures = verified, after
            except (KeyError, TypeError, ValueError, AttributeError):
                unknown = True
        if pictures and pictures != target.get('picture_ids'):
            unknown = True
        return dict(verified_at=_utc(latest) if latest else None, unknown=unknown)

    def _patrol_decide(self, run, line, orders):
        target = line.decision['target']
        reasons = list(line.reasons)
        history = dict(verified_at=None, unknown=False) if reasons else self._patrol_last_change(target)
        verified = history['verified_at']
        result = evaluate(line.sku_qty, orders, verified, _utc(run.started_at), run.criteria)
        if history['unknown']:
            reasons.append('history_unknown')
        reasons.extend(result['reasons'])
        review = history['unknown'] or result['stock'] is None or bool(line.reasons)
        state = 'check' if review else 'missed'
        if not reasons:
            state = 'preview' if run.mode == 'preview' else 'matched'
        result.update(line.decision, orders=orders, eligible=not reasons, reasons=reasons,
                      history_unknown=history['unknown'],
                      reference=None, allocation='not_evaluated')
        line._set(dict(state=state, decision=result, reasons=reasons, orders=orders,
                       last_verified_at=verified.replace(tzinfo=None) if verified else False))

    def _patrol_scan_step(self, run) -> dict:
        run.ensure_one()
        if run.state == 'queued':
            run._set(dict(started_at=fields.Datetime.now(), state='scanning',
                          checkpoint=dict(stage='catalog', offset=0, items=[])))
            return dict(state=run.state)
        if run.state != 'scanning':
            raise ValidationError('扫描已经结束')
        cp = deepcopy(run.checkpoint)
        stage = cp['stage']
        if stage == 'evaluate':
            lines = run.env[LINE]
            domain = [('run_id', '=', run.id)]
            line = lines.search(domain + [('state', '=', 'pending')], order='id', limit=1)
            if line:
                self._patrol_decide(run, line, cp['orders'].get(line.item_id, 0))
            else:
                matched = lines.search(domain + [('state', 'in', ['matched', 'preview'])])
                counts = dict(matched_items=len(set(matched.mapped('item_id'))), matched_variants=len(matched),
                              variants=lines.search_count(domain))
                if run.mode == 'preview':
                    counts.update(self._patrol_simulate(run, matched))
                else:
                    matched._set(dict(state='eligible'))
                counts['exceptions'] = lines.search_count(domain + [('state', '=', 'check')])
                run._set(dict(state='complete', counts=counts, finished_at=fields.Datetime.now(), checkpoint=None))
            return dict(state=run.state)
        try:
            shop = self._patrol_shop(run.shop_id.id, _identity(run))
            read = self._screen_reader(shop)
            cached = cache(read)
            self._screen_verify_identity(shop, cached)
            if stage in ('catalog', 'verify_catalog'):
                _catalog(run, cp, read)
            elif stage == 'orders':
                _order_page(run, cp, read)
            elif stage in ('observe', 'verify'):
                _listing(run, cp, cached)
            else:
                raise ValueError
        except (UserError, KeyError, TypeError, ValueError, AttributeError) as exc:
            code = 'invalid_evidence'
            if isinstance(exc, ScreeningCheckError):
                code = exc.code
                status = exc.details.get('http_status', 0)
                retry = code == 'platform_request_failed' or status in (408, 429) or status >= 500
                if retry and run.retry_count < 2:
                    delay = max(5 * (2 ** run.retry_count), exc.details.get('retry_after', 0))
                    run._set(dict(retry_count=run.retry_count + 1, diagnostics=dict(stage=stage, code=code),
                                  next_retry_at=fields.Datetime.now() + timedelta(seconds=delay)))
                    return dict(state=run.state, code=code)
            elif isinstance(exc, OrderEvidenceError):
                code = str(exc)
            run._set(dict(state='incomplete', finished_at=fields.Datetime.now(), checkpoint=None,
                          diagnostics=dict(stage=stage, code=code), next_retry_at=False))
            return dict(state=run.state, code=code)
        run._set(dict(checkpoint=cp, retry_count=0, next_retry_at=False, diagnostics=None))
        return dict(state=run.state)

    def _patrol_downstream(self, runs):
        complete = runs.filtered(lambda run: run.state == 'complete')
        counts = {rid: {} for rid in complete.ids}
        if counts:
            for run, state, number in self.env[LINE].sudo()._read_group(
                    [('company_id', '=', self.env.company.id), ('run_id', 'in', complete.ids)],
                    ['run_id', 'state'], ['__count']):
                counts[run.id][state] = number
        return counts

    def _patrol_results(self, page, run_id=None, filters=None, *, lines=False, policy_id=None):
        if (not _id(page, 0) or (run_id is not None and not _id(run_id))
                or (policy_id is not None and not _id(policy_id))
                or not isinstance(filters, dict) or filters.keys() - {'shop_id', 'state', 'item_id'}
                or ('shop_id' in filters and not _id(filters['shop_id']))
                or any(not isinstance(filters[k], str) or not filters[k] or len(filters[k]) > 64
                       for k in ('state', 'item_id') if k in filters)):
            raise ValidationError('巡检查询条件无效')
        shops = self._patrol_visible_shops()
        selected = self._wb_selection()
        domain = fields.Domain([('company_id', '=', self.env.company.id)])
        domain &= fields.Domain.OR([
            [('shop_id', '=', shop.id)] + [(k, '=', v) for k, v in _identity(shop).items()]
            for shop in shops.values() if selected is None or selected == shop.id])
        if run_id:
            domain &= fields.Domain('id', '=', run_id)
        if policy_id:
            domain &= fields.Domain('policy_id', '=', policy_id)
        if lines:
            domain = fields.Domain('run_id', 'any', domain) & fields.Domain('company_id', '=', self.env.company.id)
            for name, value in filters.items():
                term = fields.Domain(name, '=', value)
                if name == 'state':
                    complete = fields.Domain('run_id.state', '=', 'complete')
                    term = (term | ~complete) if value == 'pending' else (term & complete)
                domain &= term
        model = self.env[LINE if lines else RUN].sudo()
        total = model.search_count(domain)
        page = min(page, max(0, (total - 1) // _PAGE))
        records = model.search(domain, offset=page * _PAGE, limit=_PAGE, order='id desc')
        rows = []
        if lines:
            usages = {(u.line_id.id, u.attempt): u for u in self.env[PREFIX + 'patrol.usage'].sudo().search([
                ('company_id', '=', self.env.company.id), ('line_id', 'in', records.ids), ('origin', '=', 'patrol')])}
        else:
            downstream = self._patrol_downstream(records)
        for record in records:
            run = record.run_id if lines else record
            end = run.started_at
            row = dict(id=record.id, run_id=run.id, shop_id=run.shop_id.id, shop_name=shops[run.shop_id.id].name,
                       policy_id=run.policy_id.id, mode=run.mode, state=record.state, revision=record.revision,
                       started_at=fields.Datetime.to_string(end), window_start=fields.Datetime.to_string(end - _WEEK) if end else None)
            if lines:
                row.update(item_id=record.item_id, parent_id=record.parent_id, variant_key=record.variant_key,
                           members=record.members, site_members=record.site_members, sku_qty=record.sku_qty,
                           orders=record.orders,
                           last_verified_at=fields.Datetime.to_string(record.last_verified_at), reasons=record.reasons,
                           decision=record.decision, case_id=record.case_id.id, snapshot_id=record.snapshot_id.id)
                if run.state != 'complete':
                    row.update(state='pending', decision={}, reasons=[], orders=None)
                else:
                    usage = usages.get((record.id, record.attempt))
                    row.update(publication_id=record.publication_id.id, confirmation_id=record.confirmation_id.id,
                               plan_id=usage.plan_id.id if usage else None,
                               task_ids=(usage.task_ids or []) if usage else [])
            else:
                checkpoint = run.checkpoint or {}
                row.update(criteria=run.criteria, finished_at=fields.Datetime.to_string(run.finished_at),
                           counts=run.counts or {}, downstream=downstream.get(run.id, {}),
                           diagnostics=run.diagnostics or {},
                           stage=checkpoint.get('stage'), offset=checkpoint.get('offset'),
                           listing_total=checkpoint.get('total'), next_retry_at=fields.Datetime.to_string(run.next_retry_at))
            rows.append(row)
        if lines:
            complete = fields.Domain('run_id.state', '=', 'complete')
            counts = dict(model._read_group(domain & complete, ['state'], ['__count']))
            pending = total - sum(counts.values())
            if pending:
                counts['pending'] = counts.get('pending', 0) + pending
        else:
            counts = dict(model._read_group(domain, ['state'], ['__count']))
        return dict(rows=rows, page=page, total=total, limit=_PAGE, counts=counts)

    @api.model
    def workbench_patrol_runs(self, page=0, run_id=None, policy_id=None):
        return self._patrol_results(page, run_id, filters={}, policy_id=policy_id)

    @api.model
    def workbench_patrol_lines(self, run_id=None, page=0, filters=None):
        return self._patrol_results(page, run_id, {} if filters is None else filters, lines=True)
