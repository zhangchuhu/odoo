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


def public_progress(progress, import_receipts=None, *, finished=False):
    visible = {key:value for key,value in (progress or {}).items() if key != 'items'}
    groups = visible.get('search_groups_v5')
    if groups:
        rows = []
        for row in groups['rows']:
            if row['status'] in ('active','completed'):
                count = sum(groups['owners'].get(pid)==row['query_index'] for pid in import_receipts or {})
                row = dict(row, imported=count, selected=count if finished else row['selected'])
            elif finished and row['status']=='not_run':
                row = dict(row, reason='early_stop')
            rows.append(row)
        visible['search_groups_v5'] = dict(version=5, digest=groups['digest'], rows=rows)
    if not import_receipts:
        return visible
    if finished and visible.get('current') in import_receipts:
        visible.update(stage='finish', current='', retry=False, connection='active')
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


def public_gallery_progress(gallery, library_ids, *, finished):
    """A late worker snapshot must not undo a committed candidate import."""
    if not gallery or not library_ids or not isinstance(gallery.get('items'), list):
        return gallery
    items = [
        dict(row, state='imported', library_id=library_ids[row['identity']], reason='')
        if row['identity'] in library_ids else row
        for row in gallery['items']
    ]
    view = dict(gallery, items=items,
                completed=sum(row['state'] == 'imported' for row in items),
                skipped=sum(row['state'] == 'skipped' for row in items))
    if view.get('current') in library_ids:
        view.update(current='', retry=0)
    if finished and view['completed'] + view['skipped'] == view['total']:
        view.update(current='', retry=0, stage='finish')
    return view


def validate_groups(data, terms, previous, *, platform='shein-us'):
    """Bind the public projection to the first report, including across leases."""
    if (not isinstance(data,dict) or set(data) != {'version','digest','rows','owners'}
            or data['version'] != 5 or not isinstance(data['digest'],str)
            or not re.fullmatch('[a-f0-9]{64}',data['digest'])
            or not isinstance(data['rows'],list) or len(data['rows']) != 4
            or not isinstance(data['owners'],dict) or len(data['owners']) > 900
            or not 1 <= len(terms) <= 4 or len({t['text'] for t in terms}) != len(terms)):
        return False
    if platform == 'mercado-libre-mx':
        phrase = r'[a-záéíóúüñ]+(?: [a-záéíóúüñ]+){0,7}'
        identity = r'mercado-libre-mx:MLM[0-9]{1,40}'
    elif platform == 'shein-us':
        phrase = r'[a-z]+(?: [a-z]+){0,7}'
        identity = r'shein-us:[0-9]{1,40}'
    else:
        return False
    fields = {'group','text','score','query_index','reason','status','new_items','passed','selected','imported','sorts'}
    i = 0
    for group, row in zip(('exact','similar','expand','fallback'),data['rows']):
        if not isinstance(row,dict) or set(row)!=fields or row['group']!=group:
            return False
        counts = [row[k] for k in ('new_items','passed','selected','sorts')]
        if row['imported'] is not None:
            return False
        if row['status'] in ('not_generated','not_run'):
            if any(n is not None for n in counts):
                return False
        elif (row['status'] not in ('active','completed') or row['reason'] is not None
                or any(type(n) is not int or n<0 for n in counts if n is not None)
                or row['sorts'] is None or row['sorts']>3 or row['new_items'] is None
                or row['selected'] is not None and (row['passed'] is None or row['selected']>row['passed'])):
            return False
        if row['status']=='not_generated':
            allowed = (('missing_core','insufficient_features','duplicate') if group in ('exact','similar')
                       else ('missing_audience','missing_style','duplicate') if group=='expand'
                       else ('missing_audience','duplicate'))
            if row['reason'] not in allowed or any(row[k] is not None for k in ('score','query_index','text')):
                return False
            continue
        if (type(row['query_index']) is not int or row['query_index'] != i or i>=len(terms)
                or terms[i]['text'] != row['text'] or not re.fullmatch(phrase,row['text'])
                or row['reason'] not in (None,'early_stop')
                or (terms[i]['source']=='category_anchor') != (group=='fallback')):
            return False
        if group in ('exact','similar'):
            if type(row['score']) not in (int,float) or not 0<=row['score']<=100:
                return False
        elif row['score'] is not None:
            return False
        i += 1
    if i!=len(terms) or any(not isinstance(pid,str) or not re.fullmatch(identity,pid)
                            or type(index) is not int or not 0<=index<i for pid,index in data['owners'].items()):
        return False
    if any(row['passed'] is not None and row['passed']!=list(data['owners'].values()).count(row['query_index'])
           for row in data['rows']):
        return False
    return not previous or (previous['digest']==data['digest'] and previous['terms']==terms
        and all(old[k]==new[k] for old,new in zip(previous['rows'],data['rows'])
                for k in ('group','text','query_index','score'))
        and previous['owners'].items() <= data['owners'].items())
