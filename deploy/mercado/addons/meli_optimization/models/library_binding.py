"""Listing preferences for whole bestseller galleries, independent of garment references."""
from collections import defaultdict

from psycopg2.errors import UniqueViolation

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.meli_platform_adapter.transport import BffError

from .garment_binding import _checked_rows, _preview_target, _uuid, _STORE, _PAGE
from .garment_generation import _id
from .optimization import ExactJson, PREFIX, bounded
from .patrol_usage import USAGE, _object

MODEL = PREFIX + 'library.binding'


class LibraryBinding(models.Model):
    _name = MODEL
    _inherit = PREFIX + 'protected'
    _description = 'Preferred bestseller gallery for a shop listing'
    _internal_only = True
    _order = 'id desc'

    library_id = fields.Many2one(PREFIX + 'library', required=True, ondelete='restrict')
    group_key = fields.Char(required=True)
    source_item_id = fields.Char(required=True)
    shop_id = fields.Many2one('meli.independent.store', required=True, ondelete='restrict')
    site = fields.Char(required=True)
    seller_id = fields.Char(required=True)
    marketplace_seller_id = fields.Char(required=True)
    logistic_type = fields.Char(required=True)
    item_id = fields.Char(required=True)
    variant_keys = ExactJson(required=True)
    state = fields.Selection([('active', 'Active'), ('unbound', 'Unbound')], required=True, default='active')
    revision = fields.Integer(required=True, default=1)
    actor_id = fields.Many2one('res.users', required=True)
    bound_at = fields.Datetime(required=True, default=fields.Datetime.now)
    closed_by = fields.Many2one('res.users')
    closed_at = fields.Datetime()
    confirmed = fields.Boolean()
    request_key = fields.Char()
    request_hash = fields.Char()
    response = ExactJson()
    close_key = fields.Char()
    close_hash = fields.Char()

    _target = models.UniqueIndex(
        "(company_id, shop_id, site, item_id, group_key) WHERE state='active'", '该商品已绑定此图组')
    _source = models.Index('(company_id, group_key, state, id DESC)')
    _request = models.Constraint('UNIQUE(company_id, request_key)', '重复提交')
    _close = models.Constraint('UNIQUE(company_id, close_key)', '重复解绑')


