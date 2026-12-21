import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from optimization_worker.candidate_image_upload import finish, import_candidate
from optimization_worker.domain import canonical_hash
from optimization_worker.gallery_recovery import recover_candidate
from optimization_worker.host_session import SessionStore
from optimization_worker.research_return_bridge import gallery_progress, next_gallery_step
from optimization_worker.research_upload import intent_id


class GalleryRecoveryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = SessionStore(Path(tmp.name) / 'store', 'test')
        self.claim = dict(company_id=2, snapshot_id=3, input_hash='abc', lease_epoch=9)
        plan = dict(request_id='current', company_id=2, snapshot_id=3, input_hash='abc')
        plan['digest'] = canonical_hash(plan)
        self.identity = 'shein-us:1'
        self.candidate = dict(platform='shein-us', item_id='1', url='product', evidence_ids=['collector'])
        self.img = dict(artifact_id='21', sha256='a'*64, source='old.png', order=0, evidence_ids=['collector'])
        self.original = dict(source_request_id='original', candidate=dict(self.candidate, images=[self.img],
                             gallery_image_urls=['old.png']), evidence=[dict(id='collector', source='old-proof')],
                             receipt=dict(identity=self.identity, library_id=7, payload_hash='b'*64))
        self.pending = dict(ledger_v1=True, candidate_import_v1=True, artifact_id='31', digest='c'*64,
                            result=dict(candidates=[self.candidate], evidence=[dict(id='collector', source='new-proof')]))
        self.record = dict(state='candidate_images_pending', request_id='current', collector_plan=plan, collector_pending=self.pending)
        self.client = Mock(research_ledger_enabled=True)
        self.client.recover_research_candidate.return_value = self.original
        self.client.seal_research_manifest.side_effect = lambda claim, rid, intents: dict(request_id=rid,intent_count=len(intents),coverage='unknown')

    def save(self):
        with self.store._db() as db:
            self.store._put(db, self.record)

    def recover(self):
        return recover_candidate(self.store, 'current', self.claim, self.identity, self.client, lambda: None)

    def test_reconcile_retains_attempt_and_seals_only_current_intents(self):
        attempted = dict(self.img, artifact_id='93', sha256='d'*64, source='new.webp')
        self.candidate.update(images=[attempted], gallery_image_urls=['new.webp'])
        intent = dict(state='unknown', digest='e'*64)
        self.pending.update(candidate_imports={self.identity:intent}, gallery_manifests={self.identity:{'images':['new.webp']}},
                            candidate_uploads={self.identity+':0':dict(state='confirmed',artifact_id='93',digest='d'*64,ledger_v1=True)})
        self.save()
        self.assertEqual(next_gallery_step(self.record)['stage'], 'reconcile_import')
        self.assertEqual(import_candidate(self.store,'current',self.claim,self.identity,self.client,lambda:None), self.original['receipt'])
        self.assertEqual(gallery_progress(self.store.inspect('current'))['completed'], 1)
        finish(self.store,'current',self.claim,lambda:None,require_manifest=True,client=self.client)
        record = self.store.inspect('current')
        self.assertEqual(record['gallery_recoveries'][self.identity]['attempt'], intent)
        self.assertEqual(record['gallery_recoveries'][self.identity]['attempted_candidate']['images'], [attempted])
        result = record['result']
        archived = result['candidates'][0]
        self.assertEqual(archived['images'][0]['artifact_id'], '21')
        proofs = {row['id']:row['source'] for row in result['evidence']}
        self.assertEqual(proofs[archived['images'][0]['evidence_ids'][0]], 'old-proof')
        self.client.seal_research_manifest.assert_called_once_with(self.claim,'current',[intent_id('evidence',''),intent_id('image',self.identity+':0')])
        self.client.import_research_candidate.assert_not_called()

    def test_tier_change_keeps_current_sales_evidence_and_reuses_gallery_evidence(self):
        self.candidate.update(sales_tier='supplemental', sold_lower_bound=150)
        self.pending['result'].update(candidates=[], supplemental_candidates=[self.candidate])
        self.original['candidate'].update(sales_tier='threshold_met', sold_lower_bound=1200)
        self.save()
        self.recover()
        finish(self.store, 'current', self.claim, lambda: None, require_manifest=True, client=self.client)
        result = self.store.inspect('current')['result']
        self.assertEqual(result['candidates'], [])
        row, = result['supplemental_candidates']
        self.assertEqual((row['sales_tier'], row['sold_lower_bound']), ('supplemental', 150))
        proofs = {entry['id']: entry['source'] for entry in result['evidence']}
        self.assertEqual(proofs[row['evidence_ids'][0]], 'new-proof')
        self.assertEqual(proofs[row['images'][0]['evidence_ids'][0]], 'old-proof')
        self.assertEqual(row['images'][0]['artifact_id'], '21')

    def test_card_only_recovery_requires_current_gallery_and_preserves_current_metrics(self):
        self.record['context'] = {'snapshot': {'payload': {'collection_mode': 'card-only-v1'}}}
        self.candidate.update(sales_tier='threshold_met', sold_lower_bound=750)
        self.original['candidate'].update(sales_tier='threshold_met', sold_lower_bound=500)
        self.save()
        self.assertIsNone(self.recover())
        self.client.recover_research_candidate.assert_not_called()

        proof = {'variant': 'black', 'photos': [{'source': self.img['source']}]}
        self.pending['gallery_manifests'] = {self.identity: {'images': [self.img['source']], 'gallery_evidence': proof}}
        self.save()
        self.original['receipt']['gallery_evidence_sha256'] = canonical_hash(dict(proof, variant='blue'))
        self.assertEqual(self.recover(), {'state': 'conflict', 'reason': 'archive_unverified'})
        self.assertEqual(gallery_progress(self.store.inspect('current'))['completed'], 0)

        self.save()
        self.original['receipt']['gallery_evidence_sha256'] = canonical_hash(proof)
        self.assertEqual(self.recover(), self.original['receipt'])
        finish(self.store, 'current', self.claim, lambda: None, require_manifest=True, client=self.client)
        result = self.store.inspect('current')['result']
        row, = result['candidates']
        self.assertEqual(row['sold_lower_bound'], 750)
        self.assertEqual(row['images'][0]['artifact_id'], '21')
        self.assertEqual(row['evidence_ids'], ['collector'])

    def test_homepage_gallery_returns_to_screening_only_after_terminal_receipts(self):
        from optimization_worker.homepage_gallery import carry_forward
        from optimization_worker.archived_recovery import _confirmed_images
        for platform in ('shein-us','mercado-libre-mx'):
            with self.subTest(platform=platform):
                identity = platform+':1'
                first = dict(platform=platform,item_id='1',url='first',raw_url='first')
                second = dict(platform=platform,item_id='2',url='second',raw_url='second')
                key = 'homepage-round-0'
                pending = dict(ledger_v1=True,candidate_import_v1=True,result=dict(candidates=[first]),
                               homepage_round=dict(index=0,final=False,evidence_key=key),
                               artifact_id='31',digest='c'*64)
                self.record['collector_pending'] = pending
                self.save()
                with self.assertRaises(ValueError):
                    finish(self.store,'current',self.claim,lambda:None,require_manifest=True,client=self.client)
                pending['gallery_skips']=[dict(identity=identity,reason='retry_exhausted')]
                self.save()
                finish(self.store,'current',self.claim,lambda:None,require_manifest=True,client=self.client)
                self.client.seal_research_manifest.assert_not_called()
                host = self.store.inspect('current')
                self.assertEqual(host['state'],'prepared')
                self.assertEqual(gallery_progress(host)['skipped'],1)
                next_pending = dict(ledger_v1=True,candidate_import_v1=True,result=dict(candidates=[first,second]),
                                    homepage_round=dict(index=1,final=True,evidence_key=''))
                carry_forward(next_pending,host['completed_homepage_gallery'])
                self.assertEqual(_confirmed_images(next_pending),{intent_id('evidence',key):dict(artifact_id='31',digest='c'*64)})
                self.assertEqual(next_gallery_step(dict(state='candidate_images_pending',collector_pending=next_pending))['identity'],platform+':2')
                self.assertEqual(len(next_pending['result']['candidates']),2)

    def test_final_quota_retains_eight_imports_and_two_gallery_failures(self):
        for platform in ('shein-us','mercado-libre-mx'):
            rows = [dict(platform=platform,item_id=str(i),url=f'product{i}',images=[dict(self.img)],
                         gallery_image_urls=['old.png']) for i in range(10)]
            identities = [platform+':'+r['item_id'] for r in rows]
            ledger = dict(state='confirmed',source='old.png',order=0,artifact_id='21',digest='a'*64,ledger_v1=True)
            self.pending.update(homepage_round=dict(index=1,final=True,evidence_key=''),
                                previous_round_receipts={'homepage-round-0':dict(artifact_id='9',digest='e'*64)},
                                gallery_skips=[dict(identity=k,reason='retry_exhausted') for k in identities[-2:]],
                                candidate_imports={k:dict(state='confirmed',library_id=i+1) for i,k in enumerate(identities[:8])},
                                candidate_uploads={k+':0':dict(ledger) for k in identities[:8]},
                                gallery_manifests={k:dict(images=['old.png']) for k in identities[:8]})
            self.pending['result']['candidates']=rows
            self.record['collector_pending']=self.pending
            self.save()
            self.assertEqual(next_gallery_step(self.record),dict(stage='finish'))
            finish(self.store,'current',self.claim,lambda:None,client=self.client)
            final=self.store.inspect('current')
            self.assertEqual(final['homepage_gallery_counts'],dict(selected=10,imported=8,failed=2,pending=0))
            self.assertEqual(final['result']['homepage_gallery_counts'],final['homepage_gallery_counts'])
            self.assertEqual(len(final['result']['candidates']),8)
            intents=self.client.seal_research_manifest.call_args.args[-1]
            self.assertEqual(len(intents),10)
            self.assertIn(intent_id('evidence','homepage-round-0'),intents)

    def test_timeout_retries_and_miss_cached_per_epoch(self):
        self.save()
        self.client.recover_research_candidate.side_effect = [TimeoutError(), None, self.original]
        with self.assertRaises(TimeoutError):
            self.recover()
        self.assertIsNone(self.recover())
        self.assertIsNone(self.recover())
        self.claim['lease_epoch'] += 1
        self.assertEqual(self.recover(), self.original['receipt'])
        self.assertEqual(next_gallery_step(self.store.inspect('current')), {'stage':'finish'})

    def test_legacy_single_image_uses_verified_original_url(self):
        candidate = self.original['candidate']
        del candidate['gallery_image_urls']
        candidate['image_url'] = self.img['source']
        self.save()
        self.recover()
        finish(self.store, 'current', self.claim, lambda: None, require_manifest=True, client=self.client)
        row, = self.store.inspect('current')['result']['candidates']
        self.assertEqual(row['gallery_image_urls'], [self.img['source']])

    def test_unverified_archive_defers_one_candidate_and_preserves_prior_digest(self):
        from optimization_worker.gallery_recovery import ARCHIVE_CONFLICT
        self.client.recover_research_candidate.return_value = dict(ARCHIVE_CONFLICT)
        self.pending['result']['candidates'].append(dict(self.candidate, item_id='2'))
        for prior in [None, dict(state='unknown', digest='d'*64, attempts=1)]:
            if prior:
                self.pending.update(candidate_imports={self.identity: prior},
                                    gallery_manifests={self.identity: {'images':['changed.webp']}},
                                    candidate_uploads={self.identity+':0': {'state':'confirmed'}})
            self.save()
            self.assertEqual(self.recover(), ARCHIVE_CONFLICT)
            record = self.store.inspect('current')
            self.assertEqual(next_gallery_step(record)['identity'], 'shein-us:2')
            intent = record['collector_pending']['candidate_imports'][self.identity]
            self.assertEqual(intent.get('digest'), prior['digest'] if prior else None)
            self.assertEqual(intent['reason'], 'archive_unverified')
            progress = gallery_progress(record)
            self.assertEqual(progress['completed'], 0)
            self.assertEqual(progress['items'][0]['state'], 'deferred')
            self.assertNotIn('gallery_recoveries', record['collector_pending'])
            self.assertIsNone(import_candidate(self.store,'current',self.claim,self.identity,self.client,lambda:None))
        self.client.import_research_candidate.assert_not_called()

    def test_rotation_during_lookup_cannot_commit(self):
        from optimization_worker.host_session import fence
        self.claim.update(id=447, lease_token='old')
        self.save()
        latest = dict(self.claim)
        def rotate(*args):
            latest.update(lease_epoch=10, lease_token='new')
            return self.original
        self.client.recover_research_candidate.side_effect = rotate
        with patch('optimization_worker.host_session.worker_records', return_value=[dict(claim=latest, request_id='current')]):
            with self.assertRaisesRegex(ValueError, 'lease changed'):
                recover_candidate(self.store, 'current', self.claim, self.identity, self.client,
                                  lambda: fence(self.client, 'journal', 'current', expected_claim=self.claim))
        self.assertNotIn('gallery_recoveries', self.store.inspect('current')['collector_pending'])

    def test_unverified_scoped_status_or_post_never_confirms(self):
        self.claim['shein_collection_policy'] = 'primary-v1'
        evidence = dict(variant_key='blue', sha256=self.img['sha256'])
        payload = dict(identity=self.identity, primary_evidence=evidence, gallery_evidence={'test':'proof'})
        digest = canonical_hash(payload)
        receipt = dict(self.original['receipt'], variant_key='blue', gallery_state='complete',
                       primary_sha256=self.img['sha256'], primary_source=self.img['source'],
                       gallery_evidence_sha256=canonical_hash(payload['gallery_evidence']))
        self.record['primary_imports'] = {self.identity:dict(state='confirmed', receipt=receipt, evidence=evidence)}
        self.client.recover_research_candidate.return_value = None
        for via_post in [False, True]:
            conflict = {'state': 'conflict', 'reason': 'archive_unverified'}
            for payload_hash, verification, expected in [(digest, None, 'unknown'), ('9'*64, None, 'unknown'),
                                                         (digest, conflict, 'deferred')]:
                self.save()
                self.client.recover_research_candidate.side_effect = [None, verification]
                direct = dict(receipt, payload_hash=payload_hash)
                self.client.research_candidate_import_status.return_value = None if via_post else direct
                self.client.import_research_candidate.return_value = direct
                with (
                    patch('optimization_worker.primary_candidate.repair_from_gallery', return_value=True),
                    patch('optimization_worker.candidate_image_upload.prepare_candidate_import', return_value=payload),
                ):
                    self.assertIsNone(import_candidate(self.store, 'current', self.claim, self.identity, self.client, lambda: None))
                pending = self.store.inspect('current')['collector_pending']
                self.assertEqual(pending['candidate_imports'][self.identity]['state'], expected)
                self.assertNotIn('gallery_recoveries', pending)

    def test_primary_requires_confirmed_variant_and_scoped_receipt(self):
        self.claim['shein_collection_policy'] = 'primary-v1'
        self.save()
        self.assertIsNone(self.recover())
        self.client.recover_research_candidate.assert_not_called()
        receipt = self.original['receipt']
        receipt.update(gallery_state='complete', variant_key='blue', primary_sha256=self.img['sha256'], primary_source=self.img['source'])
        self.record['primary_imports'] = {self.identity:dict(state='confirmed', evidence=dict(variant_key='blue'), receipt=copy.deepcopy(receipt))}
        self.save()
        self.assertEqual(self.recover(), receipt)
        self.client.recover_research_candidate.assert_called_once_with(self.claim, 'current', self.identity, 'blue')
