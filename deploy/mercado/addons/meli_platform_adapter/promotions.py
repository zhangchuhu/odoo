"""Global Selling listing-price rules. Never use net proceeds as listing prices."""
from datetime import datetime, timezone
from decimal import Decimal
import re

COFUNDED = ('SMART', 'PRICE_MATCHING')
DETAIL_TYPES = (*COFUNDED, 'DEAL', 'LIGHTNING')


def number(value):
    if type(value) not in (int, float):
        return None
    amount = Decimal(str(value))
    return amount if amount.is_finite() and 0 <= amount <= 10**10 else None


def money(value):
    amount = number(value)
    if amount and amount == amount.quantize(Decimal('0.01')):
        return amount
    return None


def _expired(*sources):
    now = datetime.now(timezone.utc)
    for data in sources:
        for key in ('end_date', 'finish_date', 'deadline_date'):
            if data.get(key):
                try:
                    end = datetime.fromisoformat(data[key])
                except (TypeError, ValueError):
                    return True
                # A naive marketplace date cannot safely extend an enrollment window.
                if end.replace(tzinfo=end.tzinfo or timezone.utc) <= now:
                    return True
    return False


def quote(item, campaign, detail, cap, inclusive):
    """Return public facts and, only for eligible candidates, a server-derived request."""
    kind = campaign.get('type')
    row = dict(promotion_id=campaign.get('id'), promotion_type=kind, name=campaign.get('name'),
               status=campaign.get('status'), item_status=detail.get('status'),
               start_date=detail.get('start_date') or campaign.get('start_date'),
               finish_date=detail.get('finish_date') or detail.get('end_date') or campaign.get('finish_date'))

    def skip(reason):
        return dict(row, reason=reason), None

    if kind not in DETAIL_TYPES:
        return skip('unsupported_type')
    if item.get('id') != detail.get('id') or item.get('status') != 'active':
        return skip('invalid_item')
    if item.get('currency_id') != 'USD' or detail.get('currency_id') != 'USD':
        return skip('currency_mismatch')
    original = money(detail.get('original_price'))
    if not original or original != money(item.get('original_price') or item.get('price')):
        return skip('original_price_mismatch')
    row.update(original_price=float(original), currency_id='USD')
    if campaign.get('status') != 'candidate' or detail.get('status') != 'candidate':
        return skip('not_candidate')
    if campaign.get('allow_combination') is not False or detail.get('allow_combination'):
        return skip('combination_unknown_or_allowed')
    if _expired(campaign, detail):
        return skip('expired_or_invalid_date')

    body = dict(promotion_id=campaign['id'], promotion_type=kind)
    if kind == 'DEAL':
        # Candidate price is often zero. Use the least discount within the allowed band.
        low = money(detail.get('min_discounted_price'))
        price = money(detail.get('max_discounted_price'))
        if not low or not price or not low <= price < original:
            return skip('invalid_price_range')
        row.update(price_source='max_discounted_price', min_discounted_price=float(low),
                   max_discounted_price=float(price), suggested_discounted_price=detail.get('suggested_discounted_price'))
        body['deal_price'] = float(price)
    else:
        price = money(detail.get('price'))
        if not price or price >= original:
            return skip('invalid_offer_price')
        row['price_source'] = 'candidate_offer' if kind in COFUNDED else 'suggested_price'

    amount = original - price
    row.update(price=float(price), discount_amount=float(amount),
               listing_discount_pct=float(round(amount * 100 / original, 6)))
    if kind in COFUNDED:
        offer = detail.get('offer_id')
        if not isinstance(offer, str) or not re.fullmatch('CANDIDATE-' + re.escape(item['id']) + '-[0-9]+', offer):
            return skip('invalid_offer')
        seller, platform = (number(detail.get(k)) for k in ('seller_percentage', 'meli_percentage'))
        if seller is None or platform is None or not 0 < seller + platform < 100:
            return skip('missing_contributions')
        row.update(seller_pct=float(seller), platform_pct=float(platform))
        # Allow half-cent monetary rounding, but enforce the cap against BOTH sources.
        if abs((seller + platform) * original - amount * 100) > Decimal('0.5'):
            return skip('inconsistent_discount')
        body['offer_id'] = offer
    if cap is None:
        return skip('preview_only')
    limit = number(cap)
    if limit is None or not 0 < limit < 100 or type(inclusive) is not bool:
        return skip('invalid_limit')
    ceiling = limit * original
    actual = amount * 100
    if kind in COFUNDED:
        actual = max(actual, (seller + platform) * original)
    if actual > ceiling or (not inclusive and actual == ceiling):
        return skip('over_limit')
    if kind == 'LIGHTNING':
        return skip('stock_required')
    return dict(row, reason='matched'), body
