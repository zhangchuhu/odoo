"""One read-only shop scan. Each worker turn commits a page, listing or variant."""
from copy import deepcopy
from datetime import datetime, timedelta
from functools import cache
from types import SimpleNamespace
import re

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from ..domain import canonical_hash
from ..domain.image_publish import collect_preflight
from ..domain.patrol_filter import (
    compact_order_detail, compact_order_page, evaluate, filtered_paid_pairs, interval_elapsed, OrderEvidenceError,
)
from ..domain.patrol_target import verified_targets
from ..domain.screening import listing_page, ScreeningCheckError, timestamp
from .effect_sources import paid_order_query
from .garment_generation import _id
from .optimization import PREFIX
from .patrol_policy import _identity, _PAGE, _utc
from .patrol_run import LINE, RUN
from .screening import screen_reader, verify_screen_identity


_MS = timedelta(milliseconds=1)
_WEEK = timedelta(days=7)
_IMAGE_STATES = ('image_queued', 'generating', 'image_review', 'image_waiting', 'image_finishing')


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


def _listing_scope(run):
    return dict(_identity(run), account_type='global', company_id=run.company_id.id, shop_id=run.shop_id.id)


def _groups(run, item_id, get):
    return _read_groups(_listing_scope(run), item_id, get)


def _read_groups(info, item_id, get):
    run = SimpleNamespace(**info)
    item = get('/marketplace/items/' + item_id)
    if (item.get('id') != item_id or str(item.get('seller_id')) != run.marketplace_seller_id
            or item.get('site_id') != run.site or not item.get('status')):
        raise ScreeningCheckError('listing', 'item_scope_mismatch', '商品身份或在售状态无法核验')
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


def _listing(run, cp, get, lines):
    index = cp['offset']
    if index < len(cp['items']):
        item_id = cp['items'][index]
        groups = _read_groups(run.info, item_id, get)
        digest = canonical_hash(groups)
        if cp['stage'] == 'observe':
            cp.setdefault('digests', []).append(digest)
        else:
            if cp['digests'][index] != digest:
                raise ScreeningCheckError('verify', 'product_details_changed', '商品变体或库存变化')
            for group in groups:
                target = group['target']
                members = target.get('members', [])
                identity = canonical_hash(dict(company_id=run.company_id, shop_id=run.shop_id,
                                               item_id=item_id, members=members))
                lines.append(dict(
                    company_id=run.company_id, run_id=run.id, item_id=item_id, parent_id=target.get('parent_id'),
                    variant_key=target.get('variant_key') or '__listing__', signature=target.get('signature'),
                    variant_identity=identity if target.get('variant_key') else False, members=members,
                    site_members=target.get('site_members', []), sku_qty=group['sku_qty'],
                    decision=dict(target=target, sku_sizes=group.get('sku_sizes', {}),
                                  read_at=fields.Datetime.to_string(fields.Datetime.now())),
                    reasons=[group['reason']] if group['reason'] else []))
        cp['offset'] += 1
    if cp['offset'] == len(cp['items']):
        if cp['stage'] == 'observe':
            restart_orders(cp, run.started_at)
        else:
            for key in ('items', 'digests', 'offset', 'total', 'windows', 'splits'):
                cp.pop(key, None)
            cp['stage'] = 'evaluate'


class _MoreDetails(Exception):
    pass


class _OrderDrift(Exception):
    """The source changed between two otherwise valid reads."""


def restart_orders(cp: dict, end: datetime) -> dict:
    """Keep the product observations and the original cutoff, discard every order window."""
    end = _utc(end)
    for key in ('seen', 'window_total', 'groups_total', 'details', 'page_digest', 'order_page'):
        cp.pop(key, None)
    cp.update(version=2, stage='orders', offset=0, orders={}, groups_done=0,
              windows=[[(end - _WEEK).isoformat(), end.isoformat()]], splits=[])
    cp.setdefault('order_restarts', 0)
    return cp


