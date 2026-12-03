import base64
import hashlib
import io
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image
from optimization_worker.collector_cli import collector_id
from optimization_worker.direct_search import run_search
from optimization_worker.domain import canonical_hash
from optimization_worker.host_session import SessionStore
from optimization_worker.research_return_bridge import build_bridge


class DirectCollectionSubmitTests(unittest.TestCase):
    def test_submit_staged_uses_durable_search_with_no_window_or_extension_checkpoint(self):
        request='9c821c88-3ce7-40fd-ae58-cecf5055ea90'
        config=dict(platform='shein-us',strategy='shein-home-v1',min_sold=500,min_reviews=2,
                    min_rating=4.1,result_limit=5,initial_query_count=3,max_expansion_queries=6,
                    max_pages_per_query=1,sales_known_target=30,top_per_query=30,visual_limit=15)
        terms=['dress','gown','skirt']
        plan=dict(platform='shein-us',strategy='shein-home-v1',queries=terms,result_limit=5,design_profile={})
        binding=dict(company_id=1,snapshot_id=2,input_hash='hash',request_id=request,case_id=1,plan=plan,
                     collector_id=collector_id(request),protocol_version=7,collection_config=config)
        binding['digest']=canonical_hash(binding)
        claim=dict(company_id=1,snapshot_id=2,input_hash='hash',lease_epoch=1,id=3,payload={},task_type='research.bestseller')
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            store=SessionStore(folder/'host','test')
            context={'artifacts':{},'snapshot':{'case_id':1,'payload':{'collection_mode':'shein-codex-v1','collection_config':config}}}
            store.enqueue(request,'research.bestseller',{},context)
            with store._db() as db:
                row=store._get(db,request)
                row.update(state='prepared',collector_plan=binding)
                store._put(db,row)
            ledger=folder/'ledger'
            buf=io.BytesIO()
            Image.new('RGB',(120,120)).save(buf,'JPEG')
            with closing(sqlite3.connect(ledger)) as db:
                def run(data=None):
                    return run_search(db,(request,binding['digest'],1),terms,config,data,lambda:True,lambda raw:Path(store._file(raw)).name)
                step=run()
                for term in terms:
                    observation=dict(operation_id=step['operation_id'],page_url='https://us.shein.com/pdsearch/'+term+'/',
                                     search_query=term,observations=[],no_results=True)
                    step=run((step['operation_id'],observation,buf.getvalue()))
                self.assertEqual(step['stage'],'detail')
            client=Mock(research_ledger_enabled=False)
            def upload(client,claim,request,kind,key,case_id,raw,mime):
                digest=hashlib.sha256(raw).hexdigest()
                client.artifact.return_value=dict(case_id=1,company_id=1,mime_type=mime,digest=digest,data=base64.b64encode(raw))
                return dict(artifact_id=12,digest=digest)
            with patch('optimization_worker.host_session.fence'), patch('optimization_worker.host_session.worker_records',
                    return_value=[dict(request_id=request,claim=claim)]), patch('optimization_worker.collector_cli.validate_source'), patch(
                    'optimization_worker.collector_cli.validate_bound_profile'), patch('optimization_worker.research_upload.upload',side_effect=upload):
                bridge=build_bridge(request,client,store,'journal',ledger_path_override=ledger)
                self.addCleanup(bridge.close)
                result=bridge.call(request,'submit_staged',dict(observed_at=datetime.now(timezone.utc).isoformat()))
                self.assertTrue(result['accepted'])
            row=store.inspect(request)
            self.assertEqual(row['collector_artifact_id'],'12')
            self.assertEqual(len(row['collector_evidence']['v3_observations']['pages']),3)
