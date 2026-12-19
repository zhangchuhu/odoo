"""Receive one Codex-controlled viewport at a time under the existing lease."""
import hashlib
import io
import json
import re
import unicodedata
from datetime import datetime, timezone
from urllib.parse import quote, unquote, urlsplit

from PIL import Image

from . import card_sales_v3_checkpoints as cards
from .card_sales_v3_pipeline import freeze_queue, initialize_pipeline
from .domain import canonical_hash
from .home_collection_policy import end_reason, next_home_query, record_end_reason, shein_known_count
from .card_only import sales_parser
from .term_search import run_term

WHERE = ' WHERE request_id=? AND plan_digest=? AND lease_epoch=?'


def run_search(db, scope, initial, config, data, fence, store_photo, expand=lambda used: [], *, tiers=None):
    with db:
        db.execute('BEGIN IMMEDIATE')
        _initialize(db,scope,initial,tiers,fence,v5=config.get('search_term_version')==5)

        def next_step():
            known = shein_known_count(db, scope)
            target = config['sales_known_target']
            if tiers:
                from .tiered_search import next_stage
                stage = next_stage(db,scope,tiers,config,known,fence)
                if stage['stage'] != 'search':
                    return stage
                index = stage['query_index']
            else:
                reason = end_reason(db, scope)
                current = next_home_query(db, scope)
                if not current and not reason and known < target:
                    used = [row[0] for row in db.execute('SELECT query FROM card_v3_queries'+WHERE+' ORDER BY query_index',scope)]
                    for i, term in enumerate(expand(used)[:min(3, 9-len(used))] if len(used)<9 else [],len(used)):
                        cards.seal_query(db,scope,i,term,fence=fence)
                    current = next_home_query(db, scope)
                if not reason and (known >= target or current is None):
                    freeze_queue(db,scope,plan_exhausted=current is None,fence=fence,homepage_only=True,
                                 platform='shein-us',threshold=config['min_sold'],sales_known_target=target)
                    reason = 'sales_target_reached' if known >= target else 'terms_exhausted'
                    record_end_reason(db,scope,reason,fence=fence)
                if reason:
                    return dict(stage='detail',known_products=known,end_reason=reason)
                index = current[0]
            query, = db.execute('SELECT query FROM card_v3_queries'+WHERE+' AND query_index=?',(*scope,index)).fetchone()
            batch, = db.execute('SELECT count(*) FROM card_v3_batches'+WHERE+' AND query_index=?',(*scope,index)).fetchone()
            previous = db.execute('SELECT observed_url FROM shein_direct_search_reads_v1'+WHERE+
                                  ' AND query_index=? ORDER BY batch_index DESC LIMIT 1',(*scope,index)).fetchone()
            operation = canonical_hash([*scope,index,batch])
            return dict(stage='search',query=query,query_index=index,batch_index=batch,operation_id=operation,
                        resume_url=previous[0].split('#')[0] if previous else None,
                        fragment='#codex-search='+operation+'~'+quote(query,safe=''),known_products=known)

        step = next_step()
        if data:
            op, obs, raw = data
            sha = hashlib.sha256(raw).hexdigest()
            digest = canonical_hash([obs,sha])
            replay = db.execute('SELECT digest,query_index,batch_index FROM shein_direct_search_reads_v1'+WHERE+' AND operation_id=?',(*scope,op)).fetchone()
            if replay:
                if replay[0] != digest or op != canonical_hash([*scope,replay[1],replay[2]]):
                    raise ValueError('Search replay conflict')
            elif step.get('operation_id') == op:
                _save(db,scope,step,obs,raw,sha,fence,store_photo, tiered=bool(tiers))
                db.execute('INSERT INTO shein_direct_search_reads_v1 VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                           (*scope,op,digest,step['query_index'],step['batch_index'],obs['page_url'],
                            json.dumps(obs,ensure_ascii=False,sort_keys=True,allow_nan=False),sha,datetime.now(timezone.utc).isoformat()))
                step = next_step()
            else:
                raise ValueError('Search operation expired')
        if not fence(): raise ValueError('Search lease changed')
        return step


def clip_viewport_rounding(row, width, height):
    # Chrome rounds scaled origins and extents independently at fractional zoom.
    x, y, w, h = row['bbox']
    if (all(type(value) is int for value in (x,y,w,h)) and 0 <= x < width and 0 <= y < height
            and 0 < w <= width-x+1 and 0 < h <= height-y+1):
        return dict(row, bbox=[x,y,min(w,width-x),min(h,height-y)])
    return row