def _order_page(run, cp, get):
    # Redo uses a fresh window, potentially days after the original patrol.
    end = timestamp(cp['end']) if 'end' in cp else run.started_at
    if cp.get('version') != 2:
        restart_orders(cp, end)
    try:
        _read_order_page(run, cp, get)
    except _OrderDrift:
        restart_orders(cp, end)
        cp['order_restarts'] += 1
        if cp['order_restarts'] >= 3:
            raise OrderEvidenceError('order_search_changed') from None
    return cp


def _order_search(scope, offset, expected, get):
    query = paid_order_query(scope['seller_id'], scope['site'], scope['start'], scope['end'])
    raw = get('/marketplace/orders/search', query + [('offset', str(offset))])
    if (str(raw.get('seller_id', scope['seller_id'])) != scope['seller_id']
            or raw.get('site_id', scope['site']) != scope['site'] or raw.get('site', scope['site']) != scope['site']):
        raise OrderEvidenceError('order_scope_mismatch')
    paging, rows = raw['paging'], raw['results']
    total = paging['total']
    if (type(total) is not int or total < 0 or paging['limit'] != 50
            or type(paging.get('offset', offset)) is not int or paging.get('offset', offset) != offset
            or not isinstance(rows, list) or len(rows) > 50 or (rows and offset + len(rows) > total)
            or (not rows and offset < total <= 1000)):
        raise OrderEvidenceError('pagination_incomplete')
    if expected is not None and total != expected:
        # Wrong seller, malformed evidence and duplicate IDs remain hard failures.
        compact_order_page(rows, scope)
        raise _OrderDrift
    return total, rows


