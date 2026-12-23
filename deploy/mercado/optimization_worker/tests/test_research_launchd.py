import unittest
import tempfile
from pathlib import Path
from optimization_worker.research_launchd import service_environment, plist_bytes, install_launch_agent, scoped_identity_preflight

class ResearchLaunchdTest(unittest.TestCase):
    def test_scoped_launcher_defaults_to_v4_and_respects_rollback(self):
        import os
        from unittest.mock import patch
        key = 'SHEIN_DRESS_V4_SNAPSHOTS'
        paths = ('/repo', '/private', '/home/user')
        with patch.dict(os.environ, {key: '42,43', 'UNRELATED_SETTING': 'hidden'}, clear=True):
            env = service_environment(self.values, *paths, scoped=True)
            self.assertEqual(env.get(key), '42,43')
            self.assertNotIn('UNRELATED_SETTING', env)
            self.assertNotIn(key, service_environment(self.values, *paths))
            del os.environ[key]
            self.assertEqual(service_environment(self.values, *paths, scoped=True)[key], 'all')
            for setting in ('off', ''):
                os.environ[key] = setting
                self.assertEqual(service_environment(self.values, *paths, scoped=True)[key], setting)

    def test_queued_retry_requires_explicit_proof_for_target_task(self):
        from unittest.mock import Mock
        client = Mock()
        proof = dict(scoped_worker=True, non_admin=True, legacy_artifact_denied=True,
                     task_id=240, fresh_task=False, retry_allowed=True)
        client.request.return_value = proof
        self.assertTrue(scoped_identity_preflight(client, 240))
        self.assertFalse(scoped_identity_preflight(client, 241))
        for invalid in (False, None, 'true'):
            client.request.return_value = dict(proof, retry_allowed=invalid)
            self.assertFalse(scoped_identity_preflight(client, 240))

    def test_scoped_resume_requires_server_confirmation_of_same_request(self):
        class C:
            def request(self,method,path,body):
                if path.endswith('scoped-preflight'):
                    return {'scoped_worker':True,'non_admin':True,'legacy_artifact_denied':True,'fresh_task':False,'task_id':42}
                return {'task_id':42,'request_id':'r','resume_allowed':True,'coverage':'unknown'}
        self.assertTrue(scoped_identity_preflight(C(),42,resume={'request_id':'r','lease_token':'x','lease_epoch':1}))
        self.assertFalse(scoped_identity_preflight(C(),42))
    def test_scoped_preflight_requires_positive_server_proof_and_target(self):
        class C:
            def request(self, method, path, body):
                return {'scoped_worker':True,'non_admin':True,'legacy_artifact_denied':True,'fresh_task':True,'task_id':42}
        self.assertTrue(scoped_identity_preflight(C(),42))
        self.assertFalse(scoped_identity_preflight(C(),None))
        class Missing:
            def request(self,*a): return {'scoped_worker':True,'non_admin':True,'fresh_task':True,'task_id':42}
        self.assertFalse(scoped_identity_preflight(Missing(),42))
    def test_scoped_queue_preflight_requires_independent_identity_and_atomic_queue_proof(self):
        class C:
            def request(self,method,path,body):
                self.path=path
                return {'scoped_worker':True,'non_admin':True,'legacy_artifact_denied':True,'new_tasks_only':True,'case_id':229}
        c=C()
        self.assertTrue(scoped_identity_preflight(c,None,case_id=229))
        self.assertEqual(c.path,'/internal/meli-optimization/scoped-identity')
        self.assertFalse(scoped_identity_preflight(c,None,case_id=None))
    def test_scoped_identity_has_separate_state_and_opt_in(self):
        env=service_environment(self.values,'/repo','/private','/home/user',scoped=True)
        self.assertEqual(env['OPTIMIZATION_RESEARCH_LEDGER_V1'],'1')
        self.assertEqual(env['OPTIMIZATION_JOURNAL'],'/private/research-scoped-worker.sqlite')
        self.assertEqual(env['OPTIMIZATION_HOST_SESSION'],'/private/research-scoped-host.sqlite')
        self.assertEqual(env['OPTIMIZATION_DISPATCH_JOURNAL'],'/private/research-scoped-dispatch.sqlite')
        self.assertEqual(env['OPTIMIZATION_RESEARCH_LOCK'],'/private/research-service.lock')
        self.assertNotIn('OPTIMIZATION_RESEARCH_LEDGER_V1',service_environment(self.values,'/repo','/private','/home/user'))
        self.assertIn(b'OPTIMIZATION_RESEARCH_SCOPED',plist_bytes('/repo','/private',scoped=True))
        self.assertNotIn(b'OPTIMIZATION_RESEARCH_SCOPED',plist_bytes('/repo','/private'))
    def setUp(self):
        self.values={'ODOO_API_KEY':'SYNTHETIC_SECRET','ODOO_OPTIMIZATION_URL':'http://127.0.0.1:8069',
                     'OPTIMIZATION_JOURNAL':'/unused/worker.sqlite','OPTIMIZATION_HOST_SESSION':'/unused/host.sqlite'}
    def test_private_credential_is_not_in_launchd_plist(self):
        content=plist_bytes('/repo','/private')
        self.assertNotIn(b'SYNTHETIC_SECRET',content)
        self.assertNotIn(b'ODOO_API_KEY',content)
        self.assertIn(b'optimization_worker.research_launchd',content)
    def test_isolated_paths_and_probe_case(self):
        env=service_environment(self.values,'/repo','/private','/home/user')
        self.assertEqual(env['ODOO_API_KEY'],'SYNTHETIC_SECRET')
        self.assertEqual(env['OPTIMIZATION_PROBE_CASE_ID'],'229')
        self.assertEqual(env['OPTIMIZATION_JOURNAL'],'/private/research-worker.sqlite')
        self.assertEqual(env['OPTIMIZATION_HOST_SESSION'],'/private/research-host.sqlite')
        self.assertEqual(env['OPTIMIZATION_CODEX_PROXY'],'http://127.0.0.1:7897')
        self.assertNotIn('HTTP_PROXY',env)
    def test_invalid_source_config_fails_closed(self):
        for value in (dict(self.values, ODOO_OPTIMIZATION_URL='https://elsewhere.test'),dict(self.values,ODOO_API_KEY=''),dict(self.values, OTHER='x')):
            with self.subTest(value=value), self.assertRaises(ValueError):
                service_environment(value,'/repo','/private','/home/user')

    def test_restart_uses_same_private_journals_without_leaking_token_to_plist(self):
        first=service_environment(self.values,'/repo','/private','/home/user')
        second=service_environment(self.values,'/repo','/private','/home/user')
        for key in ('OPTIMIZATION_JOURNAL','OPTIMIZATION_HOST_SESSION','OPTIMIZATION_DISPATCH_JOURNAL','OPTIMIZATION_RESEARCH_LOCK'):
            self.assertEqual(first[key],second[key])
        self.assertNotIn(first['ODOO_API_KEY'].encode(),plist_bytes('/repo','/private'))

    def test_installs_login_agent_idempotently_and_never_overwrites_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp); (home/'Library').mkdir(); (home/'Library/LaunchAgents').mkdir()
            data=plist_bytes('/repo','/private')
            path=install_launch_agent(home,data)
            self.assertEqual(path.parent,home/'Library/LaunchAgents')
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
            self.assertEqual(path.read_bytes(),data)
            self.assertEqual(install_launch_agent(home,data),path)
            path.write_text('user configuration')
            with self.assertRaises((ValueError,PermissionError)): install_launch_agent(home,data)
            self.assertEqual(path.read_text(),'user configuration')

    def test_rejects_symlink_launchagents_and_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp); (home/'Library').mkdir(); real=home/'real'; real.mkdir()
            (home/'Library/LaunchAgents').symlink_to(real)
            with self.assertRaises((ValueError,PermissionError,OSError)): install_launch_agent(home,b'x')
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp); (home/'Library').mkdir(); d=home/'Library/LaunchAgents'; d.mkdir()
            (d/'local.odoo.optimization-research-host.plist').symlink_to(home/'victim')
            with self.assertRaises((ValueError,PermissionError,OSError)): install_launch_agent(home,b'x')


