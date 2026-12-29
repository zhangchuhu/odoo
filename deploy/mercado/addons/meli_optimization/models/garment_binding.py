"""Verified, company-local links between garments and listing picture groups."""
import re
import uuid

from psycopg2.errors import UniqueViolation

from odoo import api, fields, models
from odoo.exceptions import AccessError, ConcurrencyError, ValidationError
from odoo.addons.meli_platform_adapter.transport import BffError

from ..domain import canonical_hash
from ..domain.garment_selection import color_name
from .garment_generation import _company_images, _id
from .optimization import ExactJson, PREFIX, bounded


_MODEL = PREFIX + 'garment.binding'
_STORE = ('site', 'seller_id', 'marketplace_seller_id', 'logistic_type')
_TARGET = ('company_id', 'shop_id', 'site', 'item_id', 'variant_key')
_BIND_FIELDS = set(_TARGET + _STORE + ('parent_id', 'members', 'site_members', 'signature', 'label'))
_PAGE = 20


class GarmentBinding(models.Model):
    _name = _MODEL
    _inherit = PREFIX + 'protected'
    _description = 'Garment listing variant binding'
    _internal_only = True
    _order = 'id desc'

    garment_id = fields.Many2one(PREFIX + 'garment', required=True, ondelete='restrict')
    shop_id = fields.Many2one('meli.independent.store', required=True, ondelete='restrict')
    site = fields.Char(required=True)
    seller_id = fields.Char(required=True)
    marketplace_seller_id = fields.Char(required=True)
    logistic_type = fields.Char(required=True)
    item_id = fields.Char(required=True)
    parent_id = fields.Char(required=True)
    variant_key = fields.Char(required=True)
    label = fields.Char(required=True)
    signature = fields.Char(required=True)
    members = ExactJson(required=True)
    site_members = ExactJson(required=True)
    anchor_digest = fields.Char()
    state = fields.Selection([(s, s) for s in ('active', 'unbound', 'replaced')], required=True, default='active')
    revision = fields.Integer(required=True, default=1)
    actor_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    bound_at = fields.Datetime(required=True, default=fields.Datetime.now)
    closed_by = fields.Many2one('res.users', ondelete='restrict')
    closed_at = fields.Datetime()
    # The batch's first binding and each unbind tombstone share one UUID namespace.
    operation = fields.Selection([('apply', 'Apply'), ('unbind', 'Unbind')], required=True, default='apply')
    request_key = fields.Char()
    request_hash = fields.Char()
    response = ExactJson()

    _one_active = models.UniqueIndex(
        "(company_id, shop_id, site, item_id, variant_key) WHERE state = 'active'", '该目标已绑定')
    _source = models.Index('(company_id, garment_id, state, id DESC)')
    _history = models.Index('(company_id, shop_id, site, item_id, variant_key)')
    _one_request = models.Constraint('UNIQUE(company_id, request_key)', '重复绑定或解绑请求')

    def _same_shop(self, shop):
        return self.shop_id.id == shop.id and all(self[k] == shop[k] for k in _STORE)


def _checked_rows(rows):
    allowed = {'shop_id', 'item_id', 'variant_key', 'anchor_line_id', 'replace_id', 'replace_rev'}
    if not isinstance(rows, list) or not rows:
        raise ValidationError('请指定绑定目标')
    bounded(rows)
    for row in rows:
        if (not isinstance(row, dict) or row.keys() - allowed or not _id(row.get('shop_id'))
                or not isinstance(row.get('item_id'), str) or not re.fullmatch('MLM[0-9]{1,20}', row['item_id'])
                or not isinstance(row.get('variant_key', ''), str)
                or ('replace_id' in row) != ('replace_rev' in row)
                or any(k in row and not _id(row[k]) for k in ('replace_id', 'replace_rev', 'anchor_line_id'))):
            raise ValidationError('绑定目标、同色依据或改绑版本无效')


