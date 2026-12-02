"""Dates and aggregation for one product's observation."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

DAY = timedelta(days=1)
WEEK = 7 * DAY
SCOPES = {
    'listing': {'orders': ('orders', 'units', 'conversion_orders'), 'visits': ('visits',)},
    'variant': {'orders': ('orders', 'units'), 'stock': ('stock', 'out_of_size')},
    'ads': {'ads': ('impressions', 'clicks', 'cost', 'direct_units', 'direct_sales', 'ad_sales')},
}
RATIOS = {'conversion': ('orders', 'visits'), 'ctr': ('clicks', 'impressions'),
          'cpc': ('cost', 'clicks'), 'units_per_click': ('direct_units', 'clicks'),
          'cost_per_unit': ('cost', 'direct_units'), 'acos': ('cost', 'ad_sales')}


def effect_windows(effective_on, as_of, baseline_start, end_on=None):
    def interval(start, end):
        return start.isoformat(), end.isoformat()

    result = {'recent': [interval(as_of - WEEK, as_of), interval(as_of - 2 * WEEK, as_of - WEEK)],
              'baseline': None, 'weeks': []}
    if not effective_on:
        return result
    if baseline_start:
        baseline_start = max(effective_on - 4 * WEEK, baseline_start)
        complete = (effective_on - baseline_start).days // 7
        if complete > 0:
            result['baseline'] = interval(effective_on - complete * WEEK, effective_on)
    end = min(as_of, end_on) if end_on else as_of
    start = effective_on + DAY
    while start < end:
        stop = min(start + WEEK, end)
        days = (stop - start).days
        result['weeks'].append({'range': interval(start, stop), 'days': days,
                                'ended': days < 7 and end == end_on})
        start += WEEK
    return result


def summarize_effect_window(daily, start, end, scope):
    first, stop = date.fromisoformat(start), date.fromisoformat(end)
    expected = {(first + i * DAY).isoformat() for i in range((stop - first).days)}
    metrics, statuses, samples, visit_ranges = {}, {}, {}, {}
    for source, keys in SCOPES[scope].items():
        by_day = {row['day']: row for row in daily if row['source'] == source and row['day'] in expected}
        good = {day: row for day, row in by_day.items() if row['state'] == 'ok'}
        statuses[source] = {'days': len(good), 'expected': len(expected)}
        for key in keys:
            values = [good[day]['values'].get(key) for day in sorted(good)]
            if key == 'stock':
                metrics[key] = values[-1] if values else None
                metrics['minimum_stock'] = min((v for v in values if v is not None), default=None)
                continue
            if not values or len(values) != len(expected) or any(v is None for v in values):
                metrics[key] = None
                continue
            if key in ('cost', 'direct_sales', 'ad_sales'):
                currencies = {row['values'].get('currency') for row in good.values()}
                metrics[key] = float(sum(Decimal(str(v)) for v in values)) if len(currencies) == 1 and None not in currencies else None
                if metrics[key] is not None:
                    samples['currency'] = next(iter(currencies))
            else:
                metrics[key] = sum(values)
        if source in ('visits', 'orders'):
            samples[source] = {row['values'].get('day_basis') for row in good.values()}
            keys = ('start', 'end') if source == 'visits' else ('visit_start', 'visit_end')
            visit_ranges[source] = {day: tuple(row['values'].get(key) for key in keys) for day, row in good.items()}
    compatible = (samples.get('visits') == samples.get('orders')
                  and len(samples.get('visits', ())) == 1 and None not in samples['visits'])
    for metric, (numerator, denominator) in RATIOS.items():
        if numerator in metrics and denominator in metrics:
            a, b = metrics[numerator], metrics[denominator]
            if metric == 'conversion' and not compatible:
                boundaries = visit_ranges.get('visits', {})
                a = (metrics.get('conversion_orders') if boundaries == visit_ranges.get('orders')
                     and len(boundaries) == len(expected) and all(all(pair) for pair in boundaries.values()) else None)
            metrics[metric] = a / b if a is not None and b else None
    return {'metrics': metrics, 'coverage': statuses, 'range': (start, end), 'currency': samples.get('currency')}


def paid_order_lines(orders, item_id):
    seen = set()
    for order in orders:
        oid = str(order['id'])
        if oid in seen:
            raise ValueError('duplicate_order')
        seen.add(oid)
        matching_lines = [line for line in order['order_items'] if line['item']['id'] == item_id]
        if not matching_lines:
            continue
        if order['status'] in ('cancelled', 'canceled', 'confirmed', 'payment_required', 'payment_in_process',
                               'partially_paid', 'pending', 'invalid', 'refunded'):
            continue
        if order['status'] != 'paid':
            raise ValueError('unknown_order_status')
        for line in matching_lines:
            item = line['item']
            quantity = line['quantity']
            if type(quantity) is not int or quantity <= 0:
                raise ValueError('unknown_order_quantity')
            yield oid, item.get('variation_id'), quantity


def aggregate_orders(orders, item_id, variant_ids, known_ids):
    total_orders = set()
    variant_orders = set()
    total_units = variant_units = 0
    ambiguous = False
    for oid, variation_id, quantity in paid_order_lines(orders, item_id):
        total_orders.add(oid)
        total_units += quantity
        member = str(variation_id)
        if member in variant_ids:
            variant_orders.add(oid)
            variant_units += quantity
        elif member not in known_ids:
            ambiguous = True
    return {'listing': ('ok', {'orders': len(total_orders), 'units': total_units}),
            'variant': ('partial' if ambiguous else 'ok', {'orders': len(variant_orders), 'units': variant_units})}


def exact_visit_total(rows, item_id, start):
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return None
    row = rows[0]
    if row.get('item_id') != item_id or row.get('date_from') != start or row.get('date_to') != start:
        return None
    value = row.get('total_visits')
    return value if type(value) is int and value >= 0 else None