class V5LaunchTest(unittest.TestCase):
    def test_scope(self):
        import os, plistlib
        from unittest.mock import patch
        from optimization_worker.research_launchd import SOURCE_KEYS
        key='SHEIN_FOUR_GROUP_SNAPSHOTS'
        values=dict.fromkeys(SOURCE_KEYS,'value')
        values['ODOO_OPTIMIZATION_URL']='http://127.0.0.1:8069'
        for value,expected in [('all','all'),('123','off'),('off','off')]:
            with patch.dict(os.environ,{key:value}):
                self.assertEqual(service_environment(values,'/r','/p','/h',scoped=True).get(key),expected)
                self.assertNotIn(key,service_environment(values,'/r','/p','/h'))
                self.assertEqual(plistlib.loads(plist_bytes('/r','/p',scoped=True))['EnvironmentVariables'][key],expected)


class AutoRoundLaunchTest(unittest.TestCase):
    def test_scope(self):
        import os
        import plistlib
        from unittest.mock import patch
        from optimization_worker.research_launchd import SOURCE_KEYS
        values = dict.fromkeys(SOURCE_KEYS, 'test')
        values['ODOO_OPTIMIZATION_URL'] = 'http://127.0.0.1:8069'
        key = 'SHEIN_AUTO_ROUND_SUBMIT'
        for raw in ('v5', 'off', '', 'all'):
            with patch.dict(os.environ, {key:raw}, clear=True):
                expected = 'v5' if raw == 'v5' else 'off'
                env = service_environment(values, '/repo', '/state', '/home', scoped=True)
                self.assertEqual(env.get(key), expected)
                self.assertNotIn(key, service_environment(values, '/repo', '/state', '/home'))
                doc = plistlib.loads(plist_bytes('/repo', '/state', scoped=True))
                self.assertEqual(doc['EnvironmentVariables'][key], expected)


