import json
import os
import re
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from optimization_worker import shein_four_groups as groups
from optimization_worker.interactive_dispatcher import direct_collection_prompt
from optimization_worker.research_bridge_protocol import handle_message
from optimization_worker.research_return_bridge import build_bridge
from test_shein_four_groups import v5case
from test_shein_research_terms import fixture


class SourceTerms(unittest.TestCase):
    def test_source_only_is_explicit_and_digest_bound(self):
        record, claim, profile = fixture()
        snap = record['context']['snapshot']['payload']
        snap.update(search_group_schema=5, search_audience='women')
        legacy = groups.seal(record, claim, profile, None)
        with patch.dict(os.environ, SHEIN_FOUR_GROUP_SNAPSHOTS='all',
                        OPTIMIZATION_SEARCH_TERM_MODE='source_only_v1'):
            self.assertTrue(groups.source_only(record))
            self.assertFalse(groups.source_only(dict(record, suggestion_bootstrap={'version':'shein-home-v1'})))
            selection = groups.seal(record, claim, profile, None, generation_mode='source_only_v1')
            self.assertEqual(selection['groups'], legacy['groups'])
            self.assertNotEqual(selection['search_digest'], legacy['search_digest'])
            with self.assertRaises(ValueError):
                groups.seal(record, claim, profile, [], generation_mode='source_only_v1')
        with patch.dict(os.environ, OPTIMIZATION_SEARCH_TERM_MODE='platform_suggestions'):
            self.assertTrue(groups.source_only(dict(record, suggestion_selection=selection)))
            groups.validate_v5_selection(selection, record, claim)
            groups.validate_v5_selection(legacy, record, claim)
            with self.assertRaises(ValueError):
                groups.validate_v5_selection(dict(selection, generation_mode='other'), record, claim)


def setup_case(test, mx=False):
    case = v5case(test)
    with case.store._db() as db:
        row = case.store._get(db, case.id)
        row.pop('suggestion_bootstrap')
        if mx:
            doc = (Path(__file__).parents[1]/'RESEARCH_BRIDGE.md').read_text()
            case.profile = json.loads(re.findall(r'```json\n(.*?)\n```', doc, re.S)[-1])['visual_profile']
            row['payload']['site_id'] = case.claim['payload']['site_id'] = 'MLM'
            snap = row['context']['snapshot']['payload']
            snap['site_id'] = 'MLM'
            snap['collection_config'].update(platform='mercado-libre-mx', strategy='card-home-v4')
        case.store._put(db, row)
    case.context['snapshot'] = row['context']['snapshot']
    for guard in (patch('optimization_worker.host_session.worker_records',
                        return_value=[dict(request_id=case.id, claim=case.claim)]),
                  patch('optimization_worker.host_session.fence')):
        guard.start()
        test.addCleanup(guard.stop)
    bridge = build_bridge(case.id, Mock(), case.store, 'unused', ledger_path_override=case.path)
    test.addCleanup(bridge.close)
    case.data = dict(source_artifact_id='1', viewed_source_sha256=case.sha, profile=case.profile)
    def send(operation='generate_search_terms', data=None):
        raw = json.dumps(dict(operation=operation, data=case.data if data is None else data)).encode()
        return json.loads(handle_message(bridge, raw))
    case.send = send
    case.bridge = bridge
    return case


