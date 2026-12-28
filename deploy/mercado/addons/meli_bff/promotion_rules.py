"""Signed single-campaign previews and a durable pre-dispatch record."""
import hmac
import json
import time

from odoo import fields, models
from odoo.tools.misc import hmac as sign
from odoo.addons.meli_platform_adapter.errors import PlatformError
from odoo.addons.meli_platform_adapter.promotion_api import Campaigns

TTL = 300


class Enrollment(models.Model):
    _name = 'meli.bff.enrollment'
    _description = 'OpenClaw promotion enrollment audit'
    _rec_name = 'target'

    target = fields.Char(required=True)
    signature = fields.Char(required=True)
    shop_id = fields.Integer(required=True)
    proposal = fields.Json(required=True)
    state = fields.Selection([(s, s) for s in ('unverified', 'confirmed', 'rejected')], required=True)
    result = fields.Json()

    _ticket_once = models.Constraint('UNIQUE(signature)', 'Preview already submitted')
    _one_open = models.UniqueIndex("(target) WHERE state != 'rejected'")


def _signature(env, store, ticket, row, body):
    scope = [env.uid, store.company_id.id, store.id, store.marketplace_seller_id, ticket, row, body]
    return sign(env(su=True), 'meli_bff.promotion.v1', json.dumps(scope, sort_keys=True, allow_nan=False))


def _reserve(env, store, target, signature, proposal):
    # The request transaction may roll back or be replayed after a network call.
    # Commit only the dispatch reservation on a separate cursor before sending.
    with env.registry.cursor() as cr:
        cr.execute("""
            INSERT INTO meli_bff_enrollment
                (target, signature, shop_id, proposal, state, create_uid, write_uid, create_date, write_date)
            VALUES (%s, %s, %s, %s, 'unverified', %s, %s, NOW(), NOW())
            ON CONFLICT DO NOTHING RETURNING id
        """, (target, signature, store.id, json.dumps(proposal), env.uid, env.uid))
        record = cr.fetchone()
        cr.commit()
        return record and record[0]


def _preview(env, store, api, cap, inclusive):
    writable = env.user.has_group('meli_bff.group_writer')
    expires = int(time.time()) + TTL
    rows = []
    for event in api.rows:
        row, body = api.evaluate(event, cap, inclusive)
        rows.append(row)
        if not row['promotion_id']:
            continue
        target = '/'.join((api.seller, api.item_id, row['promotion_id']))
        prior = env['meli.bff.enrollment'].sudo().search([
            ('target', '=', target), ('state', '!=', 'rejected')], limit=1)
        if prior:
            row['previous_attempt'] = prior.state
            row['reason'] = 'already_submitted'
            if prior.state == 'unverified' and not (prior.result or {}).get('reason'):
                try:
                    verified = api.verify(prior.proposal['row'], (prior.result or {}).get('offer_id'))
                except PlatformError:
                    verified = False
                row['readback'] = 'confirmed' if verified else 'unverified'
            continue
        if body and writable:
            ticket = dict(item_id=api.item_id, promotion_id=row['promotion_id'], max_discount_pct=cap,
                          inclusive=inclusive, expires_at=expires)
            row['enrollment'] = dict(ticket, signature=_signature(env, store, ticket, row, body))
    return dict(shop_id=store.id, item_id=api.item_id, max_discount_pct=cap, inclusive=inclusive,
                scope='whole_listing', can_enroll=writable,
                matched=sum(r['reason'] == 'matched' for r in rows), promotions=rows)


def run(env, store, operation, args):
    if store.account_type != 'global' or store.site != 'MLM' or store.state != 'connected':
        raise PlatformError(403, 'Connected Global Selling MLM shop required')
    write = operation == 'promotions.enroll'
    if write and (args.get('confirm') is not True or not env.user.has_group('meli_bff.group_writer')):
        raise PlatformError(403, 'Confirmed enrollment requires write permission')
    cap = args.get('max_discount_pct')
    if cap is not None:
        cap = float(cap)
        if not 0 < cap < 100:
            raise PlatformError(400, 'Invalid discount percentage')
    inclusive = args.get('inclusive', True)
    api = Campaigns(store._token(), store.marketplace_seller_id, args['item_id']).load()
    if not write:
        return _preview(env, store, api, cap, inclusive)

    ticket = dict(item_id=api.item_id, promotion_id=args['promotion_id'], max_discount_pct=cap,
                  inclusive=inclusive, expires_at=int(args['expires_at']))
    target = '/'.join((api.seller, api.item_id, ticket['promotion_id']))
    events = [event for event in api.rows if event['id'] == ticket['promotion_id']]
    if len(events) != 1:
        raise PlatformError(409, 'Campaign no longer available')
    row, body = api.evaluate(events[0], cap, inclusive)
    if (not body or not 0 < ticket['expires_at'] - time.time() <= TTL
            or not hmac.compare_digest(args['signature'], _signature(env, store, ticket, row, body))):
        raise PlatformError(409, 'Promotion preview expired or changed')
    audit_id = _reserve(env, store, target, args['signature'], dict(ticket=ticket, row=row, body=body))
    if not audit_id:
        return dict(state='already_submitted', promotion_id=ticket['promotion_id'], retry=False)
    result = api.submit(row, body)
    with env.registry.cursor() as cr:
        cr.execute("""UPDATE meli_bff_enrollment SET result=%s, state=%s, write_date=NOW()
                      WHERE id=%s""", (json.dumps(result), result['state'], audit_id))
        cr.commit()
    return dict(result, shop_id=store.id, item_id=api.item_id, promotion_id=ticket['promotion_id'],
                price=row['price'], currency_id=row['currency_id'], audit_id=audit_id, retry=False)
