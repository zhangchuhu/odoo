"""Merge verified product identities across claims of the same snapshot."""
from datetime import datetime, timezone
import re


ACTIONS = ('detail', 'visual', 'skipped', 'imported')
STAGES = ('search', 'detail', 'visual', 'finished', 'manifest', 'image',
          'reconcile_image', 'import', 'reconcile_import', 'finish')


def merge_progress(previous, report):
    if not isinstance(report, dict) or set(report) != {'current','stage','connection','retry','items'}:
        raise ValueError('无效的运营进度')
    if (report['stage'] not in STAGES or report['connection'] not in ('active','recovering','browser')
            or type(report['retry']) is not bool or not isinstance(report['current'], str)
            or (report['current'] and not re.fullmatch(r'shein-us:[0-9]{1,40}', report['current']))
            or not isinstance(report['items'], dict) or set(report['items']) not in (set(ACTIONS), set(ACTIONS) | {'search'})):
        raise ValueError('无效的采集阶段或商品身份')
    merged = {}
    latest = None
    for action in ('search', *ACTIONS):
        supplied = report['items'].get(action,{})
        if not isinstance(supplied, dict) or len(supplied) > 900:
            raise ValueError('无效的商品进度')
        rows = dict((previous.get('items') or {}).get(action) or {})
        for identity, timestamp in supplied.items():
            pattern = r'[1-9]' if action=='search' else r'shein-us:[0-9]{1,40}'
            if not isinstance(identity, str) or not re.fullmatch(pattern, identity):
                raise ValueError('无效的商品身份')
            if timestamp is not None:
                if not isinstance(timestamp, str) or len(timestamp)>48:
                    raise ValueError('无效的采集时间')
                dt = datetime.fromisoformat(timestamp.replace('Z','+00:00'))
                if dt.tzinfo is None:
                    raise ValueError('采集时间缺少时区')
                timestamp = dt.astimezone(timezone.utc).isoformat(timespec='microseconds')
            if identity not in rows or rows[identity] is None:
                rows[identity] = timestamp
        merged[action] = rows
        for identity, timestamp in rows.items():
            if timestamp and (not latest or latest['at'] <= timestamp):
                latest = dict(action=action,identity=identity,at=timestamp)
    return dict(report, items=merged, counts={k:len(v) for k,v in merged.items()}, latest=latest)


def public_progress(progress, import_receipts=None):
    visible = {key:value for key,value in (progress or {}).items() if key != 'items'}
    if not import_receipts:
        return visible
    imports = dict((progress or {}).get('items', {}).get('imported', {}))
    latest = visible.get('latest')
    for identity, timestamp in import_receipts.items():
        if not imports.get(identity):
            imports[identity] = timestamp
        if timestamp and (not latest or latest['at'] < timestamp):
            latest = dict(action='imported', identity=identity, at=timestamp)
    visible['latest'] = latest
    visible['counts'] = dict(visible.get('counts', {}), imported=len(imports))
    return visible