class VisualNativeLaunchTest(unittest.TestCase):
    def test_visual_click_requires_explicit_scoped_opt_in(self):
        import os
        import plistlib
        from unittest.mock import patch
        from optimization_worker.research_launchd import SOURCE_KEYS
        values = dict.fromkeys(SOURCE_KEYS, 'test')
        values['ODOO_OPTIMIZATION_URL'] = 'http://127.0.0.1:8069'
        key = 'SHEIN_VISUAL_NATIVE_SORT'
        for raw in ('1', '0', 'yes', None):
            with self.subTest(raw=raw), patch.dict(os.environ, {key: raw} if raw else {}, clear=True):
                for scoped in (False, True):
                    configured = plistlib.loads(plist_bytes('/repo', '/state', scoped=scoped))
                    runtime = service_environment(values, '/repo', '/state', '/home', scoped=scoped)
                    expected = '1' if scoped and raw == '1' else None
                    self.assertEqual(configured['EnvironmentVariables'].get(key), expected)
                    self.assertEqual(runtime.get(key), expected)


class GalleryLauncher(unittest.TestCase):
    def test_mode_is_scoped_and_validated(self):
        import os, plistlib
        from unittest.mock import patch
        values = dict(ODOO_API_KEY='test', ODOO_OPTIMIZATION_URL='http://127.0.0.1:8069',
                      OPTIMIZATION_JOURNAL='/unused', OPTIMIZATION_HOST_SESSION='/unused')
        key = 'OPTIMIZATION_SHEIN_GALLERY_MODE'
        for mode in ('worker_auto','worker','compact','legacy','bad'):
            with patch.dict(os.environ,{key:mode}):
                expected = 'legacy' if mode == 'bad' else mode
                self.assertEqual(service_environment(values,'/r','/p','/h',scoped=True)[key],expected)
                self.assertEqual(plistlib.loads(plist_bytes('/r','/p',scoped=True))['EnvironmentVariables'][key],expected)
                self.assertNotIn(key,service_environment(values,'/r','/p','/h'))
