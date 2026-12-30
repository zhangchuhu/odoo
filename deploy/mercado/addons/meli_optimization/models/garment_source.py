"""Resolve source listings from completed gallery receipts, without changing platform state."""
import re
from uuid import uuid4

from odoo.exceptions import AccessError, ValidationError
from odoo.addons.meli_platform_adapter.transport import BffError

from ..domain import canonical_hash
from ..domain.garment_selection import color_name
from ..domain.patrol_target import verified_targets
from .garment_binding import _BIND_FIELDS, _STORE, _preview_target
from .garment_generation import _company_images
from .optimization import PREFIX
from .patrol_reference import _picture_ids, _trusted_rows


PLATFORM = 'mercado-libre-mx'


def _source_shop(ui, garment):
    # Legacy browser collections have no shop. A successful GET alone is not
    # proof of ownership. Require the site's seller, then full CBT preflight.
    metadata = garment.metadata
    if 'shop_id' in metadata:
        return ui._binding_shop(metadata['shop_id'])
    stores = ui.env['meli.independent.store'].search([
        ('company_id', '=', ui.env.company.id), ('site', '=', 'MLM'),
        ('state', '=', 'connected'), ('account_type', '=', 'global')])
    for store in stores:
        try:
            shop = ui._binding_shop(store.id)
            item = ui._image_publish_read(ui._screen_shop(shop.id), '/marketplace/items/' + garment.item_key)
        except (AccessError, ValidationError, BffError):
            continue
        if item.get('id') == garment.item_key and item.get('site_id') == 'MLM':
            owners = stores.filtered(lambda s: s.marketplace_seller_id == str(item.get('seller_id')))
            if len(owners) == 1:
                return ui._binding_shop(owners.id)
            break
    return None


def _matches_source(target, item, metadata, pictures, color):
    # Never guess a colour from the title or translate labels. The site
    # SKUs must own the same photographs as the verified parent group.
    if not color or not pictures or not set(pictures).issubset(target['picture_ids']):
        return False
    variant = metadata.get('review_variant') or {}
    for evidence in (metadata, variant):
        if 'variation_ids' in evidence:
            ids = evidence['variation_ids']
            if not isinstance(ids, list) or sorted(ids) != sorted(target['site_members']):
                return False
    if 'source_picture_ids' in metadata and metadata['source_picture_ids'] != target['picture_ids']:
        return False
    if 'picture_ids' in metadata and set(metadata['picture_ids']) != set(pictures):
        return False
    if color == color_name(target['color']):
        return True
    rows = [v for v in item['variations'] if str(v['id']) in target['site_members']]
    return bool(rows) and len(rows) == len(target['site_members']) and all(
        [color_name(a.get('value_name')) for a in v['attribute_combinations'] if a['id'] == 'COLOR'] == [color]
        for v in rows)