@patch.dict(os.environ, OPTIMIZATION_SEARCH_TERM_MODE='source_only_v1')
class DirectGeneration(unittest.TestCase):
    def test_both_platforms_return_frozen_selection_without_dropdown(self):
        for mx in (False, True):
            with self.subTest(mx=mx):
                case = setup_case(self, mx)
                def status():
                    return case.send('binding_status', {})['binding']
                self.assertEqual(status()['next_operation'], 'generate_search_terms')
                self.assertFalse(case.send('prepare_suggestions', dict(source_artifact_id='1',
                    viewed_source_sha256=case.sha, category='dress', anchor=case.profile['query_seeds'][0]))['accepted'])
                self.assertFalse(case.send(data=dict(case.data, viewed_source_sha256='0'*64))['accepted'])
                self.assertFalse(case.send(data=dict(case.data, suggestions=[]))['accepted'])
                result = case.send()
                self.assertTrue(result['accepted'], result)
                self.assertEqual(case.send(), result)
                self.assertEqual(status()['next_operation'], 'plan')
                self.assertEqual(status()['queries'], result['selection']['queries'])
                row = case.store.inspect(case.id)
                self.assertNotIn('suggestion_unavailable', row)
                self.assertIsNone(row['suggestion_selection']['suggestions'])
                self.assertTrue(1 <= len(status()['queries']) <= 4)
                self.assertFalse(case.send('suggestions_unavailable', {'reason':'suggestions_unavailable'})['accepted'])
                self.assertFalse(case.send('seal_suggestions', {'profile':case.profile})['accepted'])
                if not mx:
                    case.bind(row['suggestion_selection'])
                    self.assertEqual(status()['next_operation'], 'search_next')

    def test_direct_prompt_omits_read_and_fallback_commands(self):
        case = setup_case(self)
        prompt = direct_collection_prompt(dict(action='browse_research',context=case.context))
        self.assertIn('generate_search_terms', prompt)
        for op in ('prepare_suggestions','record_suggestions','suggestions_unavailable','seal_suggestions'):
            self.assertNotIn(op, prompt)

    def test_legacy_draft_still_requires_evidence(self):
        case = v5case(self)
        self.assertFalse(groups.source_only(case.store.inspect(case.id)))
        self.assertEqual(case.seal()['search_term_version'], 5)


@patch.dict(os.environ, OPTIMIZATION_SEARCH_TERM_MODE='source_only_v1')
class Recovery(unittest.TestCase):
    def prepare(self, mx=False, bound=False):
        from optimization_worker.home_suggestion_bootstrap import restore_home_suggestions
        case = setup_case(self, mx)
        self.assertTrue(case.send()['accepted'])
        selection = case.store.inspect(case.id)['suggestion_selection']
        if bound:
            case.bind(selection)
        claim = dict(case.claim, lease_epoch=2)
        new_id = 'b' + case.id[1:]
        case.store.enqueue(new_id, 'research.bestseller', claim['payload'], case.context)
        def restore(authorized=True):
            restore_home_suggestions(case.store, case.id, new_id, case.claim, claim, case.db,
                                     case.plan if bound else None, authorize=lambda: authorized, fence=lambda: True)
        return case, claim, new_id, selection, restore

    def test_restores_without_observations_before_and_after_plan(self):
        import sqlite3
        from contextlib import closing
        from optimization_worker.home_suggestion_bootstrap import available_expansion
        for mx, bound in ((True, False), (False, False), (False, True)):
            with self.subTest(mx=mx, bound=bound):
                case, claim, new_id, selection, restore = self.prepare(mx, bound)
                with self.assertRaises(ValueError):
                    restore(False)
                with patch.dict(os.environ, OPTIMIZATION_SEARCH_TERM_MODE='platform_suggestions'):
                    restore()
                    restore()
                    row = case.store.inspect(new_id)
                    self.assertEqual(row['suggestion_selection'], selection)
                    self.assertNotIn('suggestion_unavailable', row)
                    prompt = direct_collection_prompt(dict(context=case.context), preparation_record=row)
                    self.assertIn('generate_search_terms', prompt)
                    used = [q['text'] for q in selection['queries']]
                    with closing(sqlite3.connect(':memory:')) as empty:
                        self.assertEqual(available_expansion(case.store, new_id, claim, empty, used,
                                                             fence=lambda: True), [])
                        with self.assertRaises(ValueError):
                            available_expansion(case.store, new_id, claim, empty, [], fence=lambda: True)

    def test_rejects_conflict_without_writing_target(self):
        for key in ('search_digest', 'suggestion_unavailable', 'draft'):
            with self.subTest(key=key):
                case, claim, new_id, selection, restore = self.prepare()
                with case.store._db() as db:
                    row = case.store._get(db, case.id)
                    if key == 'search_digest':
                        row['suggestion_selection'][key] = '0'*64
                    elif key == 'draft':
                        row['suggestion_bootstrap']['source_sha256'] = '0'*64
                    else:
                        row[key] = dict(source='host_report', reason='browser_unavailable')
                    case.store._put(db, row)
                with self.assertRaises(ValueError):
                    restore()
                self.assertNotIn('suggestion_bootstrap', case.store.inspect(new_id))


