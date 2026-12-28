"""Translate the operator's boundaries once, at preview time."""
from datetime import timedelta
from zoneinfo import ZoneInfo

from .screening import parse_criteria


def freeze(filters, now):
    required = {'stock_op', 'stock_value', 'sales_op', 'require_all_skus_in_stock'}
    if not isinstance(filters, dict) or not required <= filters.keys() or filters.keys() - required - {'sales_value', 'window'}:
        raise ValueError('请完整填写筛选条件')
    stock, sales = filters['stock_value'], filters.get('sales_value')
    if type(stock) is not int or stock < 0 or filters['stock_op'] not in ('gt', 'gte'):
        raise ValueError('库存必须是非负整数')
    zone = ZoneInfo('America/Mexico_City')
    data = dict(site_id='MLM', timezone=zone.key, stock_min=stock + int(filters['stock_op'] == 'gt'),
                require_all_skus_in_stock=filters['require_all_skus_in_stock'])
    op = filters['sales_op']
    if op != 'off':
        if op not in ('lt', 'lte') or type(sales) is not int or sales < int(op == 'lt'):
            raise ValueError('请输入非负整数，销量小于时阈值至少为 1')
        end = now.astimezone(zone).replace(microsecond=0)
        if filters.get('window') == 'previous_7_days':
            end = end.replace(hour=0, minute=0, second=0)
        elif filters.get('window') != 'rolling_168h':
            raise ValueError('请选择销售时间段')
        data.update(sales_policy='paid_gross_units', sales_max=sales - int(op == 'lt'),
                    start=(end - timedelta(days=7)).isoformat(), end=end.isoformat())
    return parse_criteria(data)


def summary(states, cancelling):
    if all(s == 'succeeded' for s in states):
        return 'succeeded'
    if any(s in ('running', 'queued', 'retry') for s in states):
        if cancelling:
            return 'cancelling'
        return 'queued' if set(states) == {'queued'} else 'running'
    if 'cancelled' in states:
        return 'cancelled'
    return 'partial' if 'succeeded' in states else 'failed'


def freeze_mx(filters, now):
    from .screening import mx_criteria
    keys = {'stock_op', 'stock_value', 'orders_op', 'orders_value', 'window'}
    if (not isinstance(filters, dict) or filters.keys() != keys or filters['window'] != 'rolling_168h'
            or filters['stock_op'] not in ('gt', 'gte') or filters['orders_op'] not in ('lt', 'lte')
            or any(type(filters[k]) is not int or filters[k] < 0 for k in ('stock_value', 'orders_value'))):
        raise ValueError('本土店需要可售库存、最近 168 小时已付款订单数')
    return mx_criteria(dict(site_id='MLM', stock_min=filters['stock_value'] + int(filters['stock_op'] == 'gt'),
                            orders_max=filters['orders_value'] - int(filters['orders_op'] == 'lt')), now)
