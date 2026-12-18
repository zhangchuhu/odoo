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

    def test_empty(self):
        record, claim, profile = fixture()
        art = record['context']['artifacts']['3']
        art['payload'].update(status='empty', keywords=[])
        art['digest'] = canonical_hash(art['payload'])
        self.assertEqual(research_inputs(record, claim, profile)['accepted'], [])
