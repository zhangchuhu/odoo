"""Task-scoped, non-secret evidence that a verification page became readable."""
import json
import re
import time

from .home_resume_policy import resume_page_matches


def initialize(db):
    columns={row[1] for row in db.execute('PRAGMA table_info(home_verification_watch)')}
    if columns and 'event_id' not in columns:
        if 'verified_at' not in columns:
            db.execute('ALTER TABLE home_verification_watch ADD COLUMN verified_at REAL')
        db.execute('ALTER TABLE home_verification_watch RENAME TO home_verification_watch_legacy')
    db.execute('''CREATE TABLE IF NOT EXISTS home_verification_watch (
        event_id INTEGER PRIMARY KEY AUTOINCREMENT,
        request_id TEXT NOT NULL,company_id INTEGER NOT NULL,task_id INTEGER NOT NULL,
        snapshot_id INTEGER NOT NULL,lease_epoch INTEGER NOT NULL,stage TEXT NOT NULL,
        expected TEXT NOT NULL,binding TEXT NOT NULL,created REAL NOT NULL,status TEXT NOT NULL,verified_at REAL)''')
    if columns and 'event_id' not in columns:
        db.execute('''INSERT INTO home_verification_watch
          (request_id,company_id,task_id,snapshot_id,lease_epoch,stage,expected,binding,created,status,verified_at)
          SELECT request_id,company_id,task_id,snapshot_id,lease_epoch,stage,expected,binding,created,status,verified_at
          FROM home_verification_watch_legacy''')
        db.execute('DROP TABLE home_verification_watch_legacy')
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS home_verification_active ON home_verification_watch(request_id,company_id,task_id,snapshot_id,lease_epoch) WHERE status IN ('armed','ready')")
    db.execute('''CREATE TABLE IF NOT EXISTS verification_watch_diagnostics (
        id INTEGER PRIMARY KEY AUTOINCREMENT,event_id INTEGER NOT NULL,code TEXT NOT NULL,created_at TEXT NOT NULL,source TEXT NOT NULL DEFAULT 'extension')''')
    if 'source' not in {row[1] for row in db.execute('PRAGMA table_info(verification_watch_diagnostics)')}:
        db.execute("ALTER TABLE verification_watch_diagnostics ADD COLUMN source TEXT NOT NULL DEFAULT 'extension'")


def _key(request,task):
    if (not isinstance(request,str) or not request or not isinstance(task,tuple) or len(task)!=4
            or any(type(x) is not int or x<1 for x in task)):raise ValueError('Invalid verification scope')
    return (request,*task)


def _binding(value):
    if (not isinstance(value,dict) or set(value)!={'tab_id','window_id','session_id'}
            or any(type(value[k]) is not int or value[k]<1 for k in ('tab_id','window_id'))
            or not isinstance(value['session_id'],str) or not re.fullmatch('[a-f0-9]{32}',value['session_id'])):
        raise ValueError('Invalid browser identity')
    return json.dumps(value,sort_keys=True,separators=(',',':'))


def arm(db,request,task,stage,expected,binding,*,fence,supersede=False):
    key=_key(request,task);ident=_binding(binding)
    if (not callable(fence) or fence() is not True or stage not in ('search','detail','gallery')
            or not isinstance(expected,dict) or set(expected) not in (({'query'},{'query','platform'}) if stage=='search' else
                ({'product_id'},{'product_id','platform'},{'product_id','platform','checkpoint'}))
            or ('checkpoint' in expected and (stage!='gallery' or expected.get('platform')!='shein-us'
                or not isinstance(expected['checkpoint'],str) or not re.fullmatch(r'[a-f0-9]{64}',expected['checkpoint'])))
            or ('platform' in expected and expected['platform'] not in ('shein-us','mercado-libre-mx'))
            or not isinstance(expected.get('query' if stage=='search' else 'product_id'),str) or not expected['query' if stage=='search' else 'product_id'].strip()):
        raise ValueError('Invalid verification watch')
    body=json.dumps(expected,sort_keys=True,separators=(',',':'))
    prior=db.execute("SELECT stage,expected,binding,status FROM home_verification_watch WHERE request_id=? AND company_id=? AND task_id=? AND snapshot_id=? AND lease_epoch=? AND status IN ('armed','ready')",key).fetchone()
    if prior:
        if prior[:3]==(stage,body,ident) and (prior[3]=='armed' or not supersede):return
        if not supersede or fence() is not True:raise ValueError('Verification watch changed')
        db.execute("UPDATE home_verification_watch SET status='superseded' WHERE request_id=? AND company_id=? AND task_id=? AND snapshot_id=? AND lease_epoch=? AND status IN ('armed','ready')",key)
    if fence() is not True:raise ValueError('Active lease required')
    db.execute('INSERT INTO home_verification_watch (request_id,company_id,task_id,snapshot_id,lease_epoch,stage,expected,binding,created,status) VALUES (?,?,?,?,?,?,?,?,?,?)',(*key,stage,body,ident,time.time(),'armed'))


