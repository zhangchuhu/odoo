"""Pure presentation calculations for listing-scoped platform observations."""
from datetime import date, timedelta
from math import isfinite
import re
from zoneinfo import ZoneInfo


def seven_day_range(now, site_zone):
    if now.utcoffset() is None:
        raise ValueError('timezone-aware observation required')
    today = now.astimezone(ZoneInfo(site_zone)).date()
    return [(today - timedelta(days=n)).isoformat() for n in range(7, 0, -1)]


def summarize_ads(days):
    dates = sorted(date.fromisoformat(day['date']) for day in days)
    full = len(set(dates)) == len(days) == 7 and dates[-1] - dates[0] == timedelta(days=6)
    currencies = {day.get('currency') for day in days}
    currency = next(iter(currencies)) if len(currencies) == 1 else None
    currency = currency if isinstance(currency, str) and re.fullmatch('[A-Z]{3}', currency) else None
    result = {'currency': currency, 'complete': full}
    for key in ('impressions', 'clicks', 'cost', 'ad_sales', 'direct_units', 'direct_sales'):
        values = [day.get(key) for day in days]
        valid = full and all(type(v) in (int, float) and isfinite(v) and v >= 0 for v in values)
        if key in ('cost', 'ad_sales', 'direct_sales'):
            valid = valid and currency
        result[key] = sum(values) if valid else None
        if not valid:
            result['complete'] = False
    for name, numerator, denominator in [('ctr','clicks','impressions'), ('acos','cost','ad_sales'),
                                         ('roas','ad_sales','cost')]:
        a, b = result[numerator], result[denominator]
        result[name] = a / b if a is not None and b else None
    known = {code for code in currencies if isinstance(code, str) and re.fullmatch('[A-Z]{3}', code)}
    result['reason'] = False
    if not result['complete']:
        if len(known) > 1:
            result['reason'] = 'mixed_currency'
        elif not currency:
            result['reason'] = 'missing_currency'
        else:
            result['reason'] = 'incomplete_metrics'
    return result


def promotion_page(payload, *, item_v2=False):
    if isinstance(payload, list):
        if not item_v2:
            return payload, False
        rows = []
        for row in payload:
            if (not isinstance(row, dict)
                    or not all(isinstance(row.get(key), str) and row[key].strip()
                               for key in ('type', 'status'))
                    or any(not isinstance(row[key], str) or row[key] != row[key].strip()
                           for key in ('id', 'promotion_id') if key in row)):
                raise ValueError('invalid v2 item promotion')
            clean = dict(row)
            if 'id' in row and 'promotion_id' in row and row['promotion_id'] != row['id']:
                raise ValueError('conflicting promotion identifiers')
            if row.get('id'):
                clean['promotion_id'] = row['id']
            rows.append(clean)
        return rows, True
    if not isinstance(payload, dict) or not isinstance(payload.get('results'), list):
        raise ValueError('invalid promotion response')
    rows = payload['results']
    if item_v2:
        return [], False
    paging = payload.get('paging') or {}
    complete = (isinstance(paging, dict) and type(paging.get('offset')) is int and paging['offset'] == 0
                and type(paging.get('total')) is int and paging['total'] == len(rows))
    return rows, complete


def candidate_without_offer(row):
    """An item-list candidate with an offer still needs its eligibility verified."""
    status = row.get('status')
    if isinstance(status, dict):
        status = status.get('id')
    return status == 'candidate' and not row.get('offer_id')


def classify_promotions(rows):
    groups = {'enrolled': [], 'eligible': [], 'unknown': []}
    for row in rows:
        status = row.get('status')
        if isinstance(status, dict):
            status = status.get('id')
        group = 'unknown'
        if row.get('source') == 'item' and (row.get('promotion_id') or row.get('action_target')):
            if candidate_without_offer(row) and row.get('scope') == 'item':
                group = 'eligible'
            elif status in ('started', 'pending', 'programmed') and (row.get('offer_id') or row.get('scope') == 'item'):
                group = 'enrolled'
        groups[group].append(dict(row, actionable=bool(group == 'eligible' and row.get('action_target'))))
    return groups
