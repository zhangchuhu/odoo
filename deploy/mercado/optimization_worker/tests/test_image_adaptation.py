import hashlib
import tempfile
import unittest
from pathlib import Path

from optimization_worker.domain import canonical_hash
from optimization_worker.host_session import SessionProvider, SessionSkipped, SessionStore
from optimization_worker.image_adaptation import assess_adaptation


class AdaptationTest(unittest.TestCase):
    def setUp(self):
        self.regions = ['button close-up', 'back view']
        self.sources = {'1': 'a' * 64, '2': 'b' * 64}
        self.report = {'regions': [
            {'index': 0, 'decision': 'replace', 'source_ids': ['1'], 'detail': 'Use the evidenced cuff'},
            {'index': 1, 'decision': 'unsupported', 'source_ids': [], 'detail': 'No back view'},
        ]}

    def test_unsupported_region_skips_with_precise_reason(self):
        result = assess_adaptation(self.regions, self.sources, self.report)
        self.assertEqual(result['decision'], 'skip')
        self.assertEqual(result['unsupported'][0]['index'], 1)

    def test_target_detail_replaced_from_evidenced_reference(self):
        self.report['regions'][1] = {'index': 1, 'decision': 'direct', 'source_ids': ['2'], 'detail': 'Back construction visible'}
        self.assertEqual(assess_adaptation(self.regions, self.sources, self.report)['decision'], 'generate')

    def test_missing_or_unbound_evidence_is_not_skip(self):
        for bad in ([], ['unknown']):
            report = {'regions': [dict(self.report['regions'][0], source_ids=bad), self.report['regions'][1]]}
            with self.assertRaises(ValueError):
                assess_adaptation(self.regions, self.sources, report)

    def test_region_coverage_must_be_complete_and_unique(self):
        for rows in (self.report['regions'][:1], [self.report['regions'][0]] * 2):
            with self.assertRaises(ValueError):
                assess_adaptation(self.regions, self.sources, {'regions': rows})

    def test_product_text_requires_evidence_and_qc_uses_replacement(self):
        from optimization_worker.image_adaptation import adapt_text
        original = ['SALE!', 'One shoulder top']
        rows = [
            {'index':0, 'decision':'preserve', 'source_ids':[], 'replacement':'SALE!'},
            {'index':1, 'decision':'replace', 'source_ids':['1'], 'replacement':'Long sleeve top'},
        ]
        self.assertEqual(adapt_text(original, self.sources, rows), ['SALE!', 'Long sleeve top'])
        rows[1]['source_ids'] = []
        with self.assertRaises(ValueError):
            adapt_text(original, self.sources, rows)

    def test_unverifiable_product_text_triggers_skip(self):
        from optimization_worker.image_adaptation import adapt_text
        with self.assertRaisesRegex(ValueError, 'unsupported product text'):
            adapt_text(['One shoulder top'], self.sources, [
                {'index':0, 'decision':'unsupported', 'source_ids':[], 'replacement':''}])

    def test_source_size_chart_returns_bound_draft_without_generation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = SessionStore(root / 'host.sqlite', 'fixture')
            payload = {'source_artifact_ids': ['1', '2'], 'target_artifact_id': '3', 'generation_plan_id': '4'}
            images = {}
            artifacts = {}
            for ref in ('1', '2', '3'):
                path = root / ref
                raw = ref.encode()
                path.write_bytes(raw)
                images[ref] = str(path)
                artifacts[ref] = {'digest': hashlib.sha256(raw).hexdigest()}
            context = {'artifacts': artifacts, 'snapshot': {'snapshot_id': 281}}
            inventory = {'visible_text': ['Disponible en tallas CH y M']}
            with store._db() as db:
                store._put(db, {'request_id': 'r', 'task_type': 'image.generate', 'state': 'planning',
                                'payload': payload, 'context': context, 'images': images,
                                'binding': canonical_hash({'kind': 'image.generate', 'payload': payload, 'context': context}),
                                'confirmed_inventory': inventory})
            self.assertEqual(store.next(request_id='r')['action'], 'select_references')
            with store._db() as db:
                record = store._get(db, 'r')
                record['confirmed_inventory']['visible_text'] = ['Carta de Tamaños de la Ropa']
                store._put(db, record)
            action = store.next(request_id='r')
            self.assertEqual(action['action'], 'read_size_chart')
            self.assertEqual(action['chart_source_ids'], ['1', '2'])
            draft = {'issue': None, 'values': {'reference_id': '1', 'model_id': '2', 'unit': None,
                     'sizes': ['CH', 'M'], 'measurements': {'vest_chest': ['90', '94'], 'hip': [None, 'unreadable']}}}
            with self.assertRaisesRegex(ValueError, 'Original views'):
                store.size_chart('r', {'viewed_digests': {}, 'draft': draft})
            store.size_chart('r', {'viewed_digests': action['input_digests'], 'draft': draft})
            with self.assertRaises(SessionSkipped) as caught:
                SessionProvider(store).run('image.generate', payload, context, 'r')
            self.assertEqual(caught.exception.code, 'size_chart_review_required')
            self.assertEqual(caught.exception.evidence['size_chart_draft'], draft)