def _read_order_page(run, cp, get):
    start, end = map(timestamp, cp['windows'][0])
    offset, splits = cp['offset'], cp['splits']
    scope = dict(site=run.site, seller_id=run.marketplace_seller_id, start=start, end=end,
                 wanted=set(cp['items']), seen=set(cp.get('seen', [])))
    if 'order_page' in cp:
        total, rows = cp['window_total'], cp['order_page']
    else:
        total, rows = _order_search(scope, offset, cp.get('window_total'), get)
        cp.setdefault('groups_total', total)
        cp.setdefault('groups_done', 0)
        if total > 1000:
            compact_order_page(rows, scope)
            half = ((end - start) // _MS) // 2
            if not half:
                raise OrderEvidenceError('order_window_exceeded')
            mid = start + half * _MS
            splits.append(dict(end=end.isoformat(), remaining=total))
            cp['windows'][:1] = [[start.isoformat(), mid.isoformat()], [mid.isoformat(), end.isoformat()]]
            return
        cp['window_total'] = total

    details = dict(cp.get('details', {}))
    budget = len(details) + 5

    def detail(oid):
        if oid not in details:
            if len(details) == budget:
                raise _MoreDetails
            details[oid] = get('/marketplace/orders/' + oid)
        return details[oid]

    seen = scope['seen'].copy()
    try:
        pairs = filtered_paid_pairs(rows, detail, dict(scope, seen=seen))
    except _MoreDetails:
        # Every cached detail has passed validation. Check the remaining search
        # references too before retaining any data for a subsequent turn.
        cp['order_page'] = compact_order_page(rows, scope)
        cp['details'] = {oid: compact_order_detail(data) for oid, data in details.items()}
        return
    if 'order_page' in cp:
        _, fresh = _order_search(scope, offset, total, get)
        if compact_order_page(fresh, scope) != rows:
            raise _OrderDrift
        cp.pop('order_page')
        cp.pop('details')
    for item, _ in pairs:
        cp['orders'][item] = cp['orders'].get(item, 0) + 1
    cp['groups_done'] += len(rows)
    cp.update(seen=sorted(seen), offset=offset + len(rows))
    if cp['offset'] == total:
        # Depth-first traversal. Every leaf contributes to its open ancestors.
        # Close each parent at its own boundary, before proceeding to a sibling.
        cp.pop('window_total')
        for parent in splits:
            parent['remaining'] -= total
            if parent['remaining'] < 0:
                raise _OrderDrift
        while splits and splits[-1]['end'] == end.isoformat():
            if splits.pop()['remaining']:
                raise _OrderDrift
        cp['windows'].pop(0)
        cp['offset'] = 0
        if not cp['windows']:
            cp.pop('seen')
            cp['stage'] = 'verify_catalog'


def scan_progress(cp, diagnostics):
    """Only aggregate counters may cross the workbench boundary."""
    return dict(stage=cp.get('stage'), groups_done=cp.get('groups_done', 0),
                groups_total=cp.get('groups_total'), order_restarts=cp.get('order_restarts', 0),
                page_details_done=len(cp.get('details', {})), db_deferrals=(diagnostics or {}).get('db_deferrals', 0),
                last_progress_at=cp.get('last_progress_at'))


def read_scan_step(snapshot, get):
    """Run one bounded read with no recordsets, cursors or writes."""
    cp = deepcopy(snapshot['checkpoint'])
    stage = cp['stage']
    run = SimpleNamespace(**snapshot['info'], info=snapshot['info'],
                          id=snapshot['id'], started_at=snapshot['started_at'])
    lines = []
    try:
        cached = cache(get)
        verify_screen_identity(run, cached)
        if stage in ('catalog', 'verify_catalog'):
            _catalog(run, cp, get)
        elif stage == 'orders':
            _order_page(run, cp, get)
        elif stage in ('observe', 'verify'):
            _listing(run, cp, cached, lines)
        else:
            raise ValueError
    except ScreeningCheckError as exc:
        status = exc.details.get('http_status', 0)
        retry = exc.code == 'platform_request_failed' or status in (408, 429) or status >= 500
        return dict(code=exc.code, retry=retry, retry_after=exc.details.get('retry_after', 0))
    except OrderEvidenceError as exc:
        return dict(code=str(exc), progress=scan_progress(cp, {}))
    except (UserError, KeyError, TypeError, ValueError, AttributeError):
        return dict(code='invalid_evidence')
    return dict(checkpoint=cp, lines=lines)


def _last_progress_time(progress):
    # Either field can describe an intermediate step of a multi-step publication.
    if not isinstance(progress, dict):
        return None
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
    """Only explicit SKU matches count. A listing-wide update belongs to the default group only."""
    preview = publication.preview
    if not isinstance(preview, dict):
        return False
    scope = preview.get('target')
    if (not isinstance(scope, dict) or preview.get('shop_id') != target['shop_id']
            or preview.get('seller_id') != target['seller_id'] or scope.get('model') != 'traditional'
            or scope.get('item_id') != target['item_id'] or scope.get('parent_id') != target['parent_id']):
        return False
    selected = scope.get('selected_variant_id')
    group = scope.get('selected_group_variant_ids')
    if not selected and not group:
        return not target['members'] and not scope.get('variants')
    members = group if group is not None else [selected]
    if (not isinstance(members, list) or not all(isinstance(m, str) and m.isdecimal() for m in members)
            or selected not in members):
        return False
    return bool(set(members).intersection(target['members']))


def _basic_screen(qty, orders, end, criteria, issues=()):
    """An explicit filter miss takes precedence even when another input is unknown."""
    result = evaluate(qty, orders, None, end, criteria)
    misses = [r for r in result['reasons'] if r in ('stock_gt', 'orders_lt', 'size_mode')]
    if misses:
        result.update(reasons=misses, history_skipped=True)
        return result, 'missed'
    if issues or not result['eligible']:
        result.update(eligible=False, reasons=[*issues, *result['reasons']], history_skipped=True)
        return result, 'check'
    return result, None


def _apply_interval(result, history, end, criteria):
    verified = history['verified_at']
    if history['unknown']:
        result.update(eligible=False, reasons=['history_unknown'])
        return result, verified, 'check'
    if not interval_elapsed(verified, end, criteria['days_gt']):
        result.update(eligible=False, reasons=['days_gt'])
        return result, verified, 'missed'
    return result, verified, None


def _mark_missed(line, qty, result, verified=None):
    decision = dict(line.decision, **result, read_at=fields.Datetime.to_string(fields.Datetime.now()))
    line._set(dict(state='missed', sku_qty=qty, decision=decision, reasons=result['reasons'], next_retry_at=False,
                   last_verified_at=verified.replace(tzinfo=None) if verified else False))
    return dict(state='missed', code=result['reasons'][0])


class PatrolScan(models.Model):
    _inherit = PREFIX + 'case'

    def _patrol_last_change(self, target: dict) -> dict:
        company, shop, item = target['company_id'], target['shop_id'], target['item_id']
        self._patrol_shop(shop)
        if self.env.company.id != company:
            raise ValidationError('巡检公司不匹配')
        publications = self.env[PREFIX + 'image.publication'].sudo()
        publications.flush_model(['company_id', 'case_id', 'state', 'preview'])
        self.flush_model(['shop_id'])
        self.env.cr.execute("""
            SELECT p.id FROM meli_optimization_image_publication p
            JOIN meli_optimization_case c ON c.id = p.case_id
            WHERE p.company_id = %s AND c.shop_id = %s AND p.state = 'published'
              AND p.preview->'target'->>'item_id' = %s
        """, [company, shop, item])
        rows = publications.browse([row[0] for row in self.env.cr.fetchall()])
        observations = self.env[PREFIX + 'effect.observation'].sudo().search([
            ('company_id', '=', company), ('shop_id', '=', shop), ('item_id', '=', item),
            ('publication_id', 'in', rows.ids)])
        effects = {o.publication_id.id: o for o in observations}
        latest, unknown = None, False
        for row in rows:
            if not _published_scope(target, row):
                continue
            obs = effects.get(row.id)
            verified = obs.verified_at if obs else _last_progress_time(row.progress or {})
            if not verified:
                # A known success with a missing timestamp cannot prove the interval.
                unknown = True
            elif not latest or verified > latest:
                latest = verified
        return dict(verified_at=_utc(latest) if latest else None, unknown=unknown)

    def _patrol_screen(self, target, qty, orders, end, criteria, *, issues=()):
        result, state = _basic_screen(qty, orders, end, criteria, issues)
        if state:
            return result, None, state
        return _apply_interval(result, self._patrol_last_change(target), end, criteria)

    def _patrol_decide(self, run, line, orders):
        result, verified, state = self._patrol_screen(
            line.decision['target'], line.sku_qty, orders, _utc(run.started_at), run.criteria, issues=line.reasons)
        if not state:
            state = 'preview' if run.mode == 'preview' else 'matched'
        decision = dict(line.decision, **result, orders=orders, history_unknown='history_unknown' in result['reasons'],
                        reference=None, allocation='not_evaluated')
        line._set(dict(state=state, decision=decision, reasons=result['reasons'], orders=orders,
                       last_verified_at=verified.replace(tzinfo=None) if verified else False))

    def _patrol_scan_reader(self, shop):
        # Use the same snapshot as _patrol_shop, without locking the token sync row.
        auth = shop.sudo()
        if (not auth.access_token or not auth.expires_at
                or auth.expires_at <= fields.Datetime.now() + timedelta(minutes=2)):
            raise ValidationError('当前没有可用令牌')
        return screen_reader(auth.access_token, shop.seller_id)

    def _patrol_scan_snapshot(self, run):
        shop = self._patrol_shop(run.shop_id.id, _identity(run))
        read = self._patrol_scan_reader(shop)
        return dict(id=run.id, info=_listing_scope(run), started_at=run.started_at,
                    checkpoint=deepcopy(run.checkpoint)), read

    def _patrol_scan_values(self, run, result):
        now = fields.Datetime.now()
        if result.get('code'):
            diagnostics = dict(stage=run.checkpoint['stage'], code=result['code'])
            if result.get('retry') and run.retry_count < 2:
                delay = max(5 * (2 ** run.retry_count), result.get('retry_after', 0))
                return dict(retry_count=run.retry_count + 1, diagnostics=diagnostics,
                            next_retry_at=now + timedelta(seconds=delay))
            progress = result.get('progress') or scan_progress(run.checkpoint, diagnostics)
            return dict(state='incomplete', finished_at=now, checkpoint=None, counts=dict(progress=progress),
                        diagnostics=diagnostics, next_retry_at=False)
        for values in result['lines']:
            run.env[LINE]._append(deepcopy(values))
        cp = dict(result['checkpoint'], last_progress_at=fields.Datetime.to_string(now))
        return dict(checkpoint=cp, retry_count=0, next_retry_at=False, diagnostics=None)

    def _patrol_scan_local(self, run):
        now = fields.Datetime.now()
        stamp = fields.Datetime.to_string(now)
        if run.state == 'queued':
            return dict(started_at=now, state='scanning', next_retry_at=False, diagnostics=None,
                        checkpoint=dict(version=2, stage='catalog', offset=0, items=[], last_progress_at=stamp))
        if run.state != 'scanning' or run.checkpoint['stage'] != 'evaluate':
            raise ValidationError('巡检阶段不匹配')
        cp = dict(run.checkpoint, last_progress_at=stamp)
        lines = run.env[LINE]
        domain = [('run_id', '=', run.id)]
        line = lines.search(domain + [('state', '=', 'pending')], order='id', limit=1)
        if line:
            self._patrol_decide(run, line, cp['orders'].get(line.item_id, 0))
            return dict(checkpoint=cp, diagnostics=None, next_retry_at=False)
        matched = lines.search(domain + [('state', 'in', ['matched', 'preview'])])
        counts = dict(matched_items=len(set(matched.mapped('item_id'))), matched_variants=len(matched),
                      variants=lines.search_count(domain), progress=scan_progress(cp, {}))
        if run.mode == 'preview':
            counts.update(self._patrol_simulate(run, matched))
        else:
            matched._set(dict(state='eligible'))
        counts['exceptions'] = lines.search_count(domain + [('state', '=', 'check')])
        return dict(state='complete', counts=counts, finished_at=now, checkpoint=None,
                    diagnostics=None, next_retry_at=False)

    def _patrol_scan_step(self, run) -> dict:
        # Never enter platform I/O through the inline dispatcher.
        run.ensure_one()
        run._set(self._patrol_scan_local(run))
        return dict(state=run.state)

    def _patrol_downstream(self, runs, stamp, *, detail=False):
        # Poll only the authorized page. Avoid loading checkpoints, decisions and QC
        # evidence just to determine whether the browser needs new data.
        runs.fetch(['state', 'revision', 'write_date'])
        stamp.append([[r.id, r.state, r.revision, str(r.write_date)] for r in runs])
        complete = runs.filtered(lambda run: run.state == 'complete')
        counts = {rid: {} for rid in complete.ids}
        if counts:
            for run, state, number, revisions in self.env[LINE].sudo()._read_group(
                    [('company_id', '=', self.env.company.id), ('run_id', 'in', complete.ids)],
                    ['run_id', 'state'], ['__count', 'revision:sum'], order='run_id, state'):
                counts[run.id][state] = number
                if detail:
                    stamp.append([run.id, state, number, revisions])
            live_runs = [rid for rid, states in counts.items() if states.get('generating')]
            if live_runs:
                for rid in live_runs:
                    del counts[rid]['generating']
                lines = self.env[LINE].sudo().search_fetch([('company_id', '=', self.env.company.id),
                    ('run_id', 'in', live_runs), ('state', '=', 'generating')], ['run_id'])
                progress = self._patrol_image_progress(lines, stamp=stamp if detail else None)
                for line in lines:
                    states = counts[line.run_id.id]
                    key = progress.get(line.id, {}).get('state', 'generating')
                    states[key] = states.get(key, 0) + 1
        stamp.append([counts[rid] for rid in complete.ids])
        return counts, canonical_hash(stamp)

    @api.model
    def workbench_patrol_progress(self, view, version, page=0, run_id=None, policy_id=None, detail=None):
        """Return only an unchanged marker on a hit. Never trust a version for authorization."""
        if (not isinstance(version, str) or not re.fullmatch(r'[0-9a-f]{64}', version)
                or view not in ('jobs', 'history', 'detail')
                or (view == 'detail') != (run_id is not None)
                or (view != 'history' and policy_id is not None)
                or (view != 'detail' and detail is not None)):
            raise ValidationError('巡检进度参数无效')
        if view == 'jobs':
            return self._patrol_policy_page(page, version)
        return self._patrol_results(page, run_id, {}, policy_id=policy_id, version=version, detail=detail)

    @staticmethod
    def _patrol_validate_filters(filters):
        if (not isinstance(filters, dict) or filters.keys() - {'shop_id', 'state', 'item_id', 'id'}
                or any(not _id(filters[k]) for k in ('shop_id', 'id') if k in filters)
                or any(not isinstance(filters[k], str) or not filters[k] or len(filters[k]) > 64
                       for k in ('state', 'item_id') if k in filters)):
            raise ValidationError('巡检查询条件无效')

    def _patrol_results(self, page, run_id, filters, *, lines=False, policy_id=None, version=None, detail=None):
        if (not _id(page, 0) or (run_id is not None and not _id(run_id))
                or (policy_id is not None and not _id(policy_id))):
            raise ValidationError('巡检查询条件无效')
        self._patrol_validate_filters(filters)
        if detail is not None:
            if (not run_id or not isinstance(detail, dict) or detail.keys() != {'page', 'filters'}
                    or not _id(detail['page'], 0)):
                raise ValidationError('巡检明细条件无效')
            self._patrol_validate_filters(detail['filters'])
        self._authorize()
        shops = self._patrol_visible_shops(self._wb_selection())
        domain = fields.Domain([('company_id', '=', self.env.company.id)])
        domain &= fields.Domain.OR([
            [('shop_id', '=', shop.id)] + [(k, '=', v) for k, v in _identity(shop).items()]
            for shop in shops.values()])
        if run_id:
            domain &= fields.Domain('id', '=', run_id)
        elif not lines:
            # Archive only the history list. Jobs, approvals and deep links still
            # need the original runs, even after their scans have finished.
            params = self.env['ir.config_parameter'].sudo()
            for shop_id in shops:
                key = f'meli_optimization.patrol_history_archived.{self.env.company.id}.{shop_id}'
                raw = params.get_param(key, '')
                archived = [int(v) for v in raw.split(',') if re.fullmatch(r'[1-9][0-9]{0,9}', v) and _id(int(v))]
                if archived:
                    domain &= ~fields.Domain([('shop_id', '=', shop_id), ('id', 'in', archived),
                                              ('state', 'in', ['complete', 'incomplete'])])
        if policy_id:
            domain &= fields.Domain('policy_id', '=', policy_id)
        result = self._patrol_page(domain, shops, page, lines, filters, run_id, policy_id, version, detail)
        # Reuse the same authorized domain and transaction for the header and visible page.
        if detail is not None and result.get('rows') and result['rows'][0]['state'] == 'complete':
            line_filters = dict(detail['filters'])
            line_page = detail['page']
            state = line_filters.get('state')
            if state in _IMAGE_STATES and not result['rows'][0]['downstream'].get(state):
                line_filters.pop('state')
                line_page = 0
            result['lines'] = self._patrol_page(domain, shops, line_page, True, line_filters)
        return result

    def _patrol_page(self, domain, shops, page, lines, filters, run_id=None, policy_id=None, version=None, detail=None):
        if lines:
            domain = fields.Domain('run_id', 'any', domain) & fields.Domain('company_id', '=', self.env.company.id)
            for name, value in filters.items():
                term = fields.Domain(name, '=', 'generating' if name == 'state' and value in _IMAGE_STATES else value)
                if name == 'state':
                    complete = fields.Domain('run_id.state', '=', 'complete')
                    term = (term | ~complete) if value == 'pending' else (term & complete)
                domain &= term
        model = self.env[LINE if lines else RUN].sudo()
        if lines and filters.get('state') in _IMAGE_STATES:
            live = model.search(domain)
            progress = self._patrol_image_progress(live)
            domain &= fields.Domain('id', 'in', [lid for lid in live.ids
                if progress.get(lid, {}).get('state', 'generating') == filters['state']])
        # A short first page is its own count, especially the empty approval queue.
        total = model.search_count(domain) if page else None
        if total is not None:
            page = min(page, max(0, (total - 1) // _PAGE))
        projection = (['run_id', 'state', 'item_id', 'parent_id', 'variant_key', 'members', 'site_members',
                       'sku_qty', 'orders', 'last_verified_at', 'reasons', 'decision', 'case_id', 'snapshot_id',
                       'attempt', 'revision', 'publication_id', 'confirmation_id'] if lines
                      else ['state', 'revision', 'write_date'])
        records = model.search_fetch(domain, projection, offset=page * _PAGE, limit=_PAGE, order='id desc')
        if total is None:
            total = len(records) if len(records) < _PAGE else model.search_count(domain)
        if lines and not total:
            return dict(rows=[], page=0, total=0, limit=_PAGE, counts={})
        rows = []
        if lines:
            active_links = self._patrol_active_links(records)
            image_progress = self._patrol_image_progress(records.filtered(
                lambda l: l.state == 'generating' and l.run_id.state == 'complete'), details=True)
            usages = {(u.line_id.id, u.attempt): u for u in self.env[PREFIX + 'patrol.usage'].sudo().search([
                ('company_id', '=', self.env.company.id), ('line_id', 'in', records.ids), ('origin', '=', 'patrol')])}
        else:
            stamp = ['runs', page, total, run_id, policy_id, detail, [[shop.id, shop.name] for shop in shops.values()]]
            downstream, current = self._patrol_downstream(records, stamp, detail=bool(run_id))
            if current == version:
                return {'unchanged': True}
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
                    if record.id in active_links:
                        row['active_patrols'] = active_links[record.id]
                    if record.id in image_progress:
                        row['image_progress'] = image_progress[record.id]
                    row.update(publication_id=record.publication_id.id, confirmation_id=record.confirmation_id.id,
                               plan_id=usage.plan_id.id if usage else None,
                               task_ids=(usage.task_ids or []) if usage else [])
            else:
                checkpoint = run.checkpoint or {}
                row.update(criteria=run.criteria, finished_at=fields.Datetime.to_string(run.finished_at),
                           counts=run.counts or {}, downstream=downstream.get(run.id, {}),
                           diagnostics=run.diagnostics or {},
                           progress=(run.counts or {}).get('progress') or scan_progress(checkpoint, run.diagnostics),
                           stage=checkpoint.get('stage'), offset=checkpoint.get('offset'),
                           listing_total=checkpoint.get('total'), next_retry_at=fields.Datetime.to_string(run.next_retry_at))
            rows.append(row)
        if total == len(rows):
            counts = {}
            for row in rows:
                counts[row['state']] = counts.get(row['state'], 0) + 1
        elif lines:
            complete = fields.Domain('run_id.state', '=', 'complete')
            counts = dict(model._read_group(domain & complete, ['state'], ['__count']))
            pending = total - sum(counts.values())
            if pending:
                counts['pending'] = counts.get('pending', 0) + pending
        else:
            counts = dict(model._read_group(domain, ['state'], ['__count']))
        result = dict(rows=rows, page=page, total=total, limit=_PAGE, counts=counts)
        if not lines:
            result['version'] = current
        return result

    @api.model
    def workbench_patrol_runs(self, page=0, run_id=None, policy_id=None, detail=None):
        return self._patrol_results(page, run_id, filters={}, policy_id=policy_id, detail=detail)

    @api.model
    def workbench_patrol_lines(self, run_id=None, page=0, filters=None):
        return self._patrol_results(page, run_id, {} if filters is None else filters, lines=True)
