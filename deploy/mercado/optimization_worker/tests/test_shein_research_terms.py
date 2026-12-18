import json
import unittest
from copy import deepcopy
from pathlib import Path

from optimization_worker.domain import canonical_hash
from optimization_worker.shein_research_terms import parse_term, research_inputs
from optimization_worker.visual_profile import validate_profile


def fixture():
    data = json.loads((Path(__file__).parent / 'fixtures/shein_shirt_dress.json').read_text())
    profile = validate_profile(data['profile'], 'shein-us')
    facts = dict(facts=[dict(category='visual', name=k, value=v, evidence_ids=['image:1'])
                        for k, v in data['facts'].items()],
                 evidence=[dict(id='image:1', source='artifact:1:sha256:' + 'a'*64)])
    keywords = dict(status='partial', evidence=[dict(id='facts-input')],
                    keywords=[dict(text=w, evidence_ids=['facts-input']) for w in data['words']])
    payload = dict(site_id='SHEIN_US', facts_artifact_id='2', keywords_artifact_id='3')
    claim = dict(id=42, company_id=7, snapshot_id=5, task_type='research.bestseller',
                 lease_epoch=1, input_hash='abc', payload=payload)
    config = dict(platform='shein-us', strategy='shein-home-v1', full_homepage=True,
                  homepage_rounds=True, min_sold=100, result_limit=10)
    snapshot = dict(snapshot_id=5, company_id=7, case_id=4, payload=dict(
        site_id='SHEIN_US', source_image_artifact_ids=[1], collection_mode='card-only-v1',
        collection_config=config))
    artifacts = {str(i): dict(company_id=7, case_id=4, artifact_id=i, payload=p, digest=canonical_hash(p))
                 for i, p in [(2, facts), (3, keywords)]}
    artifacts['1'] = dict(artifact_id=1, company_id=7, case_id=4, digest='a'*64)
    return dict(payload=deepcopy(payload), context=dict(snapshot=snapshot, artifacts=artifacts)), claim, profile


class ResearchInputsTests(unittest.TestCase):
    def test_filtered_visual_evidence(self):
        data = research_inputs(*fixture())
        accepted = {r['text'] for r in data['accepted']}
        self.assertEqual(len(data['accepted']) + len(data['rejected']), 24)
        self.assertIn('button front maxi dress', accepted)
        self.assertTrue({'gold button dress', 'light pink dress'}.isdisjoint(accepted))
        self.assertEqual(data['attributes'], ['aline', 'belt', 'button', 'maxi', 'shirt', 'short'])

    def test_excludes_unverified_or_conflicting_details(self):
        for term, reason in [('pink dress', 'color_size'), ('petite dress', 'color_size'),
                             ('silk dress', 'unsupported'), ('dress pants', 'category'),
                             ('long sleeve dress', 'contradiction'), ('strapless', 'category'),
                             ('http://example.com', 'invalid_text'), ('dress\n', 'invalid_text'),
                             ('dress ' * 25, 'invalid_text'), ('belted dress', 'contradiction')]:
            with self.subTest(term=term):
                self.assertEqual(parse_term(term, {'short'})[1], reason)
        self.assertEqual(parse_term('Button-down   dresses', {'button'}), (('button',), ''))

    def test_ownership_and_evidence(self):
        for key in ('snapshot_id', 'company_id', 'case_id', 'artifact_id', 'site_id', 'digest',
                    'facts_artifact_id', 'image', 'evidence_ids', 'facts_evidence'):
            record, claim, profile = fixture()
            ctx = record['context']
            art = ctx['artifacts']['3']
            if key == 'snapshot_id':
                ctx['snapshot'][key] += 1
            elif key in ('site_id', 'facts_artifact_id'):
                record['payload'][key] = 'other'
            elif key == 'image':
                ctx['snapshot']['payload']['source_image_artifact_ids'] = [9]
            elif key in ('evidence_ids', 'facts_evidence'):
                name = 'keywords' if key == 'evidence_ids' else 'facts'
                art = ctx['artifacts']['3' if name == 'keywords' else '2']
                art['payload'][name][0]['evidence_ids'] = ['unknown']
                art['digest'] = canonical_hash(art['payload'])
            else:
                art[key] = 99
            with self.subTest(field=key), self.assertRaises(ValueError):
                research_inputs(record, claim, profile)

    def test_no_inference_from_decorations_negation_or_seeds(self):
        record, claim, profile = fixture()
        art = record['context']['artifacts']['2']
        for fact in art['payload']['facts']:
            if fact['name'] in ('闭合方式', '领型', '可见装饰'):
                fact['value'] = '尖领，装饰纽扣，无腰带'
        art['digest'] = canonical_hash(art['payload'])
        profile['construction'] = ['long sleeve', 'pleats']
        profile['defining_features'] = ['shirt collar', 'belt']
        self.assertEqual(research_inputs(record, claim, profile)['attributes'], ['aline'])

    def test_wrong_garment_and_negative_facts(self):
        self.assertEqual(parse_term('button down dress shirt', {'shirt','button'})[1], 'category')
        self.assertEqual(parse_term('shirt dress button front', {'shirt','button'})[1], '')
        self.assertEqual(parse_term('dresses shirt collar', {'shirt'})[1], 'category')

    def test_decorative_buttons_do_not_prove_closure(self):
        for text in ('前中单排纽扣仅为装饰，背后拉链', '未见清晰前排扣', '装饰性前排扣', '前排扣不确定'):
            record, claim, profile = fixture()
            art = record['context']['artifacts']['2']
            next(row for row in art['payload']['facts'] if row['name'] == '闭合方式')['value'] = text
            art['digest'] = canonical_hash(art['payload'])
            with self.subTest(text=text):
                self.assertNotIn('button', research_inputs(record, claim, profile)['attributes'])

    def test_image_evidence_matches_snapshot_bytes(self):
        record, claim, profile = fixture()
        record['context']['artifacts']['1']['digest'] = 'b'*64
        with self.assertRaises(ValueError):
            research_inputs(record, claim, profile)

    def test_empty(self):
        record, claim, profile = fixture()
        art = record['context']['artifacts']['3']
        art['payload'].update(status='empty', keywords=[])
        art['digest'] = canonical_hash(art['payload'])
        self.assertEqual(research_inputs(record, claim, profile)['accepted'], [])