def observe(db,request,task,binding,observed,*,authorize,event_id=None):
    key=_key(request,task);ident=_binding(binding)
    if not callable(authorize) or authorize() is not True:raise ValueError('Waiting task required')
    row=db.execute("SELECT stage,expected,binding,created,status,event_id FROM home_verification_watch WHERE request_id=? AND company_id=? AND task_id=? AND snapshot_id=? AND lease_epoch=? AND status IN ('armed','ready')",key).fetchone()
    if (not row or row[2]!=ident or row[4] not in ('armed','ready') or not 0<=time.time()-row[3]<86400
            or (event_id is not None and (type(event_id) is not int or event_id!=row[5]))
            or not resume_page_matches(row[0],json.loads(row[1]),observed)):
        raise ValueError('Verification page identity mismatch')
    if row[4]=='ready':return True
    if authorize() is not True:raise ValueError('Waiting task required')
    db.execute("UPDATE home_verification_watch SET status='ready',verified_at=? WHERE request_id=? AND company_id=? AND task_id=? AND snapshot_id=? AND lease_epoch=? AND status IN ('armed','ready')",(time.time(),*key))
    if row[0]=='gallery' and json.loads(row[1]).get('platform')=='shein-us':
        db.execute("""INSERT INTO verification_watch_diagnostics(event_id,code,created_at,source)
                      VALUES (?,'gallery_clearance_verified',strftime('%Y-%m-%dT%H:%M:%fZ','now'),'host')""",
                   (row[5],))
    return True


def ready(db,request,task):
    row=db.execute("SELECT stage,created,verified_at,event_id FROM home_verification_watch WHERE request_id=? AND company_id=? AND task_id=? AND snapshot_id=? AND lease_epoch=? AND status='ready'",_key(request,task)).fetchone()
    return {'stage':row[0], 'event_id':row[3]} if row and row[2] is not None and 0<=time.time()-row[1]<86400 and 0<=time.time()-row[2]<600 else None


def consume(db,request,task,*,event_id=None):
    key=_key(request,task)
    if event_id is not None and (type(event_id) is not int or event_id<1):raise ValueError('Invalid verification event')
    row=db.execute("SELECT verified_at FROM home_verification_watch WHERE request_id=? AND company_id=? AND task_id=? AND snapshot_id=? AND lease_epoch=? AND status='ready'" + (" AND event_id=?" if event_id is not None else ""),key+((event_id,) if event_id is not None else ())).fetchone()
    if row and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='captcha_challenge_events'").fetchone():
        from .captcha_attempt_checkpoint import mark_verified
        mark_verified(db,task[:3],fence=lambda:True,verified_at=row[0])
    db.execute("UPDATE home_verification_watch SET status='consumed' WHERE request_id=? AND company_id=? AND task_id=? AND snapshot_id=? AND lease_epoch=? AND status='ready'" + (" AND event_id=?" if event_id is not None else ""),key+((event_id,) if event_id is not None else ()))


def suppress_gallery_recovery(db,event_id):
    changed=db.execute("UPDATE home_verification_watch SET status='superseded' WHERE event_id=? AND status='ready'",
                       (event_id,))
    if changed.rowcount:
        db.execute("""INSERT INTO verification_watch_diagnostics(event_id,code,created_at,source)
                      VALUES (?,'gallery_resume_duplicate',strftime('%Y-%m-%dT%H:%M:%fZ','now'),'host')""",
                   (event_id,))


def armed_info(db,request,binding):
    ident=_binding(binding)
    rows=db.execute('''SELECT company_id,task_id,snapshot_id,lease_epoch,stage,expected,created,status,binding,event_id
        FROM home_verification_watch WHERE request_id=? AND status IN ('armed','ready')''',(request,)).fetchall()
    rows=[row for row in rows if row[8]==ident and 0<=time.time()-row[6]<86400]
    if len(rows)!=1:raise ValueError('Current verification watch required')
    row=rows[0]
    return {'task':tuple(row[:4]),'stage':row[4],'expected':json.loads(row[5]),'status':row[7],'event_id':row[9]}


def record_watch_diagnostic(db,request,task,binding,event_id,code,*,authorize):
    allowed={'watch_started','page_blocked','page_cleared','page_changed','page_unreadable','tab_closed',
             'tab_unavailable','receiver_unavailable','window_changed','observation_gap','watch_expired',
             'gallery_still_blocked','gallery_not_readable','gallery_checkpoint_missing'}
    if (type(event_id) is not int or event_id<1 or not isinstance(code,str) or code not in allowed
            or not callable(authorize) or authorize() is not True):raise ValueError('Invalid watch diagnostic')
    info=armed_info(db,request,binding)
    if info['task']!=task or info['event_id']!=event_id:raise ValueError('Watch identity changed')
    previous=db.execute("SELECT code FROM verification_watch_diagnostics WHERE event_id=? AND source='extension' ORDER BY id DESC LIMIT 1",(event_id,)).fetchone()
    if previous and previous[0]==code:return True
    count=db.execute('SELECT count(*) FROM verification_watch_diagnostics WHERE event_id=?',(event_id,)).fetchone()[0]
    if count>=200:raise ValueError('Watch diagnostic limit')
    if authorize() is not True:raise ValueError('Waiting task required')
    db.execute("INSERT INTO verification_watch_diagnostics(event_id,code,created_at,source) VALUES (?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'),'extension')",(event_id,code))
    return True
