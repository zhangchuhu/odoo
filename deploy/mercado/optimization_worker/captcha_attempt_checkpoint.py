"""Bounded, idempotent verification attempts scoped to a task snapshot."""
import re
import hashlib
import secrets
import time
import json


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS captcha_challenge_events (
        challenge_id TEXT PRIMARY KEY,company_id INTEGER NOT NULL,task_id INTEGER NOT NULL,
        snapshot_id INTEGER NOT NULL,progress TEXT NOT NULL,created REAL NOT NULL,
        verified_at REAL,closed_at REAL,legacy_unattributed INTEGER NOT NULL DEFAULT 0)''')
    db.execute('''CREATE UNIQUE INDEX IF NOT EXISTS captcha_one_open_event
        ON captcha_challenge_events(company_id,task_id,snapshot_id) WHERE closed_at IS NULL''')
    db.execute('''CREATE TABLE IF NOT EXISTS captcha_attempt_reservations (
        company_id INTEGER NOT NULL,task_id INTEGER NOT NULL,snapshot_id INTEGER NOT NULL,
        challenge_id TEXT NOT NULL,action_id TEXT NOT NULL,attempt INTEGER NOT NULL,
        PRIMARY KEY(company_id,task_id,snapshot_id,challenge_id,action_id),
        UNIQUE(company_id,task_id,snapshot_id,challenge_id,attempt))''')
    db.execute('''CREATE TABLE IF NOT EXISTS captcha_attempt_diagnostics (
        company_id INTEGER NOT NULL,task_id INTEGER NOT NULL,snapshot_id INTEGER NOT NULL,
        challenge_id TEXT NOT NULL,action_id TEXT NOT NULL,event TEXT NOT NULL,
        source TEXT NOT NULL,created_at TEXT NOT NULL,request_id TEXT,lease_epoch INTEGER,
        UNIQUE(company_id,task_id,snapshot_id,challenge_id,action_id,event))''')
    columns={row[1] for row in db.execute('PRAGMA table_info(captcha_attempt_diagnostics)')}
    if 'request_id' not in columns:db.execute('ALTER TABLE captcha_attempt_diagnostics ADD COLUMN request_id TEXT')
    if 'lease_epoch' not in columns:db.execute('ALTER TABLE captcha_attempt_diagnostics ADD COLUMN lease_epoch INTEGER')


def _check(task,challenge):
    if (not isinstance(task,tuple) or len(task)!=3 or any(type(x) is not int or x<1 for x in task)
            or not isinstance(challenge,str) or not re.fullmatch(r'[a-f0-9]{64}',challenge)):
        raise ValueError('Invalid verification scope')


def attempts(db,task,challenge):
    _check(task,challenge)
    return db.execute('SELECT count(*) FROM captcha_attempt_reservations WHERE company_id=? AND task_id=? AND snapshot_id=? AND challenge_id=?',(*task,challenge)).fetchone()[0]


def current_challenge(db,task,progress,*,fence):
    """Return the unresolved event; a verified clear alone cannot reset its budget.

    Caller holds an immediate transaction and supplies a host-derived durable progress
    fingerprint, never a browser- or model-supplied challenge identity.
    """
    _check(task,'0'*64)
    if not isinstance(progress,str) or not progress or not callable(fence) or fence() is not True:
        raise ValueError('Invalid verification progress')
    row=db.execute('SELECT challenge_id,progress,verified_at FROM captcha_challenge_events WHERE company_id=? AND task_id=? AND snapshot_id=? AND closed_at IS NULL',task).fetchone()
    if row and (row[2] is None or not _progress_advanced(row[1],progress)):return row[0]
    if row:
        db.execute('UPDATE captcha_challenge_events SET closed_at=? WHERE challenge_id=? AND closed_at IS NULL',(time.time(),row[0]))
    legacy=hashlib.sha256(('home-captcha:'+':'.join(map(str,task))).encode()).hexdigest()
    legacy_count=attempts(db,task,legacy) if not row else 0
    challenge=secrets.token_hex(32)
    db.execute('INSERT INTO captcha_challenge_events(challenge_id,company_id,task_id,snapshot_id,progress,created,legacy_unattributed) VALUES (?,?,?,?,?,?,?)',(challenge,*task,progress,time.time(),legacy_count))
    return challenge


def _progress_advanced(previous,current):
    try:
        before=json.loads(previous);after=json.loads(current)
        if not isinstance(before,dict) or not isinstance(after,dict):return False
        gallery=('manifests','confirmed_images','imports','skips')
        if any(type(after.get(k)) is int and after[k]>before.get(k,0) for k in gallery):return True
        return (before.get('plan')==after.get('plan') and before.get('plan') is not None and
                any(type(after.get(k)) is int and after[k]>before.get(k,0) for k in ('query_cards','collector_details')))
    except (ValueError,TypeError):return False


def mark_verified(db,task,*,fence,verified_at=None,challenge=None):
    _check(task,'0'*64)
    if not callable(fence) or fence() is not True:raise ValueError('Waiting task required')
    when=time.time() if verified_at is None else verified_at
    if challenge is not None:_check(task,challenge)
    db.execute('UPDATE captcha_challenge_events SET verified_at=? WHERE company_id=? AND task_id=? AND snapshot_id=? AND closed_at IS NULL AND created<=?' + (' AND challenge_id=?' if challenge else ''),(when,*task,when)+((challenge,) if challenge else ()))


def reserve_attempt(db,task,challenge,action,*,fence):
    _check(task,challenge)
    if not isinstance(action,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',action):raise ValueError('Invalid action identity')
    if not callable(fence) or fence() is not True:raise ValueError('Active lease required')
    key=(*task,challenge,action)
    prior=db.execute('SELECT challenge_id FROM captcha_attempt_reservations WHERE company_id=? AND task_id=? AND snapshot_id=? AND action_id=?',(*task,action)).fetchall()
    if any(row[0]!=challenge for row in prior):raise ValueError('Action identity already used by another verification')
    old=db.execute('SELECT attempt FROM captcha_attempt_reservations WHERE company_id=? AND task_id=? AND snapshot_id=? AND challenge_id=? AND action_id=?',key).fetchone()
    if old:return old[0]
    if fence() is not True:raise ValueError('Active lease required')
    db.execute('''INSERT OR IGNORE INTO captcha_attempt_reservations
        SELECT ?,?,?,?,?,count(*)+1 FROM captcha_attempt_reservations
        WHERE company_id=? AND task_id=? AND snapshot_id=? AND challenge_id=? HAVING count(*)<3''',(*key,*task,challenge))
    saved=db.execute('SELECT attempt FROM captcha_attempt_reservations WHERE company_id=? AND task_id=? AND snapshot_id=? AND challenge_id=? AND action_id=?',key).fetchone()
    if not saved:raise ValueError('Verification attempt limit reached')
    return saved[0]


def record_attempt_diagnostic(db,task,challenge,action,event,*,fence,request_id=None,lease_epoch=None):
    """Store only fixed host-reported states; no page, input or tool payload."""
    _check(task,challenge)
    allowed={'attempt_reserved','action_not_started_human_required','action_not_started_control_unavailable',
             'action_not_started_browser_unavailable','action_not_started_uncertain','action_not_started_unknown',
             'action_started','tool_succeeded','tool_failed','page_blocked','page_cleared',
             'page_changed','tab_closed','browser_unavailable','page_unknown'}
    if (not isinstance(action,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',action)
            or not isinstance(event,str) or event not in allowed or not callable(fence) or fence() is not True
            or ((request_id is None)!=(lease_epoch is None))
            or (request_id is not None and (not isinstance(request_id,str) or not re.fullmatch(r'[A-Za-z0-9-]{1,80}',request_id) or type(lease_epoch) is not int or lease_epoch<1))):
        raise ValueError('Invalid attempt diagnostic')
    key=(*task,challenge,action)
    if not db.execute('SELECT 1 FROM captcha_attempt_reservations WHERE company_id=? AND task_id=? AND snapshot_id=? AND challenge_id=? AND action_id=?',key).fetchone():
        raise ValueError('Reserved attempt required')
    prior=db.execute('SELECT request_id,lease_epoch FROM captcha_attempt_diagnostics WHERE company_id=? AND task_id=? AND snapshot_id=? AND challenge_id=? AND action_id=? ORDER BY rowid LIMIT 1',key).fetchone()
    if prior and prior!=(request_id,lease_epoch):raise ValueError('Attempt diagnostic scope changed')
    if event=='action_started' and db.execute("SELECT 1 FROM captcha_attempt_diagnostics WHERE company_id=? AND task_id=? AND snapshot_id=? AND challenge_id=? AND action_id=? AND event LIKE 'action_not_started_%'",key).fetchone():
        raise ValueError('Attempt was reported as not started')
    if event.startswith('action_not_started_') and db.execute("SELECT 1 FROM captcha_attempt_diagnostics WHERE company_id=? AND task_id=? AND snapshot_id=? AND challenge_id=? AND action_id=? AND (event='action_started' OR (event LIKE 'action_not_started_%' AND event!=?))",(*key,event)).fetchone():
        raise ValueError('Attempt already has a start or no-action reason')
    if event in ('tool_succeeded','tool_failed') and not db.execute("SELECT 1 FROM captcha_attempt_diagnostics WHERE company_id=? AND task_id=? AND snapshot_id=? AND challenge_id=? AND action_id=? AND event='action_started'",key).fetchone():
        raise ValueError('Action start required')
    if event in ('tool_succeeded','tool_failed') and db.execute("SELECT 1 FROM captcha_attempt_diagnostics WHERE company_id=? AND task_id=? AND snapshot_id=? AND challenge_id=? AND action_id=? AND event=?",(*key,'tool_failed' if event=='tool_succeeded' else 'tool_succeeded')).fetchone():
        raise ValueError('Conflicting tool outcome')
    if fence() is not True:raise ValueError('Active lease required')
    db.execute("INSERT OR IGNORE INTO captcha_attempt_diagnostics(company_id,task_id,snapshot_id,challenge_id,action_id,event,source,created_at,request_id,lease_epoch) VALUES (?,?,?,?,?,?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'),?,?)",(*key,event,'host_report',request_id,lease_epoch))
    return True


def finalize_unstarted_attempts(db,task,request_id,lease_epoch,*,fence):
    """Record missing start/reason reports on a wait; do not infer actual browser actions."""
    rows=db.execute('''SELECT challenge_id,action_id FROM captcha_attempt_diagnostics d
        WHERE company_id=? AND task_id=? AND snapshot_id=? AND request_id=? AND lease_epoch=?
          AND event='attempt_reserved' AND NOT EXISTS (
            SELECT 1 FROM captcha_attempt_diagnostics x WHERE x.company_id=d.company_id AND x.task_id=d.task_id
              AND x.snapshot_id=d.snapshot_id AND x.challenge_id=d.challenge_id AND x.action_id=d.action_id
              AND (x.event='action_started' OR x.event LIKE 'action_not_started_%'))''',(*task,request_id,lease_epoch)).fetchall()
    for challenge,action in rows:
        record_attempt_diagnostic(db,task,challenge,action,'action_not_started_unknown',fence=fence,request_id=request_id,lease_epoch=lease_epoch)
    return len(rows)


def request_attempt_counts(db, request_id, lease_epoch):
    """Count host-reported actions for this request without guessing missing outcomes."""
    rows = db.execute("""SELECT action_id, MAX(event='action_started'),
        MAX(event IN ('action_not_started_human_required','action_not_started_control_unavailable',
                      'action_not_started_browser_unavailable'))
        FROM captcha_attempt_diagnostics WHERE request_id=? AND lease_epoch=?
        GROUP BY challenge_id,action_id""", (request_id, lease_epoch)).fetchall()
    started = sum(row[1] for row in rows)
    unstarted = sum(row[2] for row in rows)
    return dict(reserved=len(rows), started=started, not_started=unstarted,
                unknown=len(rows)-started-unstarted)
