import unittest
from optimization_worker import frozen_gallery as fg


class SealTest(unittest.TestCase):
    def test_first_final_ranking_wins(self):
        self.assertEqual(fg.history_source('first',['first'], 'second'),'first')
        self.assertEqual(fg.history_source(None,['first','first'], 'second'),'first')

    def test_conflicting_history_fails_closed(self):
        with self.assertRaises(ValueError):
            fg.history_source('first',['other'],'first')

    def test_same_ids_different_scores_blocked(self):
        a = dict(order=[1,2],decisions=[80,70])
        b = dict(a,decisions=[81,70])
        self.assertNotEqual(fg.fingerprint(a,{}),fg.fingerprint(b,{}))
        self.assertNotEqual(fg.fingerprint(a,{'design':1}),fg.fingerprint(a,{'design':2}))

    def test_unfinished_pool_not_frozen(self):
        self.assertFalse(fg.ready(dict(collector_pending=dict(homepage_round={'final':False}))))

    def test_completed_prefix_and_skip_survive(self):
        for platform in ('shein-us','mercado-libre-mx'):
            ids = [platform+':'+i for i in 'abcd']
            manifest = dict(k=3,platform=platform,order=[[0]*5+[i] for i in 'abcd'])
            history = [('candidate_import',dict(identity=i)) for i in ids[:2]]
            history.extend(('homepage_failure',dict(identity=ids[2],attempt_id=i)) for i in ('x','y'))
            self.assertEqual(fg.replay(manifest,history)['next'],ids[3])
            with self.assertRaises(ValueError):
                fg.replay(manifest,history+[history[-1]])
            manifest['order'][1],manifest['order'][3]=manifest['order'][3],manifest['order'][1]
            with self.assertRaises(ValueError):
                fg.replay(manifest,history)

    def test_expired_owner_cannot_submit(self):
        with self.assertRaises(ValueError):
            fg.check_scope(dict(company_id=1,id=2,snapshot_id=3,input_hash='a',lease_epoch=5),
                           dict(company=1,task=2,snapshot=3,input_hash='a',source_epoch=5))

    def test_budget_not_reset(self):
        state = fg.inherited_budget([dict(elapsed=1700),dict(elapsed=8395,extension=1800)],1800)
        self.assertEqual(state,dict(elapsed=8395,extension=1800))
        self.assertEqual(fg.inherited_budget([state],1800,300),dict(elapsed=8395,extension=6895))

    def test_wrong_variant_or_order_rejected(self):
        for platform in ('shein-us','mercado-libre-mx'):
            with self.assertRaises(ValueError):
                fg.check_photos(platform+':1',dict(images=['a','b'],variant='blue',
                    gallery_evidence={'variant':'red'}),[dict(source='b',order=0)])

    def test_replay_after_server_commit(self):
        for phase in ('prepared','authorized'):
            self.assertEqual(fg.next_phase(dict(key='a',phase=phase),'a'),'authorized')
        with self.assertRaises(ValueError):
            fg.next_phase(dict(key='a',phase='authorized'),'b')

    def test_restore_does_not_search_or_rescore(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock,patch
        from optimization_worker.host_session import SessionStore
        from optimization_worker.domain import canonical_hash, homepage_selection as hp
        from optimization_worker.research_return_bridge import next_gallery_step
        for platform in ('shein-us','mercado-libre-mx'):
            with self.subTest(platform=platform), TemporaryDirectory() as tmp:
                store=SessionStore(Path(tmp)/'host.sqlite','test')
                old='1'*8+'-1111-1111-1111-'+'1'*12
                new='2'*8+'-2222-2222-2222-'+'2'*12
                policy=dict(version=hp.VERSION,proof_version=2)
                snap=dict(payload=dict(collection_mode='card-only-v1',homepage_selection=policy))
                manifest=dict(policy,order=[[0]*5+['1']],k=1)
                data=dict(v3_observations=dict(ranking_manifest=manifest))
                source='odoo-artifact:1:sha256:'+canonical_hash(data)
                result=dict(evidence=[dict(source=source)],ranking_manifest=manifest,
                            candidates=[dict(platform=platform,item_id='1',url='link')])
                pending=dict(artifact_id='1',digest=canonical_hash(data),data=data,result=result,
                             ledger_v1=True,candidate_import_v1=True,homepage_round=dict(final=True))
                binding=dict(plan={},request_id=old,collector_id='x',ranked_policy=policy)
                binding['digest']=canonical_hash(binding)
                with store._db() as db:
                    store._put(db,dict(request_id=old,context=dict(snapshot=snap),retired=True,
                                       collector_plan=binding,collector_evidence=data,collector_pending=pending))
                    store._put(db,dict(request_id=new,context=dict(snapshot=snap),state='prepared'))
                client=Mock(spec=['ranked_checkpoint','ranked_handoff'])
                cp=dict(fg.describe(store.inspect(old)),state='frozen',source_request=old,source_epoch=2,
                        company=1,task=2,snapshot=3,input_hash='x',confirmed=[],failures={},skips=[],next=platform+':1')
                client.ranked_checkpoint.return_value=cp
                seen=set()
                def handoff(c,r,payload):
                    key=canonical_hash([r,c['lease_epoch'],payload])
                    seen.add(key)
                    if client.ranked_handoff.call_count==1:
                        raise TimeoutError()
                    return dict(key=key,request_id=r)
                client.ranked_handoff.side_effect=handoff
                claim=dict(id=2,company_id=1,snapshot_id=3,input_hash='x',lease_epoch=6)
                runs=[dict(claim=dict(claim,lease_epoch=2),request_id=old,done=True)]
                with patch('optimization_worker.collector_cli.validate_source'),patch(
                        'optimization_worker.collector_cli.validate_bound_profile'),patch.object(fg,'_install_pool'):
                    self.assertEqual(fg.resolve_frozen_gallery(store,runs,client,claim,new),'pending')
                    self.assertEqual(fg.resolve_frozen_gallery(store,runs,client,claim,new),'restored')
                    self.assertEqual(fg.resolve_frozen_gallery(store,runs,client,claim,new),'restored')
                self.assertEqual(len(seen),1)
                self.assertEqual(next_gallery_step(store.inspect(new))['identity'],platform+':1')
                self.assertTrue(store.inspect(old)['retired'])
