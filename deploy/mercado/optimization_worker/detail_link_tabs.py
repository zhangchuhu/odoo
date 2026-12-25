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
        yield db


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
            if cmd and cmd['command'] == 'resume':
                cmd = dict(cmd, command='open', resume_verification=True)
            return {'ok':True,'command':dict(cmd) if cmd else None}
        result=message.get('result')
        if result not in ('created','reused','verification','closed','released','error','focused'):
            return {'ok':False}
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
