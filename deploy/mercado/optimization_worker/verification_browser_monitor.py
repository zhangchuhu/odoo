"""Record browser process availability during a saved verification wait.

A running browser does not prove a specific tab is open. A failed probe is
unknown, not evidence of closure. Never store command output or page data.
"""
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path


def classify_browser_probe(output,returncode):
    if returncode==0 and output.strip()=='true':return 'browser_running'
    if returncode==0 and output.strip()=='false':return 'browser_not_running'
    return 'browser_probe_unavailable'


def probe_browser():
    if sys.platform!='darwin':return 'browser_probe_unavailable'
    try:
        result=subprocess.run(['/usr/bin/osascript','-l','JavaScript','-e','Application("Google Chrome").running()'],capture_output=True,text=True,timeout=2,check=False)
        return classify_browser_probe(result.stdout,result.returncode)
    except (OSError,subprocess.TimeoutExpired):return 'browser_probe_unavailable'


def observe_waiting_browsers(ledger,store,*,probe=probe_browser):
    if not Path(ledger).is_file():return 0
    with closing(sqlite3.connect(str(ledger),timeout=.5)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='home_verification_watch'").fetchone():return 0
        rows=db.execute("SELECT event_id,request_id FROM home_verification_watch WHERE status IN ('armed','ready') AND created>=?",(time.time()-86400,)).fetchall()
    waiting=[]
    for event_id,request in rows:
        try:record=store.inspect(request)
        except (ValueError,sqlite3.Error):continue
        if record.get('state')=='waiting' and record.get('reason')=='captcha_required':waiting.append((event_id,request))
    if not waiting:return 0
    state=probe()
    if state not in ('browser_running','browser_not_running','browser_probe_unavailable'):state='browser_probe_unavailable'
    count=0
    with closing(sqlite3.connect(str(ledger),timeout=.5)) as db,db:
        from .home_verification_watch import initialize
        db.execute('BEGIN IMMEDIATE');initialize(db)
        for event_id,request in waiting:
            active=db.execute("SELECT 1 FROM home_verification_watch WHERE event_id=? AND request_id=? AND status IN ('armed','ready')",(event_id,request)).fetchone()
            previous=db.execute("SELECT code FROM verification_watch_diagnostics WHERE event_id=? AND source='host_probe' ORDER BY id DESC LIMIT 1",(event_id,)).fetchone()
            if active and (not previous or previous[0]!=state):
                db.execute("INSERT INTO verification_watch_diagnostics(event_id,code,created_at,source) VALUES (?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'),'host_probe')",(event_id,state));count+=1
    return count
