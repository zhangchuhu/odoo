import sqlite3,tempfile,unittest
from pathlib import Path
from unittest.mock import Mock
from optimization_worker.home_verification_watch import initialize,arm,armed_info

class VerificationBrowserMonitorTests(unittest.TestCase):
 def test_records_only_waiting_verification_and_deduplicates_transitions(self):
  from optimization_worker.verification_browser_monitor import observe_waiting_browsers
  with tempfile.TemporaryDirectory() as folder:
   path=Path(folder)/'ledger';task=(1,329,280,4);binding={'tab_id':7,'window_id':8,'session_id':'a'*32}
   with sqlite3.connect(path) as db:
    initialize(db);arm(db,'request',task,'detail',{'platform':'shein-us','product_id':'123'},binding,fence=lambda:True)
   store=Mock();store.inspect.return_value={'state':'waiting','reason':'captcha_required'}
   for state in ('browser_running','browser_running','browser_not_running','browser_probe_unavailable'):
    observe_waiting_browsers(path,store,probe=lambda:state)
   with sqlite3.connect(path) as db:
    rows=db.execute("select code,source from verification_watch_diagnostics order by id").fetchall()
   self.assertEqual(rows,[(x,'host_probe') for x in ('browser_running','browser_not_running','browser_probe_unavailable')])
   store.inspect.return_value={'state':'prepared'}
   self.assertEqual(observe_waiting_browsers(path,store,probe=lambda:'browser_running'),0)
 def test_unexpected_probe_value_is_unknown(self):
  from optimization_worker.verification_browser_monitor import classify_browser_probe
  self.assertEqual(classify_browser_probe('true',0),'browser_running')
  self.assertEqual(classify_browser_probe('false',0),'browser_not_running')
  self.assertEqual(classify_browser_probe('secret',1),'browser_probe_unavailable')
