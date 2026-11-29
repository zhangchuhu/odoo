"""Bounded, idempotent verification attempts scoped to a task snapshot."""
import re


def initialize(db):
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


def reserve_attempt(db,task,challenge,action,*,fence):
    _check(task,challenge)
    if not isinstance(action,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',action):raise ValueError('Invalid action identity')
    if not callable(fence) or fence() is not True:raise ValueError('Active lease required')
    key=(*task,challenge,action)
    old=db.execute('SELECT attempt FROM captcha_attempt_reservations WHERE company_id=? AND task_id=? AND snapshot_id=? AND challenge_id=? AND action_id=?',key).fetchone()
    if old:return old[0]
    if fence() is not True:raise ValueError('Active lease required')
    db.execute('''INSERT OR IGNORE INTO captcha_attempt_reservations
        SELECT ?,?,?,?,?,count(*)+1 FROM captcha_attempt_reservations
        WHERE company_id=? AND task_id=? AND snapshot_id=? AND challenge_id=? HAVING count(*)<2''',(*key,*task,challenge))
    saved=db.execute('SELECT attempt FROM captcha_attempt_reservations WHERE company_id=? AND task_id=? AND snapshot_id=? AND challenge_id=? AND action_id=?',key).fetchone()
    if not saved:raise ValueError('Verification attempt limit reached')
    return saved[0]


def record_attempt_diagnostic(db,task,challenge,action,event,*,fence,request_id=None,lease_epoch=None):
    """Store only fixed host-reported states; no page, input or tool payload."""
    _check(task,challenge)
    allowed={'action_started','tool_succeeded','tool_failed','page_blocked','page_cleared',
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
    if event in ('tool_succeeded','tool_failed') and not db.execute("SELECT 1 FROM captcha_attempt_diagnostics WHERE company_id=? AND task_id=? AND snapshot_id=? AND challenge_id=? AND action_id=? AND event='action_started'",key).fetchone():
        raise ValueError('Action start required')
    if event in ('tool_succeeded','tool_failed') and db.execute("SELECT 1 FROM captcha_attempt_diagnostics WHERE company_id=? AND task_id=? AND snapshot_id=? AND challenge_id=? AND action_id=? AND event=?",(*key,'tool_failed' if event=='tool_succeeded' else 'tool_succeeded')).fetchone():
        raise ValueError('Conflicting tool outcome')
    if fence() is not True:raise ValueError('Active lease required')
    db.execute("INSERT OR IGNORE INTO captcha_attempt_diagnostics(company_id,task_id,snapshot_id,challenge_id,action_id,event,source,created_at,request_id,lease_epoch) VALUES (?,?,?,?,?,?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'),?,?)",(*key,event,'host_report',request_id,lease_epoch))
    return True
