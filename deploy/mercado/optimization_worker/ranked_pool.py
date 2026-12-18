"""Private ranked ledger. Mutations share the caller's IMMEDIATE transaction."""
import json
import re
from .domain import canonical_hash, visual_ranking as vr


def freeze_policy(record, claim, settings):
    gate = settings.get('SHEIN_RANKED_SNAPSHOTS','off')
    batch = settings.get('SHEIN_RANKED_BATCH','1')
    sorts = settings.get('SHEIN_RANKED_SORTS','single')
    if (batch not in ('1','5') or sorts not in ('single','triple') or
            gate!='all' and (not re.fullmatch(r'[1-9]\d*(,[1-9]\d*)*',gate)
                             or str(claim['snapshot_id']) not in gate.split(','))):
        return
    payload = record['context']['snapshot']['payload']
    cfg = payload.get('collection_config',{})
    selection = record.get('suggestion_selection') or {}
    plan = record['collector_plan']['plan']
    source = record.get('ranked_source') or {}
    if (payload.get('collection_mode')!='card-only-v1' or not cfg.get('full_homepage')
            or not cfg.get('homepage_rounds') or plan.get('category')!='dress'
            or plan.get('strategy')!='shein-home-v1' or plan.get('platform')!='shein-us'
            or selection.get('search_term_version')!=4 or source.get('garment_kind')!='single_dress'
            or source.get('category')!='dress'):
        return
    normalized = vr.normalize_features(source,role='source')
    primary = plan['design_profile']['primary']
    if primary.get('components') not in (None,'one_piece','single_dress',['dress']):
        return
    for key in ('category','length','sleeve_length'):
        prior = vr.normalize_features({key:primary[key]},role='source')[key]['value']
        if prior and normalized[key]['value']!=prior:
            raise ValueError('Ranked source contradicts sealed design')
    return dict(version=vr.VERSION,company=claim['company_id'],snapshot=claim['snapshot_id'],task=claim['id'],
                k=cfg['result_limit'],source=normalized,sha=plan['viewed_source_sha256'],limit=100,
                soft=1500,budget=1800,terms=canonical_hash(selection['search_tiers']),batch=int(batch),
                sorts=['popular','rated','recommend'] if sorts=='triple' else ['default'])


def guard(fence):
    if not fence():
        raise ValueError('Current ranked lease required')


def checked(row):
    if not row or canonical_hash(json.loads(row[0]))!=row[1]:
        raise ValueError('Missing or changed ranked evidence')
    return json.loads(row[0])


def state(db,scope):
    return checked(db.execute('SELECT body,digest FROM ranked_state WHERE request=? AND plan=? AND epoch=?',scope).fetchone())


def put(db,scope,data):
    if db.execute('UPDATE ranked_state SET body=?,digest=? WHERE request=? AND plan=? AND epoch=?',
                  (json.dumps(data),canonical_hash(data),*scope)).rowcount!=1:
        raise ValueError('Retired ranked lease')


def initialize(db,scope,policy,*,fence):
    guard(fence)
    db.execute('''CREATE TABLE IF NOT EXISTS ranked_state (
        pool TEXT PRIMARY KEY, request TEXT, plan TEXT, epoch INTEGER, body TEXT,digest TEXT, UNIQUE(request,plan,epoch))''')
    db.execute('''CREATE TABLE IF NOT EXISTS ranked_exposures (
        pool TEXT,term INTEGER,sort TEXT,batch INTEGER,pos INTEGER,body TEXT,digest TEXT,
        PRIMARY KEY(pool,term,sort,batch,pos))''')
    db.execute('''CREATE TABLE IF NOT EXISTS ranked_items (
        pool TEXT,pid TEXT,body TEXT,digest TEXT,PRIMARY KEY(pool,pid))''')
    key=canonical_hash(policy)
    data=dict(pool=key,policy=policy,elapsed=0,phase='search',term=0,stale=0)
    db.execute('INSERT OR IGNORE INTO ranked_state VALUES (?,?,?,?,?,?)',
               (key,*scope,json.dumps(data),canonical_hash(data)))
    if state(db,scope)['policy']!=policy:
        raise ValueError('Ranked plan mismatch')
    guard(fence)


def items(db,scope):
    key=state(db,scope)['pool']
    return [checked(row) for row in db.execute('SELECT body,digest FROM ranked_items WHERE pool=? ORDER BY rowid',(key,))]


def update_item(db,scope,row):
    db.execute('INSERT OR REPLACE INTO ranked_items VALUES (?,?,?,?)',
               (state(db,scope)['pool'],row['identity'],json.dumps(row),canonical_hash(row)))


def recover(db,old,new,policy,*,fence):
    guard(fence)
    data=state(db,old)
    if new[2]<=old[2] or data['policy']!=policy:
        raise ValueError('Invalid ranked recovery')
    items(db,old)
    for row in db.execute('SELECT body,digest FROM ranked_exposures WHERE pool=?',(data['pool'],)):
        checked(row)
    data.pop('tick',None)
    data.pop('reservation',None)
    db.execute('UPDATE ranked_state SET request=?,plan=?,epoch=? WHERE pool=?',(*new,data['pool']))
    put(db,new,data)
    guard(fence)


def record_exposure(db,scope,exposure,*,fence):
    guard(fence)
    key=state(db,scope)['pool']
    coords=(key,*(exposure[k] for k in ('query_index','sort_code','batch_index','position')))
    digest=canonical_hash(exposure)
    db.execute('INSERT OR IGNORE INTO ranked_exposures VALUES (?,?,?,?,?,?,?)',(*coords,json.dumps(exposure),digest))
    ordinal,body,sha=db.execute('SELECT rowid,body,digest FROM ranked_exposures WHERE pool=? AND term=? AND sort=? AND batch=? AND pos=?',coords).fetchone()
    if sha!=digest or checked((body,sha))!=exposure:
        raise ValueError('Conflicting ranked card')
    pid=exposure['card']['product_id']
    if exposure['usable']:
        row=dict(identity=pid,first_seen=ordinal,exposure=exposure,metrics=vr.metric_bounds(exposure['card']))
        db.execute('INSERT OR IGNORE INTO ranked_items VALUES (?,?,?,?)',(key,pid,json.dumps(row),canonical_hash(row)))
    guard(fence)
    return pid


def save_decision(db,scope,decision,*,fence):
    guard(fence)
    data=state(db,scope)
    row=next((i for i in items(db,scope) if i['identity']==decision['identity']),None)
    if (not row or not row.get('photo_sha256') or row['photo_sha256']!=decision['photo_sha256']
            or row.get('decision',decision)!=decision or data.get('frozen')):
        raise ValueError('Invalid ranked decision')
    score=vr.score_dress(data['policy']['source'],decision['features'],row['metrics'],decision['level'])
    row.update(decision=decision,score=score)
    update_item(db,scope,row)
    guard(fence)
    return score
