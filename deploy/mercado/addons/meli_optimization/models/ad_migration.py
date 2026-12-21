"""Product Ads migration. The movable entity is an ITEM ad group, destination is a campaign."""
import json
import re

from odoo.addons.meli_bff import service
from odoo.addons.meli_platform_adapter import transport

from .effect_sources import SourceIssue, _response, _pages, _get


def number(value):
    if not re.fullmatch(r'[1-9][0-9]{0,19}', str(value)):
        raise SourceIssue('invalid_advertising_identity')
    return str(value)


class AdMigration:
    def group(self, shop, item):
        groups = _pages(lambda offset: _response(service.read_product_ads(shop.env, shop, {
            'item_id': item, 'offset': offset, 'limit': 50})))
        if len(groups) != 1:
            raise SourceIssue('shared_or_ambiguous_ads')
        group = groups[0]
        if group.get('ad_group_type') != 'ITEM' or group.get('ad_group_external_id') != item:
            raise SourceIssue('shared_or_ambiguous_ads')
        return dict(ad_group_id=number(group['id']), advertiser_id=number(group['advertiser_id']),
                    source_campaign_id=number(group['campaign_id']), ad_status=str(group.get('status')).lower())

    def options(self, shop, item):
        group = self.group(shop, item)
        path = f"/marketplace/advertising/{shop.site}/advertisers/{group['advertiser_id']}/product_ads/campaigns/search"
        rows = _pages(lambda offset: _get(shop, path, [('offset', str(offset)), ('limit', '50')], '2'))
        result = []
        seen = set()
        for row in rows:
            cid = number(row['id'])
            if number(row['advertiser_id']) != group['advertiser_id'] or cid in seen:
                raise SourceIssue('invalid_campaign_identity')
            seen.add(cid)
            status = str(row.get('status')).lower()
            current = cid == group['source_campaign_id']
            eligible = status == 'active' and group['ad_status'] in ('active', 'paused')
            result.append(dict(id=cid, name=row.get('name') or cid, scope='item',
                               seller_id=shop.marketplace_seller_id, site_id=shop.site, item_id=item,
                               status='joined' if current else ('eligible' if eligible else 'unavailable'),
                               campaign_status=status, revision=json.dumps([group, cid, status], sort_keys=True), **group))
        return result

    def submit(self, shop, item, target, operation_id, context):
        if self.group(shop, item) != context or context['ad_status'] not in ('active', 'paused'):
            return 'rejected', None
        path = f"/marketplace/advertising/{shop.site}/product_ads/ad_groups/{number(context['ad_group_id'])}"
        payload = {'campaign_id': int(number(target)), 'status': context['ad_status']}
        response = transport.send('PUT', path, token=shop._token(), body=json.dumps(payload).encode(),
                                  content_type='application/json', timeout=15)
        try:
            if response.status in (400, 401, 403, 404, 422):
                return 'rejected', None
            return ('accepted' if 200 <= response.status < 300 else 'unknown'), None
        finally:
            response.close()

    def readback(self, shop, item, target, operation_id, context):
        observed = self.group(shop, item)
        expected = dict(context, source_campaign_id=str(target))
        return 'confirmed' if observed == expected else 'unknown'