def search_page_matches(page_url, visible, query, platform):
    url = urlsplit(page_url)
    if not isinstance(visible,str):
        return False
    path = re.fullmatch(r'/pdsearch/([^/]+)/?',url.path,re.I)
    norm = lambda value: ' '.join(value.casefold().split())
    matches = url.netloc=='us.shein.com' and path and norm(unquote(path[1]))==norm(query)
    if platform=='mercado-libre-mx':
        slug = unquote(url.path.strip('/')).split('_')[0].replace('-', ' ')
        def slug_key(text):
            return ''.join(ch for ch in unicodedata.normalize('NFD',norm(text)) if not unicodedata.combining(ch))
        later_page=re.search(r'_Desde_(\d+)',url.path,re.I)
        matches = (url.netloc=='listado.mercadolibre.com.mx' and slug_key(slug)==slug_key(query.replace('-', ' '))
                   and not (later_page and int(later_page[1])>1))
    return url.scheme=='https' and matches and norm(visible)==norm(query)


def _save(db,scope,step,obs,raw,sha,fence,store_photo, *, tiered=False, platform='shein-us'):
    if (not search_page_matches(obs['page_url'],obs['search_query'],step['query'],platform)
            or obs.get('operation_id')!=step['operation_id']):
        raise ValueError('Search page does not match requested observation')
    rows = obs['observations']
    if not isinstance(rows,list) or len(rows)>100: raise ValueError('Invalid viewport')
    rows = [dict(row) for row in rows]
    with Image.open(io.BytesIO(raw)) as img:
        w,h = img.size
        if img.format!='JPEG' or min(w,h)<100 or w*h>30000000: raise ValueError('Invalid viewport image')
        img.verify()
    index,batch = step['query_index'],step['batch_index']
    rows = [clip_viewport_rounding(row,w,h) for row in rows]
    for row in rows:
        x,y,bw,bh = row['bbox']
        if (any(type(v) is not int for v in (x,y,bw,bh)) or min(x,y)<0 or min(bw,bh)<1
                or x+bw>w or y+bh>h or type(row.get('is_ad')) is not bool or not row.get('title')):
            raise ValueError('Invalid viewport card')
        row['sales_status'] = 'known' if sales_parser(platform)(row.get('sales_text')) is not None else 'missing'
    if not rows and (obs.get('end') is True or obs.get('no_results') is True):
        store_photo(raw)
    if rows:
        cards.append_page_batch(db,scope,index,1,batch,rows,fence=fence,platform=platform,append_round=tiered)
        db.execute('INSERT INTO card_v3_batch_evidence VALUES (?,?,?,?,?,?,?,?,?,?)',
                   (*scope,index,1,batch,sha,store_photo(raw),w,h))
    if obs.get('end') is True or obs.get('no_results') is True:
        if not (batch or rows or obs.get('no_results') is True): raise ValueError('Unreadable search results')
        if obs.get('no_results') and (rows or batch): raise ValueError('Conflicting empty page')
        db.execute('INSERT INTO card_v3_pages VALUES (?,?,?,?,?,?)',(*scope,index,1,'home_complete'))
        db.execute('INSERT INTO card_v3_page_evidence VALUES (?,?,?,?,?,?,?,?,?)',
                   (*scope,index,1,obs['page_url'],step['operation_id'][:32],'{"source":"direct_search"}',1))
    elif not rows:
        raise ValueError('No readable cards')


def _initialize(db,scope,initial,tiers,fence,*,v5=False):
    cards.initialize(db)
    initialize_pipeline(db)
    db.execute('''CREATE TABLE IF NOT EXISTS shein_direct_search_reads_v1
        (request_id TEXT, plan_digest TEXT, lease_epoch INTEGER, operation_id TEXT,
         digest TEXT NOT NULL, query_index INTEGER NOT NULL, batch_index INTEGER NOT NULL,
         observed_url TEXT NOT NULL, obs_json TEXT NOT NULL, screenshot_sha TEXT NOT NULL, observed_at TEXT NOT NULL, PRIMARY KEY(request_id,plan_digest,lease_epoch,operation_id))''')
    if tiers:
        from .tiered_search import initialize
        if v5:
            if not 1 <= len(tiers) <= 4 or initial != tiers or len(set(tiers)) != len(tiers):
                raise ValueError('Invalid V5 search plan')
            stored = db.execute('SELECT query_index,query FROM card_v3_queries'+WHERE+' ORDER BY query_index',scope).fetchall()
            if stored and stored != list(enumerate(tiers)):
                raise ValueError('V5 ledger differs from sealed terms')
        elif not 3 <= len(tiers) <= 9 or tiers[:3] != initial:
            raise ValueError('Invalid tiered search plan')
        initialize(db,scope)
    for index, query in enumerate(tiers or initial):
        cards.seal_query(db, scope, index, query, fence=fence)