class LaunchMode(unittest.TestCase):
    def test_scope_default_and_rollback(self):
        import plistlib
        from optimization_worker.research_launchd import service_environment, plist_bytes, SOURCE_KEYS
        values = dict.fromkeys(SOURCE_KEYS, 'sample')
        values['ODOO_OPTIMIZATION_URL'] = 'http://127.0.0.1:8069'
        paths = ('/repo', '/private')
        key = groups.MODE_ENV
        for mode in (None, 'source_only_v1', 'platform_suggestions'):
            with patch.dict(os.environ, {key:mode} if mode else {}, clear=True):
                self.assertNotIn(key, service_environment(values, *paths, '/home'))
                self.assertNotIn(key, plistlib.loads(plist_bytes(*paths))['EnvironmentVariables'])
                self.assertEqual(service_environment(values, *paths, '/home', scoped=True)[key],
                                 mode or 'platform_suggestions')
                self.assertEqual(plistlib.loads(plist_bytes(*paths, scoped=True))['EnvironmentVariables'][key],
                                 mode or 'platform_suggestions')
        with patch.dict(os.environ, {key:'typo'}):
            with self.assertRaises(ValueError):
                plist_bytes(*paths, scoped=True)

    @patch.dict(os.environ, OPTIMIZATION_SEARCH_TERM_MODE='source_only_v1')
    def test_prompts_keep_selection_modes(self):
        for mx in (True, False):
            case = setup_case(self, mx)
            snap = case.context['snapshot']['payload']
            for quick in (False, True):
                snap['homepage_selection'] = {'selection_mode': 'text_sales' if quick else 'visual'}
                prompt = direct_collection_prompt(dict(context=case.context, action='browse_research'))
                self.assertIn('generate_search_terms', prompt)
                self.assertEqual('visual_batch_next' in prompt, not quick)
                self.assertNotIn('record_suggestions', prompt)

    def test_category_groups_without_suggestions(self):
        from test_shein_group_features import features
        from test_mercado_four_groups import groups as mx_groups
        for category in ('dress', 'womens_pants_set', 'womens_skirt_set'):
            for rows in (groups.build_groups(features(category,'women',['long_sleeve'],garment='casual'), None),
                         mx_groups(category, ['long_sleeve'], audience='women', garment='casual')):
                self.assertEqual([r['group'] for r in rows], list(groups.GROUPS))
                self.assertTrue(rows[-1]['text'])
                texts = [r['text'] for r in rows if r['text']]
                self.assertEqual(len(texts), len(set(texts)))


class LegacyEvidence(unittest.TestCase):
    def test_legacy_v5_observations_still_require_matching_read(self):
        from optimization_worker.home_suggestion_bootstrap import available_expansion
        case = v5case(self)
        selection = case.seal(observed=True)
        used = [q['text'] for q in selection['queries']]
        self.assertEqual(available_expansion(case.store, case.id, case.claim, case.db, used, fence=lambda:True), [])
        case.db.execute("DELETE FROM home_suggestion_reads WHERE request_id=?", (case.id,))
        with self.assertRaisesRegex(ValueError, 'matching read evidence'):
            available_expansion(case.store, case.id, case.claim, case.db, used, fence=lambda:True)