def _uuid(value):
    try:
        return str(uuid.UUID(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValidationError('请求标识无效') from exc


def _preview_target(group, shop, item):
    # Ownership failures can still carry listing metadata. Keep the placeholder
    # for multi-group selection, but never display unverified fields.
    target = group['target']
    if (group['reason'] or target['company_id'] != shop.company_id.id
            or target['shop_id'] != shop.id or target['item_id'] != item
            or any(target[k] != shop[k] for k in _STORE)):
        return None
    return target


def _matches(binding, target):
    if binding.parent_id != target['parent_id'] or binding.signature != target['signature']:
        return False
    # Size additions/removals are safe only for a verified group with shared members.
    return (binding.members == target['members'] and binding.site_members == target['site_members']) or (
        bool(set(binding.members).intersection(target['members']))
        and bool(set(binding.site_members).intersection(target['site_members'])))


class GarmentBindingWorkbench(models.Model):
    _inherit = PREFIX + 'case'

    def _bindings(self):
        # Direct ORM reads would bypass shop access checks, including on historic sellers.
        return self.env[_MODEL].with_context({}, allowed_company_ids=[self.env.company.id]).sudo()

    def _binding_shop(self, shop_id):
        shop = self._wb_store(shop_id)
        try:
            self._screen_shop(shop_id)
        except BffError as exc:
            raise AccessError('缺少店铺读取权限') from exc
        if shop.site != 'MLM' or shop.account_type != 'global':
            raise AccessError('仅支持墨西哥跨境店铺')
        return shop

    def _visible_bindings(self):
        stores = self.env['meli.independent.store']
        domains = []
        if stores.has_access('read'):
            stores = stores.search([('company_id', '=', self.env.company.id), ('state', '=', 'connected')])
            for store in stores:
                try:
                    shop = self._binding_shop(store.id)
                except (AccessError, ValidationError):
                    continue
                domains.append([('shop_id', '=', shop.id)] + [(k, '=', shop[k]) for k in _STORE])
        active = fields.Domain([('company_id', '=', self.env.company.id), ('state', '=', 'active')])
        return active & fields.Domain.OR(domains)

    def _binding_history(self, target):
        domain = [(k, '=', target[k]) for k in _TARGET]
        return self._bindings().search(domain + [('operation', '=', 'apply')])

    def _binding_replay(self, operation, key, request):
        prior = self._bindings().search([('company_id', '=', self.env.company.id),
                                         ('request_key', '=', key)], limit=1)
        if prior and (prior.operation != operation or prior.request_hash != request):
            raise ValidationError('请求标识已用于其他操作')
        return prior.response if prior else None

    def _patrol_binding(self, target):
        self._garment_access()
        shop = self._binding_shop(target['shop_id'])
        if (target['company_id'] != self.env.company.id or target['seller_id'] != shop.seller_id
                or any(target[k] != shop[k] for k in _STORE if k in target)):
            raise AccessError('目标店铺身份已变化')
        history = self._binding_history(target)
        current = history.filtered(lambda r: r.state == 'active')
        reason = ''
        if current and (not current._same_shop(shop) or not _matches(current, target)):
            reason = '店铺身份或变体成员已变化，请核对绑定'
            current = self._bindings()
        elif current and current.garment_id.upload_case_id.collection_archived:
            reason = '已绑定的公司图库记录已归档，请核对绑定'
            current = self._bindings()
        closed = history.filtered(lambda r: r.state != 'active' and r._same_shop(shop))
        excluded = set(closed.garment_id.ids) - set(current.garment_id.ids)
        return dict(binding=current, excluded_garment_ids=sorted(excluded), reason=reason)

    @api.model
    def workbench_garment_binding_list(self, garment_id, page=0):
        self._garment_access()
        garment = self._garment_for_edit(garment_id)
        if not _id(page, 0):
            raise ValidationError('页码无效')
        domain = self._visible_bindings() & fields.Domain('garment_id', '=', garment.id)
        model = self._bindings()
        total = model.search_count(domain)
        page = min(page, max(0, (total - 1) // _PAGE))
        rows = [dict(id=b.id, rev=b.revision, garment_id=b.garment_id.id, shop_id=b.shop_id.id,
                     shop_name=b.shop_id.name, item_id=b.item_id, variant_key=b.variant_key, label=b.label,
                     actor=b.actor_id.name, bound_at=fields.Datetime.to_string(b.bound_at))
                for b in model.search(domain, limit=_PAGE, offset=page * _PAGE)]
        return dict(rows=rows, total=total, page=page, limit=_PAGE)

    @api.model
    def workbench_garment_binding_preview(self, garment_id, rows):
        self._garment_access(write=True)
        _checked_rows(rows)
        garment = self._garment_for_edit(garment_id)
        return self._binding_preview(garment, rows)[0]

    def _binding_preview(self, garment, rows):
        version = garment.current_version_id
        images = _company_images(garment, dict(version_id=version.id, line_ids=version.line_ids.ids))
        anchors = {image['line_id']: image['digest'] for image in images}
        manual = any(image['origin'] == 'upload' for image in images)
        shops = {s: self._binding_shop(s) for s in {row['shop_id'] for row in rows}}
        cache, seen, result, changes, evidence = {}, set(), [], [], []
        for row in rows:
            shop, item = shops[row['shop_id']], row['item_id']
            if (shop.id, item) not in cache:
                try:
                    groups = self._patrol_targets(shop.id, item)
                    cache[shop.id, item] = [_preview_target(g, shop, item) for g in groups]
                except (BffError, ValidationError):
                    cache[shop.id, item] = []
            groups = cache[shop.id, item]
            variants = [dict(variant_key=g['variant_key'], label=g['label'],
                             thumbnail=g['thumbnail'], sizes=g['sizes'], reason='')
                        if g else dict(variant_key='', label='无法核验', thumbnail='', sizes=[], reason='无法核验')
                        for g in groups]
            selected = row.get('variant_key') or (variants[0]['variant_key'] if len(variants) == 1 else '')
            verified = [g for g in groups if g]
            matches = [t for t in verified if t['variant_key'] == selected]
            info = dict(shop_id=shop.id, item_id=item, title=verified[0]['title'] if verified else '',
                        variant_key=selected, variants=variants, needs_anchor=False, conflict=None,
                        duplicate=False, reason='')
            result.append(info)
            if not selected or len(matches) != 1:
                info['reason'] = '请明确选择图片变体' if verified else '无法核验商品，请重新读取'
                continue
            target = matches[0]
            identity = (shop.id, item, selected)
            if identity in seen:
                info.update(duplicate=True, reason='目标重复')
                continue
            seen.add(identity)
            history = self._binding_history(target)
            old = history.filtered(lambda b: b.state == 'active')
            if old and not old._same_shop(shop):
                info['reason'] = '店铺身份已变化，请核对'
                continue
            anchor = anchors.get(row.get('anchor_line_id'))
            color = color_name(target['color'])
            info['needs_anchor'] = manual or not color or color_name(garment.color_name) != color
            if old:
                if old.garment_id.id == garment.id and _matches(old, target) and (old.anchor_digest or None) == anchor:
                    info.update(duplicate=True, reason='该目标已绑定当前图库')
                    continue
                info['conflict'] = dict(id=old.id, rev=old.revision, garment_id=old.garment_id.id)
                if (old.id, old.revision) != (row.get('replace_id'), row.get('replace_rev')):
                    info['reason'] = '已有绑定，请确认改绑'
            elif 'replace_id' in row:
                info['reason'] = '绑定已变化，请重新预览'
            if not anchors:
                info['reason'] = '公司图库没有可用图片'
            elif not anchor and (info['needs_anchor'] or 'anchor_line_id' in row):
                info['reason'] = '请选择当前版本内的同色服装图'
            changes.append((target, anchor, old))
            # Even an intervening bind followed by unbind invalidates old previews.
            latest = history[:1]
            evidence.append([dict(row, variant_key=selected), target, anchor, latest.id, latest.revision])
        digest = canonical_hash([self.env.uid, garment.id, version.id, evidence])
        return dict(rows=result, digest=digest, can_apply=all(not r['reason'] for r in result)), changes

    def _binding_guard_stores(self, shops):
        # Do not hold locks during marketplace reads. A concurrent reassignment
        # since our repeatable-read snapshot forces a transaction retry here.
        self.env.cr.execute("""SELECT id FROM meli_independent_store
                                WHERE id = ANY(%s) ORDER BY id FOR SHARE""", [sorted(shops)])

    @api.model
    def workbench_garment_binding_apply(self, garment_id, rows, digest, key):
        self._garment_access(write=True)
        _checked_rows(rows)
        garment = self._garment_for_edit(garment_id)
        if not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest) or any(
                not row.get('variant_key') for row in rows):
            raise ValidationError('请先预览选中的图片变体')
        key = _uuid(key)
        model = self._bindings()
        request = canonical_hash([self.env.uid, garment.id, rows, digest])
        prior = self._binding_replay('apply', key, request)
        if prior:
            for b in model.browse(prior['binding_ids']):
                if not b._same_shop(self._binding_shop(b.shop_id.id)):
                    raise AccessError('店铺身份已变化')
            return prior
        preview, changes = self._binding_preview(garment, rows)
        if not preview['can_apply'] or digest != preview['digest']:
            raise ValidationError('预览已失效或存在冲突，请重新核对')
        self._binding_guard_stores({row['shop_id'] for row in rows})
        garment._lock()
        try:
            with self.env.cr.savepoint():
                values = []
                for target, anchor, old in changes:
                    if old:
                        old._lock()
                        old._set(dict(state='replaced', revision=old.revision + 1, closed_by=self.env.uid,
                                      closed_at=fields.Datetime.now()))
                    values.append(dict({k: target[k] for k in _BIND_FIELDS}, garment_id=garment.id,
                                       actor_id=self.env.uid, anchor_digest=anchor or False))
                values[0].update(request_key=key, request_hash=request)
                # Flush the old state before PostgreSQL checks the partial unique index.
                model.flush_model(['state'])
                created = model._append(values)
                response = dict(binding_ids=created.ids)
                created[0]._set(dict(response=response))
                return response
        except UniqueViolation as exc:
            raise ConcurrencyError('绑定已被同时修改，请重新读取') from exc

    @api.model
    def workbench_garment_binding_unbind(self, binding_id, rev, key):
        self._garment_access(write=True)
        if not _id(binding_id) or not _id(rev):
            raise ValidationError('绑定编号或版本无效')
        key = _uuid(key)
        model = self._bindings()
        b = model.search([('company_id', '=', self.env.company.id), ('id', '=', binding_id),
                          ('operation', '=', 'apply')], limit=1)
        if not b or not b._same_shop(self._binding_shop(b.shop_id.id)):
            raise AccessError('无权操作该绑定')
        request = canonical_hash([self.env.uid, binding_id, rev])
        prior = self._binding_replay('unbind', key, request)
        if prior:
            return prior
        self._binding_guard_stores([b.shop_id.id])
        b._lock()
        if b.state != 'active' or b.revision != rev:
            raise ValidationError('绑定已变化，请刷新')
        response = dict(id=b.id, rev=rev + 1, state='unbound')
        try:
            with self.env.cr.savepoint():
                b._set(dict(state='unbound', revision=rev + 1, closed_by=self.env.uid,
                            closed_at=fields.Datetime.now()))
                # Preserve the original apply receipt, even for a one-row batch.
                # A competing request loses the insert and rolls back the closure.
                receipt = dict(operation='unbind', state='unbound', request_key=key,
                               request_hash=request, response=response)
                model._append(b.copy_data(receipt))
        except UniqueViolation as exc:
            raise ConcurrencyError('解绑重复提交，请重新读取') from exc
        return response
