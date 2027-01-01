"""Shared platform sales parsing and cross-sort conflict checks."""
import re
from decimal import Decimal, InvalidOperation

_LABEL = re.compile(r'\s*(\+)?\s*(\d{1,3}(?:,\d{3})+|\d+(?:\.\d{1,2})?)\s*(k)?\s*(\+)?\s+sold\s*', re.I)


def parse_shein(text):
    if not isinstance(text, str) or len(text) > 100:
        return None
    match = _LABEL.fullmatch(text)
    if not match or (match[1] and match[4]) or ('.' in match[2] and not match[3]):
        return None
    try:
        value = Decimal(match[2].replace(',', '')) * (1000 if match[3] else 1)
        return int(value) if value == value.to_integral_value() and value <= 1000000000 else None
    except (InvalidOperation, ValueError):
        return None


def parse_mx(text):
    """Return the provable integer lower bound of a product-sales label."""
    if not isinstance(text, str) or len(text)>100: return None
    match=re.fullmatch(r'\s*\+?\s*(\d{1,3}(?:\.\d{3})+|\d+(?:[.,]\d{1,2})?)(?:\s*(mil))?\s+vendidos?\s*',text,re.IGNORECASE)
    if not match:return None
    try:
        number=match.group(1)
        if re.fullmatch(r'\d{1,3}(?:\.\d{3})+',number):number=number.replace('.','')
        elif ',' in number or '.' in number:
            if not match.group(2):return None
            number=number.replace(',','.')
        value=Decimal(number)
        if match.group(2):value*=1000
        if value>1000000000:return None
        return int(value)
    except (InvalidOperation,ValueError):return None


def resolve_sales(labels, *, include_plus_hundred=False):
    if not isinstance(labels,list):raise ValueError('Sales observations required')
    intervals=[]
    for text in labels:
        value=parse_mx(text)
        if value is None:continue
        if include_plus_hundred and value==100 and is_plus_hundred(text):value=101
        lower_bound_only=text.lstrip().startswith('+') or bool(re.search(r'\bmil\b',text,re.IGNORECASE))
        intervals.append((value,None if lower_bound_only else value))
    if not intervals:return {'status':'missing','lower_bound':None}
    lower=max(item[0] for item in intervals)
    upper=min((item[1] for item in intervals if item[1] is not None),default=None)
    if upper is not None and lower>upper:return {'status':'conflict','lower_bound':None}
    return {'status':'known','lower_bound':intervals[-1][0]}


def is_plus_hundred(text):
    return isinstance(text,str) and bool(re.fullmatch(r'\s*\+\s*100\s+vendidos?\s*',text,re.IGNORECASE))


def mercado_sales_label(text):
    # Mexican listings use both comma and period thousands grouping.
    if isinstance(text,str):
        return re.sub(r'(?<=\d),(?=\d{3}(?:,|\s))','.',text)
    return text


def parse_shein_mx(text):
    if not isinstance(text, str) or len(text) > 100:
        return None
    if not re.search(r'\s+vendid[oa]s?\s*$', text, re.I):
        return parse_shein(text)
    # Keep the original badge for audit. Normalize only a complete sales label.
    label = re.sub(r'\s+vendid[oa]s?\s*$', ' sold', text, flags=re.I)
    label = re.sub(r'(?<=\d)\s*mil(?=\s|\+)', 'k', label, flags=re.I)
    label = re.sub(r'(?<=\d),(?=\d{1,2}\s*k)', '.', label, flags=re.I)
    label = re.sub(r'(?<=\d)\.(?=\d{3}(?:\.|\s|\+))', ',', label)
    return parse_shein(label)


def sales_parser(platform):
    if platform == 'shein-mx':
        return parse_shein_mx
    if platform == 'shein-us':
        return parse_shein
    return lambda text: parse_mx(mercado_sales_label(text))


def bounds_for(platform, entries):
    parse = sales_parser(platform)
    bounds = {}
    for exp in entries:
        card = exp['card']
        label = card.get('sales_text')
        sold = parse(label)
        if sold is not None:
            pid = card['product_id']
            lo, hi = bounds.get(pid, (0, float('inf')))
            if '+' not in label and 'k' not in label.lower():
                hi = min(hi, sold)
            bounds[pid] = max(lo, sold), hi
    if platform == 'mercado-libre-mx':
        labels = {}
        for exp in entries:
            card = exp['card']
            labels.setdefault(card['product_id'], []).append(mercado_sales_label(card.get('sales_text')))
        bounds = {pid:(1,0) if resolve_sales(values)['status'] == 'conflict' else (0,0)
                  for pid,values in labels.items()}
    return bounds