EXPECTED = [
    'button front shirt dress', 'button front maxi dress', 'short sleeve belted shirt dress',
    'collared shirt dress', 'belted maxi dress', 'A-line maxi dress',
    'short sleeve maxi dress', 'maxi dress', 'dress',
]


class QueryOrderTests(unittest.TestCase):
    def setUp(self):
        record, claim, self.profile = fixture()
        self.data = research_inputs(record, claim, self.profile)

    def queries(self, ranked=()):
        from optimization_worker.shein_research_terms import dress_queries
        return dress_queries(self.data, list(ranked), self.profile)

    def test_fallback_preserves_research_and_last_broad_term(self):
        rows = self.queries()
        self.assertEqual([r['text'] for r in rows], EXPECTED)
        self.assertEqual([r['audit']['origin'] for r in rows[:3]], ['combined', 'keyword', 'keyword'])
        self.assertEqual(rows[0]['audit']['keyword_indices'], [5, 7])
        self.assertEqual(rows[7]['audit']['origin'], 'relaxed')
        self.assertTrue(all(r['source'] == 'image_fallback' and 'position' not in r for r in rows))

    def test_observed_text_wins_without_appended_style(self):
        from optimization_worker.home_suggestions import rank_shein_suggestions, constrained_suggestions
        suggestions = ['pink button front shirt dress', 'wedding dress', 'petite shirt dress',
                       'button down shirt dress', 'shirt dress button front', 'long sleeve shirt dress']
        ranked = rank_shein_suggestions('dress', [dict(position=i, text=s)
                                        for i, s in enumerate(suggestions, 1)], [])
        rows = self.queries(constrained_suggestions(ranked, self.profile))
        self.assertEqual([r['text'] for r in rows], [suggestions[3], *EXPECTED[1:]])
        self.assertEqual(rows[0]['position'], 4)
        self.assertEqual(rows[0]['source'], 'platform_suggestion')
        self.assertEqual(rows[0]['audit']['origin'], 'observed')

    def test_seed_permutation_preserves_provenance(self):
        self.profile['query_seeds'] = EXPECTED[1:3] + EXPECTED[:1]
        rows = self.queries()
        self.assertEqual([r['text'] for r in rows[:3]], self.profile['query_seeds'])
        self.assertEqual(rows[2]['audit']['origin'], 'combined')

    def test_attributes_require_research_and_profile(self):
        self.data['accepted'] = [r for r in self.data['accepted']
                                 if not set(r['attributes']) & {'belt', 'short'}]
        self.assertEqual([r['text'] for r in self.queries()], [EXPECTED[i] for i in [0, 1, 3, 5, 7, 8]])
        self.data['accepted'] = self.data['accepted'][:1]
        self.assertEqual(self.queries(), [])

    def test_requires_direct_structure_and_fills_short_plan(self):
        self.data['accepted'] = [r for r in self.data['accepted'] if r['index'] in (1, 5, 21)]
        self.assertEqual([r['text'] for r in self.queries()],
                         [EXPECTED[2], EXPECTED[3], 'belted shirt dress', 'dress'])
        self.data['accepted'] = [dict(text='button front belted maxi dress', index=1,
                                      attributes=['belt', 'button', 'maxi'])]
        self.assertEqual(self.queries(), [])
