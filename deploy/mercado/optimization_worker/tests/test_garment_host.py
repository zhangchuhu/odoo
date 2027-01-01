import base64
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from optimization_worker.domain import canonical_hash, DomainError
from optimization_worker.handlers import prepare
from optimization_worker.host_session import QC_CHECKS, SessionStore
from test_host_session import png, caps
from test_outfit_quality import report


class GarmentHost(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = SessionStore(self.root / 'session.db', 'test')
        self.chosen = list(map(str, range(1, 13)))
        self.items = {}
        self.fetched = []
        for i in range(1, 17):
            raw = png((0, 0, i))
            self.items[str(i)] = dict(artifact_id=i, case_id=8, company_id=1, mime_type='image/png',
                                      data=base64.b64encode(raw).decode(), digest=hashlib.sha256(raw).hexdigest())
        self.plan = dict(selection_version=2, snapshot_id=6, case_id=8, source_artifact_ids=self.chosen,
                         operation='garment_swap', target_color='black', anchor_artifact_id='12',
                         source_manifest=[dict(artifact_id=s, order=i, digest=self.items[s]['digest'])
                                          for i, s in enumerate(self.chosen)],
                         target_artifact_ids=['13', '14'], target_digests={s:self.items[s]['digest'] for s in ('13','14')})
        self.items['20'] = dict(artifact_id=20, company_id=1, case_id=8, payload=self.plan,
                                digest=canonical_hash(self.plan))
        self.payload = dict(schema_version='1', generation_plan_id='20', target_artifact_id='14',
                            source_artifact_ids=self.chosen)
        self.claim = dict(task_type='image.generate', company_id=1, snapshot_id=6, payload=self.payload)

    def artifact(self, ref):
        self.fetched.append(ref)
        self.assertNotEqual(ref, 'unselected')
        return self.items[ref]

    def snapshot(self, ref):
        return dict(snapshot_id=ref, case_id=8, company_id=1,
                    payload=dict(source_image_artifact_ids=['unselected'], source_images=[dict(path='unselected')]))

    def start(self, target='14'):
        payload = dict(self.payload, target_artifact_id=target)
        context = prepare(self, dict(self.claim, payload=payload))
        self.assertNotIn('unselected', str(context))
        self.store.enqueue(target, 'image.generate', payload, context)
        angle = 'front' if target == '13' else 'back'
        refs = ['1', '2'] if target == '13' else ['2', '1']
        evidence = [dict(source_id=s, angle={'1':'front','2':'back'}.get(s, 'detail or flat lay'),
                         information_score=95, roles=['size_chart' if s == '3' else 'model'],
                         observed_color='white' if s == '2' else 'black') for s in self.chosen]
        return dict(selected_reference_ids=refs + ['12'], target_color='black', source_evidence=evidence,
                    classification=angle, garment_instances=['dress'],
                    composition=dict(display='hanger', framing='full', focus='garment'),
                    length_lock={'dress': dict(source_id='1', hem='lower_calf')},
                    garment_facts=dict(required=['garment_type:dress','color:white'], forbidden=[]),
                    viewed_digests=self.store.next(request_id=target)['input_digests'])

    def generate(self, target='14'):
        plan = self.start(target)
        self.store.plan(target, plan)
        self.store.adaptation(target, dict(viewed_digests=plan['viewed_digests'], texts=[], regions=[
            dict(index=0, decision='direct', source_ids=plan['selected_reference_ids'], detail='visible')]))
        self.store.plan(target, plan)
        action = self.store.next(request_id=target)
        result = self.store.dispatch(target, caps(), action['input_digests'])
        usage = self.store.inspect(target)['quality_cycle']['attempts'][0]['usage']
        paths = result['invocation']['referenced_image_paths']
        self.assertEqual(paths, [action['image_paths'][i] for i in [target]+usage['selected_reference_ids']])
        self.assertEqual(action['target_path'], paths[0])
        self.assertEqual(set(action['image_paths'].values()), set(paths))
        self.assertNotIn('white', result['invocation']['prompt'])
        self.assertIn('black', result['invocation']['prompt'])
        self.assertEqual(usage['roles']['2'], 'structure_only')
        self.assertEqual(usage['excluded']['3'], 'size_chart')
        self.assertEqual(set(usage['excluded']), set(self.chosen)-set(usage['selected_reference_ids']))
        return usage, result

    def test_hanger_back_never_inherits_reference_model_on_retry(self):
        _, invocation = self.generate()
        prompt = invocation['invocation']['prompt']
        self.assertIn('hanger', prompt)
        self.assertIn('back view', prompt)
        self.assertIn('Do not introduce a person', prompt)
        self.assertNotIn('Reveal or cover', prompt)
        qc = self.candidate(invocation, 'black')
        qc['skill_report'].update(decision='reject', primary_defect='pose_changed',
                                  critical_defects=['layout_changed', 'pose_changed'])
        qc['checks'][3].update(status='failed', evidence='A person replaces the hanger')
        self.store.qc('14', qc)
        retry = self.store.dispatch('14', caps(), self.store.next()['input_digests'])['invocation']
        self.assertEqual(retry['referenced_image_paths'], invocation['invocation']['referenced_image_paths'])
        correction = retry['prompt'].split('Correction:')[-1]
        self.assertIn('hanger', correction)
        self.assertNotIn('body position', correction)

    def test_missing_or_changed_target_composition_cannot_dispatch(self):
        plan = self.start()
        composition = plan.pop('composition')
        with self.assertRaisesRegex(ValueError, 'composition'):
            self.store.plan('14', plan)
        plan['composition'] = composition
        self.store.plan('14', plan)
        self.assertEqual(self.store.next()['composition'], composition)
        self.store.adaptation('14', dict(viewed_digests=plan['viewed_digests'], texts=[], regions=[
            dict(index=0, decision='direct', source_ids=plan['selected_reference_ids'], detail='visible')]))
        with self.assertRaisesRegex(ValueError, 'composition'):
            self.store.plan('14', dict(plan, composition=dict(composition, display='model')))
        self.assertFalse(self.store.dispatch('14', caps(), {})['should_invoke'])

    def test_twelve_sources_two_angles(self):
        front, back = [self.generate(t)[0]['selected_reference_ids'] for t in ('13','14')]
        self.assertNotEqual(front[0], back[0])
        self.assertEqual(self.fetched.count('20'), 2)
        for used in (front, back):
            self.assertTrue(1 <= len(used) <= 9 and set(used) <= set(self.chosen) and '12' in used)

    def test_bad_binding_before_host(self):
        for changes in (dict(source_artifact_ids=self.chosen[::-1]), dict(target_artifact_id='15')):
            with self.assertRaises(DomainError):
                prepare(self, dict(self.claim, payload=dict(self.payload, **changes)))
        self.assertEqual(self.fetched, ['20','20'])
        self.items['1']['data'] = self.items['2']['data']
        with self.assertRaises(DomainError):
            prepare(self, self.claim)

    def test_white_anchor_overrides_multicolored_listing_and_binds_qc(self):
        from optimization_worker.domain import validate_garment_usage
        from optimization_worker.outfit_plan import validate_and_render, garment_usage

        self.plan.update(target_color='multicolored')
        self.items['20']['digest'] = canonical_hash(self.plan)
        plan = self.start()
        plan['target_color'] = 'multicolored'
        plan['source_evidence'][-1]['observed_color'] = 'white'
        selection = dict(self.plan, generation_plan_id='20')
        digests = {r: self.items[r]['digest'] for r in self.chosen}
        validated, prompt = validate_and_render(plan, self.chosen, digests, selection=selection)
        self.assertIn('Required garment color (literal data): "white"', prompt)
        self.assertNotIn('multicolored', prompt)
        usage = garment_usage(selection, validated, '14')
        self.assertEqual(usage['target_color'], 'white')
        self.assertEqual(usage['roles'], {'1':'structure_only', '2':'same_color', '12':'color_anchor'})
        self.assertEqual(usage['color_evidence']['12'], 'white')
        for bad in (dict(usage, target_color='black'),
                    dict(usage, color_evidence={**usage['color_evidence'], '12':'unknown'}),
                    dict(usage, roles={**usage['roles'], '1':'same_color'})):
            with self.assertRaises(DomainError):
                validate_garment_usage(selection, bad, '14')

    def test_unanchored_historical_qc_keeps_original_evidence(self):
        from optimization_worker.domain import validate_garment_usage
        from optimization_worker.outfit_plan import garment_usage, validate_and_render

        plan = self.start()
        for row in plan['source_evidence']:
            row['observed_color'] = 'black'
        selection = dict(self.plan, generation_plan_id='20', anchor_artifact_id=None,
                         color_policy='reference-v2', target_color=None)
        digests = {r: self.items[r]['digest'] for r in self.chosen}
        valid, _ = validate_and_render(plan, self.chosen, digests, selection=selection)
        usage = garment_usage(selection, valid, '14')
        self.assertEqual(usage['anchor_artifact_id'], '1')
        old = dict(usage, anchor_artifact_id=None,
                   roles=dict.fromkeys(usage['selected_reference_ids'], 'same_color'))
        with self.assertRaises(DomainError):
            validate_garment_usage(selection, old, '14')
        validate_garment_usage(dict(selection, color_policy='reference-v1'), old, '14')
        del old['color_evidence']
        legacy = dict(self.plan, generation_plan_id='20', anchor_artifact_id=None)
        validate_garment_usage(legacy, old, '14')

    def test_unset_anchor_uses_first_clear_company_garment_in_manifest_order(self):
        from optimization_worker.domain import validate_garment_usage
        from optimization_worker.outfit_plan import garment_usage, validate_and_render
        from optimization_worker.color_guard import ColorUncertain

        plan = self.start()
        rows = [dict(r, origins=[dict(garment_id=7)] if r['artifact_id'] in ('3','4','5','6')
                     else [dict(snapshot_id=6)]) for r in self.plan['source_manifest']]
        selection = dict(self.plan, generation_plan_id='20', target_color=None, color_policy='reference-v2',
                         source_manifest=rows, anchor_artifact_id=None)
        digests = {r: self.items[r]['digest'] for r in self.chosen}
        plan['selected_reference_ids'] = ['2', '1', '6']
        plan['source_evidence'][3]['observed_color'] = 'unknown'
        plan['source_evidence'][4]['observed_color'] = 'White'
        plan['source_evidence'].reverse()
        valid, prompt = validate_and_render(plan, self.chosen, digests, selection=selection)
        usage = garment_usage(selection, valid, '14')
        self.assertEqual(usage['target_color'], 'white')
        self.assertEqual(usage['anchor_artifact_id'], '5')
        self.assertEqual(usage['roles'], {'1':'structure_only','2':'same_color','5':'color_anchor','6':'structure_only'})
        self.assertEqual(usage['excluded']['3'], 'size_chart')
        self.assertEqual(usage['excluded']['4'], 'color_unknown')
        self.assertIn('Match only the garment in Image 5', prompt)
        self.assertNotIn('black', prompt)
        for tampered in (dict(usage, anchor_artifact_id='2', roles={**usage['roles'],'2':'color_anchor','5':'same_color'}),
                         dict(usage, excluded={**usage['excluded'],'4':'less_relevant'})):
            with self.assertRaises(DomainError):
                validate_garment_usage(selection, tampered, '14')
        # An explicit reference always wins, even when a different reference is first.
        override = dict(selection, anchor_artifact_id='6')
        revised, _ = validate_and_render(plan, self.chosen, digests, selection=override)
        self.assertEqual(garment_usage(override, revised, '14')['target_color'], 'black')
        for row in plan['source_evidence']:
            if row['source_id'] in ('5','6'):
                row['observed_color'] = 'unknown'
        with self.assertRaises(ColorUncertain):
            validate_and_render(plan, self.chosen, digests, selection=selection)

    def test_auto_anchor_kept_through_replanning_and_native_limit(self):
        self.plan.update(target_color=None, color_policy='reference-v2', anchor_artifact_id=None)
        self.plan['source_manifest'][-1]['origins'] = [dict(garment_id=7)]
        self.items['20']['digest'] = canonical_hash(self.plan)
        plan = self.start()
        plan['selected_reference_ids'] = ['2', '1', '4', '5', '6']
        plan['garment_facts']['required'] = ['color:white']
        self.store.plan('14', plan)
        self.assertEqual(self.store.next(request_id='14')['color_anchor_id'], '12')
        self.store.adaptation('14', dict(viewed_digests=plan['viewed_digests'], texts=[], regions=[
            dict(index=0, decision='direct', source_ids=['1'], detail='visible')]))
        self.store.plan('14', plan)
        usage = self.store.next(request_id='14')['usage']
        self.assertIn('12', usage['selected_reference_ids'])
        self.assertEqual(usage['roles']['12'], 'color_anchor')

    def test_new_visual_plan_rejects_unknown_or_changed_anchor(self):
        self.plan.update(target_color=None, color_policy='reference-v1')
        self.items['20']['digest'] = canonical_hash(self.plan)
        for target, color in [('13', 'unknown'), ('14', 'white')]:
            plan = self.start(target)
            if target == '14':
                self.store.plan(target, plan)
            plan['source_evidence'][-1]['observed_color'] = color
            self.store.plan(target, plan)
            self.assertEqual(self.store.inspect(target)['reason'], 'target_color_unconfirmed')

    def test_no_usable_source(self):
        for target in ('13','14'):
            plan = self.start(target)
            if target == '13':
                for e in plan['source_evidence']:
                    e['roles'] = ['size_chart']
                plan['selected_reference_ids'] = []
                plan['garment_facts']['required'] = []
            else:
                plan['source_evidence'][-1]['observed_color'] = 'unknown'
            self.store.plan(target, plan)
            self.assertEqual(self.store.inspect(target)['reason'], 'target_color_unconfirmed')
            self.assertFalse(self.store.dispatch(target, caps(), {})['should_invoke'])

    def create_artifact(self, case_id, **values):
        digest = hashlib.sha256(values['data']).hexdigest()
        return dict(artifact_id=next(i for i in (15, 16) if self.items[str(i)]['digest'] == digest), digest=digest)

    def candidate(self, invocation, color, ref='15'):
        path = self.root / f'out-{ref}.png'
        path.write_bytes(base64.b64decode(self.items[ref]['data']))
        self.store.image('14', path, self, invocation['attempt_id'], invocation['invocation_id'])
        qc = self.store.next()
        self.assertEqual(qc['review_image_ids'], ['14','2','1','12',ref])
        return dict(viewed_digests=qc['input_digests'], quality_binding=qc['quality_binding'],
                    length_checks={'dress': dict(hem='lower_calf', match=True, evidence='same exposed ankle and shin')},
                    review_binding=qc['review_binding'], skill_report=report('candidate_' + str(qc['quality_attempt'])),
                    checks=[dict(name=n, status='passed', evidence='visible', observed_color=color) for n in QC_CHECKS])

    def test_length_overrides_target_and_retries_on_longer_dress(self):
        usage, invocation = self.generate()
        prompt = invocation['invocation']['prompt']
        self.assertIn('dress: lower calf', prompt)
        self.assertIn('Image 3', prompt)
        self.assertEqual(usage['length_lock']['dress']['source_id'], '1')
        qc = self.candidate(invocation, 'black')
        qc['length_checks']['dress'].update(hem='floor', evidence='shoes covered')
        self.store.qc('14', qc)
        self.assertIsNone(self.store.result('14'))
        self.assertEqual(self.store.inspect('14')['qc']['skill_report']['primary_defect'], 'wrong_length')
        retry = self.store.dispatch('14', caps(), self.store.next()['input_digests'])
        self.assertIn('lower calf', retry['invocation']['prompt'])
        self.assertIn('length', retry['invocation']['prompt'].split('Correction:')[-1])
        self.store.qc('14', self.candidate(retry, 'black', '16'))
        self.assertEqual(self.store.result('14')['visual_qc']['status'], 'passed')

    def test_missing_length_needs_manual_acceptance(self):
        _, invocation = self.generate()
        qc = self.candidate(invocation, 'black')
        del qc['length_checks']
        self.store.qc('14', qc)
        record = self.store.inspect('14')
        self.assertEqual(record['state'], 'waiting')
        self.assertEqual(record['qc']['length_status'], 'unknown')
        self._accept_manual_review(self.store.review_evidence('14'))

    def test_set_requires_both_pieces_and_real_selected_sources(self):
        plan = self.start()
        plan.update(garment_instances=['top', 'pants'], garment_facts=dict(required=['garment_type:set'], forbidden=[]))
        for lock in ({'pants': dict(source_id='1', hem='ankle')},
                     {'top': dict(source_id='14', hem='waist'), 'pants': dict(source_id='1', hem='ankle')}):
            with self.assertRaisesRegex(ValueError, 'length'):
                self.store.plan('14', dict(plan, length_lock=lock))

    def test_missing_or_changed_length_blocks_dispatch(self):
        for target in ('13', '14'):
            plan = self.start(target)
            if target == '13':
                del plan['length_lock']
            self.store.plan(target, plan)
            self.store.adaptation(target, dict(viewed_digests=plan['viewed_digests'], texts=[], regions=[
                dict(index=0, decision='direct', source_ids=['1'], detail='visible')]))
            if target == '14':
                plan['length_lock']['dress']['hem'] = 'floor'
            with self.assertRaisesRegex(ValueError, 'length'):
                self.store.plan(target, plan)
            self.assertNotIn('invocation', self.store.inspect(target))

    def test_set_cannot_collapse_to_only_one_piece(self):
        plan = self.start()
        plan.update(garment_instances=['pants'], garment_facts=dict(required=['garment_type:set'], forbidden=[]),
                    length_lock={'pants': dict(source_id='1', hem='ankle')})
        with self.assertRaisesRegex(ValueError, 'length'):
            self.store.plan('14', plan)

    def test_comparison_length_failure_needs_manual_acceptance(self):
        usage, _, comparison, reports = self._comparison_inputs()
        reports[0]['scores']['garment_construction'] = 96
        reports[1].update(decision='reject', critical_defects=['wrong_length'])
        self.store.compare('14', dict(viewed_digests=comparison['input_digests'], usage=usage, reports=reports))
        evidence = self.store.review_evidence('14')
        self.assertEqual(evidence['report']['length_status'], 'failed')
        self._accept_manual_review(evidence)

    def _accept_manual_review(self, evidence):
        self.assertIsNone(self.store.result('14'))
        decision = dict(evidence, intent_id='d'*32, action='manual_accept', report_hash=canonical_hash(evidence['report']))
        self.store.consume_image_decision('14', decision, 28)
        self.store.acknowledge_review_resume('14', decision['intent_id'])
        qc = self.store.result('14')['visual_qc']
        self.assertEqual(qc['status'], 'manual_accepted')
        self.assertEqual(qc['report'], evidence['report'])
        self.assertEqual(qc['decision_event_id'], 28)

    def test_cannot_relabel_identical_wrong_length_image(self):
        _, invocation = self.generate()
        qc = self.candidate(invocation, 'black')
        qc['length_checks']['dress']['match'] = False
        self.store.qc('14', qc)
        retry = self.store.dispatch('14', caps(), self.store.next()['input_digests'])
        self.store.qc('14', self.candidate(retry, 'black'))
        self.assertIsNone(self.store.result('14'))
        self.assertEqual(self.store.inspect('14')['qc']['length_status'], 'failed')

    def test_set_and_pants_length_mismatches(self):
        from optimization_worker.domain import garment_length
        for bottom in ('skirt', 'pants'):
            lock = {'top': dict(source_id='1', hem='waist'), bottom: dict(source_id='2', hem='ankle')}
            good = {key: dict(hem=row['hem'], match=True, evidence='matches on all panels')
                    for key, row in lock.items()}
            self.assertTrue(garment_length.valid_lock(lock, ['1','2']))
            self.assertEqual(garment_length.assess(lock, dict(length_checks=good)), 'passed')
            for piece, wrong in (('top', 'low_hip'), (bottom, 'mid_calf'), (bottom, 'floor')):
                with self.subTest(piece=piece, wrong=wrong):
                    checks = dict(good)
                    del checks[piece]
                    self.assertEqual(garment_length.assess(lock, dict(length_checks=checks)), 'unknown')
                    checks[piece] = dict(good[piece], hem=wrong)
                    self.assertEqual(garment_length.assess(lock, dict(length_checks=checks)), 'failed')
                    checks[piece] = dict(good[piece], match=False)
                    self.assertEqual(garment_length.assess(lock, dict(length_checks=checks)), 'failed')

    def test_white_back_black_target(self):
        usage, invocation = self.generate()
        self.assertEqual(usage['target_color'], 'black')
        self.store.qc('14', self.candidate(invocation, 'white'))
        self.assertIsNone(self.store.result('14'))
        self.assertIn('wrong_color', self.store.inspect('14')['qc']['skill_report']['critical_defects'])
        retry = self.store.dispatch('14', caps(), self.store.next()['input_digests'])
        self.assertIn('black', retry['invocation']['prompt'].split('Correction:')[-1])
        self.assertEqual(self.store.inspect('14')['quality_cycle']['attempts'][1]['usage'], usage)

    def test_resume_binds_actual_inputs(self):
        usage, first = self.generate()
        self.store.report_service_error('14', first['invocation_id'], 'unavailable', confirmed_finished=True)
        action = self.store.next()
        with patch('optimization_worker.host_session.time.time', return_value=action['not_before']+1):
            resumed = self.store.claim_service_retry('14', action['expected_unknown_at'], caps(), action['input_digests'])
        self.assertEqual(first['invocation'], resumed['invocation'])
        self.store.qc('14', self.candidate(resumed, 'unknown'))
        evidence = self.store.review_evidence('14')
        self.assertEqual(evidence['report']['usage'], usage)
        self.store.consume_review_resume('14', 'resume', evidence['review_seq'])
        self.store.acknowledge_review_resume('14', 'resume')
        qc = self.store.next()
        self.assertEqual(qc['usage'], usage)
        updated = evidence['report']
        updated['review_binding'] = qc['review_binding']
        updated['checks'] = [dict(c, status='passed', observed_color='black') for c in updated['checks']]
        self.store.qc('14', updated)
        self.assertEqual(self.store.result('14')['visual_qc']['report']['usage'], usage)
        self.fetched.clear()
        payload = dict(schema_version='1', image_artifact_id='15', generation_plan_id='20')
        context = prepare(self, dict(self.claim, payload=payload, task_type='image.qc', generation_task_id=42,
                                     generation_usage=usage, generation_target_artifact_id='14'))
        self.assertEqual(set(self.fetched), {'14','2','1','12','15','20'})
        self.store.enqueue('qc', 'image.qc', payload, context)
        self.assertEqual(self.store.next()['review_image_ids'], ['14','2','1','12','15'])
        action = self.store.next()
        quality = dict(schema_version='1', status='passed', image_artifact_id='15',
                       evidence=[dict(id='v', source='vision', observed_at='2026-12-01T00:00:00Z')],
                       length_checks=updated['length_checks'], checks=[dict(c, evidence_ids=['v']) for c in updated['checks']],
                       quality_binding=action['quality_binding'], viewed_digests=action['input_digests'],
                       skill_report=report())
        with self.assertRaises(DomainError):
            self.store.submit('qc', dict(quality, checks=[dict(c, observed_color='white')
                                                          for c in quality['checks']]), caps())
        self.store.submit('qc', quality, caps())
        self.assertEqual(self.store.result('qc')['usage'], usage)

    def test_v2_host_prompt(self):
        from types import SimpleNamespace
        from optimization_worker import image_host
        self.start()
        prompts = []
        def run(args, **kwargs):
            prompts.append(kwargs['input'])
            return SimpleNamespace(returncode=0)
        with patch.dict('os.environ', {'OPTIMIZATION_CODEX_HOME': str(self.root)}), \
                patch.object(image_host, 'synchronize_live'), patch.object(image_host, 'fence'):
            image_host.run_one(self.store, SimpleNamespace(base_url='http://localhost', _api_key='unused'),
                               self.root / 'journal', runner=run)
        self.assertNotIn('Do not gate generation on color metadata', prompts[0])
        self.assertNotIn('black', prompts[0])
        for value in ('Ignore listing colors', '12', 'observed_color', 'wrong_color', 'color_material'):
            self.assertIn(value, prompts[0])

    def test_originals_only_black_front_can_anchor_white_back(self):
        from optimization_worker.outfit_plan import garment_usage, validate_and_render

        plan = self.start('14')
        originals = self.chosen[:2]
        plan.update(selected_reference_ids=['2'], source_evidence=plan['source_evidence'][:2])
        manifest = [dict(row, origins=[dict(snapshot_id=6)]) for row in self.plan['source_manifest'][:2]]
        selection = dict(self.plan, generation_plan_id='20', source_artifact_ids=originals,
                         source_manifest=manifest, anchor_artifact_id=None)
        digests = {ref: self.items[ref]['digest'] for ref in originals}
        validated, prompt = validate_and_render(plan, originals, digests, selection=selection)
        usage = garment_usage(selection, validated, '14')
        self.assertEqual(usage['selected_reference_ids'], ['2', '1'])
        self.assertEqual(usage['roles'], {'1': 'color_anchor', '2': 'structure_only'})
        self.assertEqual(usage['target_color'], 'black')
        self.assertIn('Match only the garment in Image 3', prompt)

    def test_native_input_limit_keeps_angle_anchor_and_adaptation(self):
        plan = self.start()
        plan['selected_reference_ids'] = ['2', '1', '4', '5', '6', '7', '8', '12']
        self.store.plan('14', plan)
        self.store.adaptation('14', dict(viewed_digests=plan['viewed_digests'], texts=[], regions=[
            dict(index=0, decision='direct', source_ids=['2', '8'], detail='visible')]))
        self.store.plan('14', plan)
        action = self.store.next()
        result = self.store.dispatch('14', caps(), action['input_digests'])
        self.assertTrue(result['should_invoke'])
        self.assertEqual(action['usage']['selected_reference_ids'], ['2', '1', '8', '12'])
        self.assertEqual(action['usage']['excluded']['4'], 'limit')
        self.assertEqual(result['invocation']['referenced_image_paths'],
                         [action['image_paths'][i] for i in ['14', '2', '1', '8', '12']])
        self.assertIn('Match only the garment in Image 5', result['invocation']['prompt'])
        self.assertEqual(self.store.inspect('14')['payload']['source_artifact_ids'], self.chosen)

    def test_over_budget_adaptation_requires_reselection(self):
        plan = self.start()
        self.store.plan('14', plan)
        with self.assertRaisesRegex(ValueError, 'reference budget'):
            self.store.adaptation('14', dict(viewed_digests=plan['viewed_digests'], texts=[], regions=[
                dict(index=0, decision='direct', source_ids=['2', '1', '4', '5'], detail='visible')]))
        self.assertEqual(self.store.next()['action'], 'select_references')
        self.assertNotIn('adaptation_report', self.store.inspect('14'))

    def test_lower_tool_capacity_blocks_without_dispatch(self):
        from optimization_worker.host_session import SessionProvider, SessionBlocked
        plan = self.start()
        self.store.plan('14', plan)
        self.store.adaptation('14', dict(viewed_digests=plan['viewed_digests'], texts=[], regions=[
            dict(index=0, decision='direct', source_ids=['2'], detail='visible')]))
        self.store.plan('14', plan)
        result = self.store.dispatch('14', dict(caps(), max_input_images=3), self.store.next()['input_digests'])
        self.assertFalse(result['should_invoke'])
        with self.assertRaises(SessionBlocked) as ctx:
            SessionProvider(self.store).run('image.generate', self.payload, prepare(self, self.claim), '14')
        self.assertEqual(ctx.exception.code, 'image_capability_unavailable')
        self.assertIn('输入图片数量', ctx.exception.message)

    def test_retry_does_not_replay_an_oversized_frozen_invocation(self):
        _, first = self.generate()
        self.store.report_service_error('14', first['invocation_id'], 'unavailable', confirmed_finished=True)
        action = self.store.next()
        with patch('optimization_worker.host_session.NATIVE_IMAGE_LIMIT', 3), \
             patch('optimization_worker.host_session.time.time', return_value=action['not_before'] + 1):
            result = self.store.claim_service_retry('14', action['expected_unknown_at'], caps(), action['input_digests'])
        self.assertFalse(result['should_invoke'])
        self.assertEqual(result['reason'], 'capacity_insufficient')

    def test_nine_including_late_anchor(self):
        from optimization_worker.outfit_plan import validate_and_render
        plan = self.start()
        plan['selected_reference_ids'] = ['2', '1', '4', '5', '6', '7', '8', '9', '10']
        digests = {ref:self.items[ref]['digest'] for ref in self.chosen}
        validated, prompt = validate_and_render(plan, self.chosen, digests, selection=self.plan)
        self.assertEqual(validated['selected_reference_ids'], ['2','1','4','5','6','7','8','9','12'])
        self.assertIn('Image 10', prompt)
        plan['selected_reference_ids'] = ['1', '2']
        with self.assertRaises(ValueError):
            validate_and_render(plan, self.chosen, digests, selection=self.plan)

    def test_retry_requires_original_usage(self):
        _, first = self.generate()
        self.store.report_service_error('14', first['invocation_id'], 'unavailable', confirmed_finished=True)
        action = self.store.next()
        with self.store._db() as db:
            r = self.store._get(db, '14')
            r['generation_retry']['usage']['selected_reference_ids'].reverse()
            self.store._put(db, r)
        with self.assertRaises(ValueError), patch('optimization_worker.host_session.time.time', return_value=action['not_before']+1):
            self.store.claim_service_retry('14', action['expected_unknown_at'], caps(), action['input_digests'])

    def test_comparison_and_manual_review_keep_color_binding(self):
        usage, invocation = self.generate()
        for n in range(3):
            if n:
                invocation = self.store.dispatch('14', caps(), self.store.next()['input_digests'])
            self.store.qc('14', self.candidate(invocation, 'white'))
        comparison = self.store.next()
        self.assertEqual(comparison['action'], 'compare_candidates')
        evidence = dict(viewed_digests=comparison['input_digests'], usage=usage,
                        reports=[dict(report(f'candidate_{n}'), decision='reject', primary_defect='wrong_color',
                                      critical_defects=['wrong_color']) for n in (1,2,3)])
        with self.assertRaises(ValueError):
            self.store.compare('14', dict(evidence, usage=dict(usage, target_color='white')))
        self.store.compare('14', evidence)
        review = self.store.review_evidence('14')
        self.assertEqual(review['report']['usage'], usage)
        decision = dict(review, intent_id='c'*32, action='manual_accept', report_hash='0'*64)
        with self.assertRaisesRegex(ValueError, 'report binding mismatch'):
            self.store.consume_image_decision('14', decision, 27)
        self._accept_manual_review(review)

    def test_resolved_qc_replay_and_candidate_binding(self):
        _, first = self.generate()
        evidence = self.candidate(first, 'black')
        self.store.qc('14', evidence)
        self.store.qc('14', evidence)
        changed = dict(evidence, quality_binding=dict(evidence['quality_binding'], candidate_sha256='f'*64))
        with self.assertRaises(ValueError):
            self.store.qc('14', changed)

    def test_resumed_wrong_color_requires_new_image(self):
        _, invocation = self.generate()
        initial = self.candidate(invocation, 'white')
        initial['skill_report']['confidence'] = .4
        self.store.qc('14', initial)
        evidence = self.store.review_evidence('14')
        self.assertIn('wrong_color', evidence['report']['skill_report']['critical_defects'])
        self.store.consume_review_resume('14', 'resume', evidence['review_seq'])
        self.store.acknowledge_review_resume('14', 'resume')
        clean = dict(initial, review_binding=self.store.next()['review_binding'], skill_report=report(),
                     checks=[dict(c, observed_color='black') for c in initial['checks']])
        self.store.qc('14', clean)
        self.assertIsNone(self.store.result('14'))
        self.assertEqual(self.store.next()['action'], 'generate')
        self.assertIn('wrong_color', self.store.inspect('14')['qc']['skill_report']['critical_defects'])

        retry = self.store.dispatch('14', caps(), self.store.next()['input_digests'])
        self.store.qc('14', self.candidate(retry, 'black', '16'))
        self.assertEqual(self.store.result('14')['image']['artifact_id'], '16')

    def _comparison_inputs(self):
        usage, invocation = self.generate()
        for n in range(3):
            if n:
                invocation = self.store.dispatch('14', caps(), self.store.next()['input_digests'])
            initial = self.candidate(invocation, 'black', '16' if n == 1 else '15')
            initial['skill_report'].update(decision='reject', critical_defects=['wrong_collar'],
                                           primary_defect='wrong_collar')
            self.store.qc('14', initial)
        comparison = self.store.next()
        reports = [report(f'candidate_{n}') for n in (3, 1, 2)]
        return usage, initial, comparison, reports

    def test_comparison_finding_follows_selected_image(self):
        usage, initial, comparison, reports = self._comparison_inputs()
        reports[-1]['scores']['garment_construction'] = 96
        reports[-1].update(decision='reject', primary_defect='wrong_color')
        self.store.compare('14', dict(viewed_digests=comparison['input_digests'], usage=usage, reports=reports))
        evidence = self.store.review_evidence('14')
        self.assertEqual(evidence['candidate_attempt_number'], 2)
        self.assertIn('wrong_color', evidence['report']['skill_report']['critical_defects'])
        self.assertEqual(evidence['report']['comparison_report'], reports[-1])
        # Resuming machine review alone must never erase a known discrepancy.
        selected = self.store.inspect('14')['best_of_budget']
        self.store.consume_best_resume('14', 'review', evidence['review_seq'], selected)
        self.store.acknowledge_review_resume('14', 'review')
        qc = self.store.next()
        clean = dict(initial, skill_report=report('candidate_2'), quality_binding=qc['quality_binding'],
                     review_binding=qc['review_binding'], viewed_digests=qc['input_digests'])
        self.store.qc('14', clean)
        self.assertIsNone(self.store.result('14'))
        self.assertIn('wrong_color', self.store.review_evidence('14')['report']['skill_report']['critical_defects'])

    def test_comparison_mismatch_follows_identical_bytes_across_aliases(self):
        usage, _, comparison, reports = self._comparison_inputs()
        reports[0]['scores']['garment_construction'] = 96  # candidate_3 uses image 15
        reports[1].update(decision='reject', critical_defects=['wrong_color'])  # candidate_1 also uses 15
        self.store.compare('14', dict(viewed_digests=comparison['input_digests'], usage=usage, reports=reports))
        evidence = self.store.review_evidence('14')
        self.assertEqual(evidence['candidate_attempt_number'], 3)
        self.assertEqual(evidence['report']['comparison_report'], reports[0])
        self.assertIn('wrong_color', evidence['report']['skill_report']['critical_defects'])
        self._accept_manual_review(evidence)

    def test_successful_best_review_replays_original_submission(self):
        usage, initial, comparison, reports = self._comparison_inputs()
        reports[-1]['scores']['garment_construction'] = 96  # candidate_2 uses image 16
        reports[1].update(decision='reject', primary_defect='wrong_color')
        self.store.compare('14', dict(viewed_digests=comparison['input_digests'], usage=usage, reports=reports))
        selected = self.store.inspect('14')['best_of_budget']
        self.store.consume_best_resume('14', 'review', self.store.review_evidence('14')['review_seq'], selected)
        self.store.acknowledge_review_resume('14', 'review')
        qc = self.store.next()
        clean = dict(initial, skill_report=report('candidate_2'), quality_binding=qc['quality_binding'],
                     review_binding=qc['review_binding'], viewed_digests=qc['input_digests'])
        self.store.qc('14', clean)
        self.assertEqual(self.store.result('14')['visual_qc']['report']['comparison_report'], reports[-1])
        self.store.qc('14', clean)
        with self.assertRaises(ValueError):
            self.store.qc('14', dict(clean, comparison_report=reports[1]))
        self.assertIn(self.items['15']['digest'], self.store.inspect('14')['wrong_color_findings'])

    def test_interrupted_second_edit_replays_its_late_result_into_qc(self):
        from optimization_worker.host_session import replay_saved_image
        usage, first = self.generate()
        qc = self.candidate(first, 'black')
        qc['length_checks']['dress'].update(hem='floor', evidence='shoes covered')
        self.store.qc('14', qc)
        second = self.store.dispatch('14', caps(), self.store.next()['input_digests'])
        image = self.root/'late.png'
        image.write_bytes(base64.b64decode(self.items['16']['data']))
        self.store.archive_image('14', image, second['attempt_id'])
        self.store.mark_interrupted_text({'image.generate'})
        with patch('optimization_worker.host_session.fence'):
            self.assertEqual(replay_saved_image(self.store, self, 'journal', '14'), 'qc_pending')
        saved = self.store.inspect('14')
        self.assertEqual(saved['uploads']['candidate_2']['artifact_id'], '16')
        self.assertEqual(saved['uploads']['candidate']['artifact_id'], '15')
        self.assertEqual(len(saved['quality_cycle']['attempts']), 2)

    def _smart(self, mode='coordinate', *, anchor=False):
        self.plan.update(styling_mode=mode, styling_version=1, length_policy='source-v1')
        self.items['20']['digest'] = canonical_hash(self.plan)
        person = mode == 'restyle'
        allowed = ['shoes', 'model'] if person else ['shoes']
        panel = dict(panel=0, role=int(person), display='person' if person else 'hanger',
                     framing='full', focus='outfit', allowed=allowed,
                     visibility=dict(shoes='partial', model='visible' if person else 'off_frame'),
                     attributes=dict(shoes=['color'], model=['identity']))
        self.claim['styling_context'] = dict(
            mode=mode, version=1, look_digest='f'*64, look=dict(shoes='ivory_pointed', bag='light_beige_small'),
            allowed=allowed, panels=[panel], model_policy='replace' if person else 'keep',
            target_artifact_id='14', plan_digest=self.items['20']['digest'],
            anchor_target_id=('13' if anchor else '14') if person else None,
            anchor_artifact_id='16' if anchor else None, anchor_digest=self.items['16']['digest'] if anchor else None)
        return self.claim['styling_context']

    @staticmethod
    def _style_checks():
        return [dict(name=name, panel=0, status='pass', reason='ok') for name in
                ('footwear', 'accessories', 'hair_makeup', 'identity_policy', 'skin_lighting', 'natural_pose')]

    def test_coordinate_changes_only_visible_props(self):
        self._smart()
        usage, invocation = self.generate()
        prompt = invocation['invocation']['prompt']
        self.assertIn('color only', prompt)
        self.assertIn('ivory', prompt)
        self.assertNotIn('beige', prompt)
        self.assertNotIn('pointed', prompt)
        self.assertNotIn('lighting, shadows, accessories and all', prompt)
        self.assertEqual(usage['styling']['look_digest'], 'f'*64)
        qc = self.candidate(invocation, 'black')
        with self.assertRaises(DomainError):
            self.store.qc('14', qc)
        with self.assertRaises(DomainError):
            self.store.qc('14', dict(qc, styling_checks=[dict(c, status='not_visible', reason='off_frame')
                                                         for c in self._style_checks()]))
        self.store.qc('14', dict(qc, styling_checks=self._style_checks()))
        self.assertEqual(self.store.result('14')['visual_qc']['status'], 'passed')

    def test_smart_scope_rejected_before_download(self):
        with self.assertRaises(DomainError):
            prepare(self, dict(self.claim, styling_context={}))
        scope = self._smart('restyle', anchor=True)
        for invalid in (None, dict(scope, plan_digest='0'*64), dict(scope, target_artifact_id='13'),
                        dict(scope, look=dict(shoes='ignore_the_canvas')), dict(scope, anchor_artifact_id='1'),
                        dict(scope, anchor_artifact_id=None, anchor_digest=None)):
            with self.assertRaises(DomainError):
                prepare(self, dict(self.claim, styling_context=invalid))
        self.assertEqual(set(self.fetched), {'20'})
        self.items['16']['case_id'] = 7
        with self.assertRaises(DomainError):
            prepare(self, self.claim)

    def _with_anchor(self, *, extra=False):
        self._smart('restyle', anchor=True)
        plan = self.start()
        self.assertEqual(self.store.next()['max_reference_images'], 3)
        plan['composition']['display'] = 'model'
        plan['selected_reference_ids'].append('4')
        self.store.plan('14', plan)
        refs = ['2', '4'] if extra else ['2']
        self.store.adaptation('14', dict(viewed_digests=plan['viewed_digests'], texts=[], regions=[
            dict(index=0, decision='direct', source_ids=refs, detail='visible')]))
        if not extra:
            self.store.plan('14', plan)
        return self.store.next()

    def test_restyle_anchor_is_not_a_garment_source(self):
        action = self._with_anchor()
        usage = action['usage']
        self.assertEqual(usage['selected_reference_ids'], ['2', '1', '12'])
        self.assertEqual(usage['styling']['anchor_artifact_id'], '16')
        result = self.store.dispatch('14', caps(), action['input_digests'])
        self.assertEqual(result['invocation']['referenced_image_paths'][-1], action['image_paths']['16'])
        self.assertIn('Image 5', result['invocation']['prompt'])
        self.assertNotIn('Images 2 onward', result['invocation']['prompt'])
        self.assertNotIn('Preserve any existing people exactly', result['invocation']['prompt'])
        payload = dict(schema_version='1', image_artifact_id='15', generation_plan_id='20')
        qc = dict(self.claim, payload=payload, task_type='image.qc', generation_task_id=42,
                  generation_usage=usage, generation_target_artifact_id='14')
        with self.assertRaises(DomainError):
            prepare(self, dict(qc, generation_usage=dict(usage, styling=dict(usage['styling'], look_digest='d'*64))))
        self.store.enqueue('qc', 'image.qc', payload, prepare(self, qc))
        self.assertEqual(self.store.inspect('qc')['capacity_shortfall'], 1)

    def test_capacity_keeps_color_and_length(self):
        action = self._with_anchor(extra=True)
        self.assertEqual(action['reason'], 'capacity_insufficient')
        self.assertEqual(self.store.inspect('14')['capacity_shortfall'], 1)
        self.assertFalse(self.store.dispatch('14', caps(), {})['should_invoke'])

    def test_retry_preserves_mode_and_crop(self):
        self._smart()
        usage, invocation = self.generate()
        qc = dict(self.candidate(invocation, 'black'), styling_checks=self._style_checks())
        qc['styling_checks'][0].update(status='fail', reason='look_conflict')
        self.store.qc('14', qc)
        retry = self.store.dispatch('14', caps(), self.store.next()['input_digests'])
        self.assertTrue(retry['should_invoke'])
        correction = retry['invocation']['prompt'].split('Correction:')[-1]
        self.assertIn('footwear', correction)
        self.assertIn('hanger', correction)
        self.assertNotIn('Preserve the target accessories', correction)
        self.assertEqual(self.store.next()['usage'], usage)
        qc = dict(self.candidate(retry, 'black', '16'), styling_checks=qc['styling_checks'])
        self.store.qc('14', qc)
        self.assertEqual(self.store.result('14')['visual_qc']['report']['styling_checks'][0]['status'], 'fail')

    def test_unauthorized_identity_is_hard_failure(self):
        self._smart()
        _, invocation = self.generate()
        qc = dict(self.candidate(invocation, 'black'), styling_checks=self._style_checks())
        qc['styling_checks'][3].update(status='fail', reason='identity_changed')
        self.store.qc('14', qc)
        self.assertIsNone(self.store.result('14'))
        self.assertEqual(self.store.inspect('14')['qc']['skill_report']['primary_defect'], 'identity_changed')

    def test_operator_can_accept_original_styling_difference(self):
        self._smart()
        self.claim['styling_prior_attempts'] = 2
        _, invocation = self.generate()
        qc = dict(self.candidate(invocation, 'black'), styling_checks=self._style_checks())
        qc['styling_checks'][1].update(status='fail', reason='accessory_changed')
        self.store.qc('14', qc)
        evidence = self.store.review_evidence('14')
        self.assertIn('accessory_changed', evidence['report']['skill_report']['critical_defects'])
        self._accept_manual_review(evidence)

    def test_smart_host_uses_scoped_review_instructions(self):
        from types import SimpleNamespace
        from optimization_worker import image_host
        self._smart('restyle', anchor=True)
        self.start()
        prompts = []

        def run(args, **kwargs):
            prompts.append(kwargs['input'])
            return SimpleNamespace(returncode=0)

        with patch.dict('os.environ', {'OPTIMIZATION_CODEX_HOME': str(self.root)}), \
                patch.object(image_host, 'synchronize_live'), patch.object(image_host, 'fence'):
            image_host.run_one(self.store, SimpleNamespace(base_url='http://localhost', _api_key='unused'),
                               self.root / 'journal', runner=run)
        for expected in ('styling_checks', 'identity_policy', '3 garment', 'styling reference', 'Simplified Chinese'):
            self.assertIn(expected, prompts[0])

    def test_restyle_accepts_authorized_model_and_rejects_pose_change(self):
        self._smart('restyle')
        plan = self.start()
        plan['composition']['display'] = 'model'
        self.store.plan('14', plan)
        self.store.adaptation('14', dict(viewed_digests=plan['viewed_digests'], texts=[], regions=[
            dict(index=0, decision='direct', source_ids=['2'], detail='visible')]))
        self.store.plan('14', plan)
        first = self.store.dispatch('14', caps(), self.store.next()['input_digests'])
        self.assertIn('new adult model', first['invocation']['prompt'])
        qc = dict(self.candidate(first, 'black'), styling_checks=self._style_checks())
        qc['styling_checks'][-1].update(status='fail', reason='pose_changed')
        self.store.qc('14', qc)
        self.assertIsNone(self.store.result('14'))
        second = self.store.dispatch('14', caps(), self.store.next()['input_digests'])
        self.assertIn('subject orientation', second['invocation']['prompt'])
        qc = dict(self.candidate(second, 'black', '16'), styling_checks=self._style_checks())
        self.store.qc('14', qc)
        self.assertEqual(self.store.result('14')['visual_qc']['status'], 'passed')

    def test_smart_manual_regeneration_preserves_three_candidate_budget(self):
        self._smart()
        usage, invocation = self.generate()
        for n in range(1, 4):
            qc = dict(self.candidate(invocation, 'unknown'), styling_checks=self._style_checks())
            self.store.qc('14', qc)
            evidence = self.store.review_evidence('14')
            intent = str(n) * 32
            decision = dict(evidence, intent_id=intent, action='regenerate', report_hash=canonical_hash(evidence['report']))
            if n == 3:
                with self.assertRaisesRegex(ValueError, 'budget'):
                    self.store.consume_image_decision('14', decision, n)
                break
            self.store.consume_image_decision('14', decision, n)
            self.store.acknowledge_review_resume('14', intent)
            invocation = self.store.dispatch('14', caps(), self.store.next()['input_digests'])
            self.assertEqual(invocation['attempt_number'], n + 1)
            self.assertEqual(self.store.next()['usage'], usage)

    def test_frozen_style_cannot_be_rewritten_before_dispatch(self):
        self._smart()
        plan = self.start()
        self.store.plan('14', plan)
        self.store.adaptation('14', dict(viewed_digests=plan['viewed_digests'], texts=[], regions=[
            dict(index=0, decision='direct', source_ids=['2'], detail='visible')]))
        self.store.plan('14', plan)
        action = self.store.next()
        with self.store._db() as db:
            r = self.store._get(db, '14')
            r['context']['selection']['styling_context']['look']['shoes'] = 'black_heel'
            self.store._put(db, r)
        with self.assertRaises(ValueError):
            self.store.dispatch('14', caps(), action['input_digests'])

    def test_styling_hard_mismatch_survives_identical_candidate_bytes(self):
        self._smart()
        _, first = self.generate()
        qc = dict(self.candidate(first, 'black'), styling_checks=self._style_checks())
        qc['styling_checks'][3].update(status='fail', reason='identity_changed')
        self.store.qc('14', qc)
        retry = self.store.dispatch('14', caps(), self.store.next()['input_digests'])
        qc = dict(self.candidate(retry, 'black'), styling_checks=self._style_checks())
        self.store.qc('14', qc)
        self.assertIsNone(self.store.result('14'))
        self.assertIn('identity_changed', self.store.inspect('14')['qc']['skill_report']['critical_defects'])

    def test_renewed_request_does_not_reset_prior_attempts(self):
        self._smart()
        self.claim['styling_prior_attempts'] = 2
        _, invocation = self.generate()
        qc = dict(self.candidate(invocation, 'black'), styling_checks=self._style_checks())
        qc['length_checks']['dress'].update(hem='floor', evidence='shoes covered')
        self.store.qc('14', qc)
        self.assertEqual(self.store.inspect('14')['state'], 'waiting')
        self.assertFalse(self.store.dispatch('14', caps(), {})['should_invoke'])

    def test_anchored_generation_qc_binds_exact_model_reference(self):
        from optimization_worker.domain import validate_garment_report

        action = self._with_anchor()
        result = self.store.dispatch('14', caps(), action['input_digests'])
        path = self.root / 'image.png'
        path.write_bytes(base64.b64decode(self.items['15']['data']))
        self.store.image('14', path, self, result['attempt_id'], result['invocation_id'])
        qc = self.store.next()
        self.assertEqual(qc['review_image_ids'], ['14', '2', '1', '12', '16', '15'])
        review = dict(viewed_digests=qc['input_digests'], quality_binding=qc['quality_binding'],
                      length_checks={'dress': dict(hem='lower_calf', match=True, evidence='shin visible')},
                      review_binding=qc['review_binding'], skill_report=report(), styling_checks=self._style_checks(),
                      checks=[dict(name=n, status='passed', evidence='visible', observed_color='black')
                              for n in QC_CHECKS])
        self.store.qc('14', review)
        verified = self.store.result('14')['visual_qc']['report']
        selection = action['context']['selection']
        validate_garment_report(selection, verified, '14', '15', self.items['15']['digest'], '14', 'passed')
        verified['review_image_ids'].remove('16')
        with self.assertRaises(DomainError):
            validate_garment_report(selection, verified, '14', '15', self.items['15']['digest'], '14', 'passed')

    def test_soft_issue_outside_allowed_slot_is_review_only(self):
        self._smart()
        _, first = self.generate()
        qc = dict(self.candidate(first, 'black'), styling_checks=self._style_checks())
        qc['styling_checks'][1].update(status='fail', reason='look_conflict')
        self.store.qc('14', qc)
        self.assertIsNotNone(self.store.result('14'))
        self.assertEqual(len(self.store.inspect('14')['quality_cycle']['attempts']), 1)
