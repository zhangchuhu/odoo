"""Durable, per-job mailbox for the Chrome extension coordinating direct links."""
from contextlib import closing, contextmanager
import secrets
import sqlite3


@contextmanager
def database(private):
    with closing(sqlite3.connect(private/'detail-tabs.sqlite3', timeout=8)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS tabs (
          job INTEGER PRIMARY KEY, company INTEGER NOT NULL, owner TEXT UNIQUE NOT NULL,
          url TEXT NOT NULL, attempt TEXT, number INTEGER DEFAULT 0, command TEXT,
          ticket TEXT, result TEXT, session TEXT, win INTEGER, tab INTEGER, reason TEXT)""")
        db.execute("CREATE TABLE IF NOT EXISTS current_gallery_jobs (job INTEGER PRIMARY KEY)")
        db.execute("CREATE TABLE IF NOT EXISTS coordinator (singleton INTEGER PRIMARY KEY CHECK(singleton=1), profile TEXT NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS events (job INTEGER, number INTEGER, command TEXT,
                   result TEXT, win INTEGER, tab INTEGER, reason TEXT, observed_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
        db.execute("""CREATE TABLE IF NOT EXISTS keyword_slot (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), recipient INTEGER NOT NULL,
            previous INTEGER NOT NULL, ticket TEXT NOT NULL)""")
        yield db


def offer_keyword_tab(private, previous, recipient):
    # Only the single consumer offers a completed binding. Never make it a
    # close command while the next item is being prepared.
    with database(private) as db:
        db.execute("INSERT OR REPLACE INTO keyword_slot VALUES(1,?,?,?)",
                   (recipient.id, previous['job'], previous['ticket']))


def _previous(db, recipient):
    return db.execute("""SELECT old.job, old.owner, old.url, old.session, old.win, old.tab
        FROM keyword_slot slot JOIN tabs old ON old.job=slot.previous AND old.ticket=slot.ticket
        JOIN tabs new ON new.job=slot.recipient AND new.company=old.company
        WHERE new.job=? AND new.command IN ('open','resume') AND new.attempt IS NOT NULL
        AND old.command IS NULL AND old.attempt IS NULL AND old.result IN ('created','reused')""",
        (recipient,)).fetchone()


def request(private, job, command, attempt=None):
    with database(private) as db:
        db.execute("INSERT OR IGNORE INTO tabs(job,company,owner,url) VALUES (?,?,?,?)",
                   (job.id,job.company_id.id,secrets.token_hex(16),job.url))
        if getattr(job, 'destination', None) in ('bestseller', 'keyword_item'):
            db.execute("INSERT OR IGNORE INTO current_gallery_jobs VALUES (?)", (job.id,))
        db.execute("""UPDATE tabs SET command=?,ticket=?,result=NULL,attempt=?,
                   number=number+? WHERE job=? AND company=?""",
                   (command,secrets.token_hex(16),attempt,int(command in ('open', 'resume')),job.id,job.company_id.id))


def row(private, job):
    with database(private) as db:
        record = db.execute("SELECT * FROM tabs WHERE job=?", (job,)).fetchone()
        return dict(record) if record else {}


def tracked(private):
    with database(private) as db:
        return [r[0] for r in db.execute("SELECT job FROM tabs WHERE COALESCE(result,'') != 'finalized'")]


def exchange(private, message):
    with database(private) as db:
        profile = message.get('profile')
        if not isinstance(profile,str) or len(profile)!=32 or any(c not in '0123456789abcdef' for c in profile):
            return {'ok':False}
        db.execute("INSERT OR IGNORE INTO coordinator VALUES(1,?)",(profile,))
        if db.execute("SELECT profile FROM coordinator").fetchone()[0]!=profile:
            return {'ok':False}
        if message['operation']=='detail_tab_poll':
            cmd=db.execute("SELECT * FROM tabs WHERE command IS NOT NULL ORDER BY CASE command WHEN 'close' THEN 1 ELSE 0 END, COALESCE((SELECT MAX(rowid) FROM events WHERE events.job=tabs.job),0), job LIMIT 1").fetchone()
            if cmd and db.execute("SELECT 1 FROM current_gallery_jobs WHERE job=?", (cmd['job'],)).fetchone():
                cmd = dict(cmd, capture_mode='current_gallery')
                previous = _previous(db, cmd['job'])
                if previous:
                    cmd['previous'] = dict(previous)
            if cmd and cmd['command'] == 'resume':
                cmd = dict(cmd, command='open', resume_verification=True)
            return {'ok':True,'command':dict(cmd) if cmd else None}
        result=message.get('result')
        if result not in ('created','reused','verification','closed','released','error','focused'):
            return {'ok':False}
        current = db.execute("SELECT job FROM tabs WHERE ticket=? AND command IS NOT NULL",
                             (message.get('ticket'),)).fetchone()
        if not current:
            return {'ok':False}
        previous = _previous(db, current['job'])
        if previous and result == 'reused' and all(
                message.get(k) == previous[k] for k in ('session', 'win', 'tab')):
            # Commit both owners together. The old job must never enqueue a
            # delayed close against the new product, even after a restart.
            db.execute("""UPDATE tabs SET result='released', reason='任务页已复用',
                       session=NULL, win=NULL, tab=NULL WHERE job=?""", (previous['job'],))
        elif previous:
            # A different tab was selected (e.g. an existing verification
            # binding). Let normal ownership-checked cleanup retire the old one.
            db.execute("UPDATE tabs SET result='retired' WHERE job=?", (previous['job'],))
        db.execute("DELETE FROM keyword_slot WHERE recipient=?", (current['job'],))
        db.execute("""INSERT INTO events(job,number,command,result,win,tab,reason)
                   SELECT job,number,command,?,?,?,? FROM tabs WHERE ticket=? AND command IS NOT NULL""",
                   (result,message.get('win'),message.get('tab'),str(message.get('reason',''))[:160],message.get('ticket')))
        changed=db.execute("""UPDATE tabs SET command=NULL,result=?,session=?,win=?,tab=?,reason=?
              WHERE ticket=? AND command IS NOT NULL""",
              (result,message.get('session'),message.get('win'),message.get('tab'),
               str(message.get('reason',''))[:160],message.get('ticket'))).rowcount
        return {'ok':bool(changed)}


def active_grant(private, owner, tab, win):
    with database(private) as db:
        r=db.execute("""SELECT attempt FROM tabs WHERE owner=? AND tab=? AND win=?
                      AND result IN ('created','reused') AND attempt IS NOT NULL""",(owner,tab,win)).fetchone()
        return r[0] if r else None

def end_attempt(private, job, attempt):
    with database(private) as db:
        db.execute("""UPDATE tabs SET command=NULL,attempt=NULL
                   WHERE job=? AND attempt=?""", (job,attempt))