def bind_source(ui, garment_id, *, apply=False):
    """Process a single garment in the submitting editor's transaction."""
    if ui.env.su:
        raise AccessError('请使用采集人的权限核验来源')
    ui._garment_access(write=True)
    g = ui._garment_for_edit(garment_id)
    job = g.last_collect_id.sudo()
    version = g.current_version_id
    item_id = g.item_key
    meta = g.metadata or {}
    if (g.platform != PLATFORM or not re.fullmatch('MLM[0-9]{1,20}', item_id)
            or not job or job.company_id != ui.env.company or job.submitted_by.id != ui.env.uid
            or job.destination != 'garment' or job.state != 'done' or job.garment_id.id != g.id
            or job.target.get('platform') != PLATFORM or job.target.get('listing') not in ('', item_id)
            or job.observed_metadata != meta or (meta.get('review_variant') or {}).get('listing') != item_id):
        return 'invalid_source'
    bindings = ui._bindings()
    if bindings.search_count([('company_id', '=', g.company_id.id), ('garment_id', '=', g.id),
                              ('item_id', '=', item_id)], limit=1):
        return 'existing_or_unbound'
    if not version or not version.line_ids or any(line.origin != 'collect' for line in version.line_ids):
        return 'manual_images'
    images = _company_images(g, dict(version_id=version.id, line_ids=version.line_ids.ids))
    ids = _picture_ids(g)
    pictures = [ids.get(image['artifact_id']) for image in images]
    if not all(pictures) or len(pictures) != len(set(pictures)):
        return 'invalid_pictures'
    shop = _source_shop(ui, g)
    if not shop:
        return 'owner_unverified'
    item, parent, scope = ui._variant_preflight(ui._screen_shop(shop.id), item_id)
    info = dict(company_id=g.company_id.id, shop_id=shop.id, account_type=shop.account_type,
                **{key: shop[key] for key in _STORE})
    groups = verified_targets(info, item, parent, scope, for_source_binding=True)
    matches = [t for group in groups if (t := _preview_target(group, shop, item_id))
               and _matches_source(t, item, meta, pictures, color_name(g.color_name))]
    if len(matches) != 1:
        return 'variant_unverified'
    target, = matches
    if ui._binding_history(target):
        return 'binding_history'
    # Do not invalidate an in-flight generation or its approval evidence.
    if ui.env[PREFIX + 'patrol.line'].sudo().search_count([
            ('company_id', '=', g.company_id.id), ('shop_id', '=', shop.id),
            ('item_id', '=', item_id), ('variant_key', '=', target['variant_key']),
            ('state', 'in', ['ready', 'reserved', 'generating', 'review', 'approved', 'publishing'])], limit=1):
        return 'patrol_busy'
    peers = ui.env[PREFIX + 'garment'].search([
        ('company_id', '=', g.company_id.id), ('platform', '=', PLATFORM), ('item_key', '=', item_id),
        ('id', '!=', g.id), ('upload_case_id.collection_archived', '=', False)])
    for peer in peers:
        peer_ids = _picture_ids(peer)
        if not peer_ids or not set(peer_ids.values()).issubset(target['picture_ids']):
            continue
        # Only break a tie between byte-identical collections. Never replace
        # a chosen binding, even if an identical collection arrives later.
        lines = peer.current_version_id.line_ids
        if (peer.id > g.id or color_name(peer.color_name) != color_name(g.color_name)
                or [peer_ids.get(str(line.artifact_id.id)) for line in lines] != pictures
                or lines.mapped('digest') != version.line_ids.mapped('digest')):
            return 'duplicate_source'
    trusted, charts = _trusted_rows(ui.env, images, ids)
    anchor = next((r['digest'] for r in trusted if r['digest'] not in charts
                   and ids[r['artifact_id']] == target['picture_ids'][0]), None)
    localized = color_name(g.color_name) != color_name(target['color'])
    # Source ownership and photo eligibility are separate. If the entire
    # verified set is excluded, do not designate any image as colour evidence.
    # Patrol rechecks _trusted_rows and falls back to the listing snapshot.
    if not trusted and (not meta.get('variation_ids') or pictures != target['picture_ids']):
        return 'no_verified_cover'
    if trusted and localized and not anchor:
        return 'no_verified_cover'
    if not apply:
        return 'ready'
    ui._binding_guard_stores({shop.id})
    g._lock()
    g.upload_case_id._lock()
    if g.current_version_id != version or g.upload_case_id.collection_archived:
        return 'changed'
    # No implicit replacement. A concurrent manual binding wins via the
    # partial unique index; the caller rolls back and uses a fresh cursor.
    values = {key: target[key] for key in _BIND_FIELDS}
    receipt = dict(origin='source', job_id=job.id, version_id=version.id, trusted_count=len(trusted))
    row = bindings._append(dict(values, garment_id=g.id, actor_id=ui.env.uid,
        anchor_digest=(anchor or False) if localized else False,
        request_key=str(uuid4()), request_hash=canonical_hash([receipt, values, anchor])))
    row._set(dict(response=dict(receipt, binding_ids=row.ids)))
    return 'bound'