class LibraryBindingWorkbench(models.Model):
    _inherit = PREFIX + 'case'

    def _library_links(self):
        return self.env[MODEL].with_context({}, allowed_company_ids=[self.env.company.id]).sudo()

    def _library_preferences(self, target):
        # Never transfer a preference across seller accounts after shop reassignment.
        domain = [(k, '=', target[k]) for k in (*_STORE, 'shop_id', 'item_id')]
        links = self._library_links().search(domain + [
            ('company_id', '=', self.env.company.id), ('state', '=', 'active')])
        return {link.group_key: [link.source_item_id, link.id] for link in links}

    def _library_binding_source(self, library_id):
        self._authorize('editor')
        if not _id(library_id):
            raise ValidationError('无效的爆款图组')
        entry = self.env[PREFIX + 'library'].search([
            ('id', '=', library_id), ('company_id', '=', self.env.company.id),
            ('collection_archived', '=', False), ('case_id.collection_archived', '=', False)])
        group = self._patrol_group(entry) if entry else {}
        if not group or group['source_platform'] == 'unknown':
            raise ValidationError('无法核验爆款图组来源')
        return entry, group

    def _library_binding_counts(self, entries, rows):
        if not entries or not self.env.user.has_group('meli_optimization.group_editor'):
            return
        keys = [self._patrol_group(entry).get('group_key') for entry in entries]
        counts = dict(self._library_links()._read_group(
            self._visible_bindings() & fields.Domain('group_key', 'in', [k for k in keys if k]),
            ['group_key'], ['__count']))
        for row, group in zip(rows, keys):
            row['binding_count'] = counts.get(group, 0)

    @api.model
    def workbench_library_binding_list(self, library_id, page=0):
        entry, group = self._library_binding_source(library_id)
        if not _id(page, 0):
            raise ValidationError('页码无效')
        links = self._library_links()
        domain = self._visible_bindings() & fields.Domain('group_key', '=', group['group_key'])
        total = links.search_count(domain)
        page = min(page, max(0, (total - 1) // _PAGE))
        batch = links.search(domain, limit=_PAGE, offset=page * _PAGE)
        digests = {img.get('sha256') for img in entry.payload.get('images', []) if isinstance(img, dict)}
        used = defaultdict(set)
        if batch:
            usages = self.env[USAGE].sudo().search([
                ('company_id', '=', self.env.company.id), ('state', '=', 'used'),
                ('shop_id', 'in', batch.shop_id.ids), ('item_id', 'in', batch.mapped('item_id'))])
            for u in usages:
                if u.group_key == group['group_key'] or digests.intersection(u.digests or []):
                    used[u.shop_id.id, u.item_id].add(u.variant_key)
        rows = []
        for link in batch:
            seen = used[link.shop_id.id, link.item_id]
            status = 'used' if set(link.variant_keys) <= seen else 'partial' if seen else 'unused'
            rows.append(dict(id=link.id, revision=link.revision, shop_id=link.shop_id.id,
                             item_id=link.item_id, usage=status))
        return dict(rows=rows, total=total, page=page, more=(page+1)*_PAGE < total)

    def _library_target_codes(self, target):
        lineage = self._patrol_lineage(target)
        if lineage['conflict'] or not lineage['case_ids']:
            return None
        case = self.browse(lineage['case_ids'][0])
        snap = self._wb_snapshot(case)
        if not snap:
            return None
        # Consult existing, scoped facts without creating a classification task.
        latest = self.env[PREFIX + 'patrol.line'].sudo().search([
            ('company_id', '=', self.env.company.id), ('case_id', '=', case.id),
            ('snapshot_id', '=', snap.id), ('variant_key', '=', target['variant_key'])], order='id desc', limit=1)
        if latest and _object(latest.decision.get('reference')).get('artifact_ids'):
            return self._patrol_category(latest, snap, preview=True)['code']
        return self._patrol_category(None, snap, preview=True)['code']

    def _library_binding_check(self, entry, group, rows):
        _checked_rows(rows)
        if any(set(r) != {'shop_id', 'item_id'} for r in rows):
            raise ValidationError('绑定仅接受店铺与商品 ID')
        gallery = self._patrol_catalog(set(), preferred={group['group_key']: [group['source_item_id'], None]},
                                       library_id=entry.id)
        if not gallery or len(set(gallery[0]['digests'])) != len(gallery[0]['digests']):
            raise ValidationError('该图组缺图、已失效或含重复图片，请检查爆款图库')
        code = gallery[0]['category']
        shops = {r['shop_id']: self._binding_shop(r['shop_id']) for r in rows}
        seen, details, changes = set(), [], []
        for row in rows:
            shop, item = shops[row['shop_id']], row['item_id']
            info = dict(row, reason='', title='', conflict=False)
            details.append(info)
            if (shop.id, item) in seen:
                info['reason'] = '商品重复'
                continue
            seen.add((shop.id, item))
            try:
                targets = [_preview_target(g, shop, item) for g in self._patrol_targets(shop.id, item)]
            except (ValidationError, BffError):
                targets = []
            if not targets or not all(targets):
                info['reason'] = '无法核验商品及全部变体，请检查所属店铺'
                continue
            prior = self._library_links().search([
                ('company_id', '=', self.env.company.id), ('shop_id', '=', shop.id), ('site', '=', shop.site),
                ('item_id', '=', item), ('group_key', '=', group['group_key'])], limit=1)
            if prior and prior.state == 'active':
                info['reason'] = '已绑定此图组'
                continue
            codes = {self._library_target_codes(t) for t in targets} - {None}
            info.update(title=targets[0]['title'], variants=len(targets), categories=sorted(codes),
                        conflict=bool(code and codes - {code}), previous=prior.id)
            changes.append(dict(company_id=self.env.company.id, shop_id=shop.id, item_id=item,
                                **{k:shop[k] for k in _STORE}, variant_keys=sorted(t['variant_key'] for t in targets),
                                library_id=entry.id, group_key=group['group_key'], source_item_id=group['source_item_id'],
                                actor_id=self.env.uid))
        digest = bounded([entry.id, entry.result_hash, self.env.uid, details, changes])
        return dict(rows=details, digest=digest, category=code, can_apply=all(not r['reason'] for r in details),
                    needs_confirmation=any(r['conflict'] for r in details)), changes, shops

    @api.model
    def workbench_library_binding_preview(self, library_id, rows):
        entry, group = self._library_binding_source(library_id)
        return self._library_binding_check(entry, group, rows)[0]

    @api.model
    def workbench_library_binding_apply(self, library_id, rows, digest, key, confirmed=False):
        entry, group = self._library_binding_source(library_id)
        _checked_rows(rows)
        key = _uuid(key)
        request = bounded([self.env.uid, library_id, rows, digest, confirmed])
        links = self._library_links()
        prior = links.search([('company_id', '=', self.env.company.id), ('request_key', '=', key)], limit=1)
        if prior:
            if prior.request_hash != request:
                raise ValidationError('请求标识已使用')
            for row in rows:
                self._binding_shop(row['shop_id'])
            return prior.response
        preview, changes, shops = self._library_binding_check(entry, group, rows)
        if not preview['can_apply'] or digest != preview['digest']:
            raise ValidationError('校验已失效或商品存在冲突，请重新校验')
        if preview['needs_confirmation'] and confirmed is not True:
            raise ValidationError('类别不一致，请确认后再绑定')
        self._binding_guard_stores(shops)
        for shop_id, item in sorted((v['shop_id'], v['item_id']) for v in changes):
            self._variant_creation_lock(shops[shop_id], item)
        entry._lock()
        for change in changes:
            change.update(confirmed=confirmed is True)
        changes[0].update(request_key=key, request_hash=request)
        try:
            with self.env.cr.savepoint():
                created = links._append(changes)
                response = dict(binding_ids=created.ids)
                created[:1]._set(dict(response=response))
                return response
        except UniqueViolation as exc:
            raise ValidationError('已绑定或重复请求，请刷新') from exc

    @api.model
    def workbench_library_binding_unbind(self, binding_id, rev, key):
        self._authorize('editor')
        if not _id(binding_id) or not _id(rev):
            raise ValidationError('绑定标识或版本无效')
        link = self._library_links().search([('company_id', '=', self.env.company.id), ('id', '=', binding_id)])
        if not link:
            raise AccessError('绑定不存在或无权访问')
        shop = self._binding_shop(link.shop_id.id)
        if any(link[k] != shop[k] for k in _STORE):
            raise AccessError('店铺身份已变化')
        key = _uuid(key)
        request = bounded([self.env.uid, link.id, rev])
        if link.close_key != key:
            self._binding_guard_stores([shop.id])
            self._variant_creation_lock(shop, link.item_id)
            link._lock()
            if link.revision != rev or link.state != 'active':
                raise ValidationError('绑定已变化，请刷新')
            link._set(dict(state='unbound', revision=rev+1, close_key=key, close_hash=request,
                           closed_at=fields.Datetime.now(), closed_by=self.env.uid))
        elif link.close_hash != request:
            raise ValidationError('解绑请求标识已使用')
        return dict(id=link.id, state=link.state)
