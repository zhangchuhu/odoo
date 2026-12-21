from odoo.tests import TransactionCase, tagged
from odoo.exceptions import ValidationError
from ..domain.operator_progress import public_progress


@tagged('post_install','-at_install')
class SheinGroups(TransactionCase):
    def test_verified_receipts_and_indices(self):
        payload = dict(site_id='SHEIN_US',search_group_schema=5,collection_mode='card-only-v1',
                       collection_config=dict(platform='shein-us',strategy='shein-home-v1',
                                              full_homepage=True,homepage_rounds=True,result_limit=5))
        batch=self.env['meli.optimization.batch'].create({'name':'Group progress'})
        case=self.env['meli.optimization.case'].create({'name':'Group progress','batch_id':batch.id})
        snap=self.env['meli.optimization.snapshot'].create({'case_id':case.id,'payload':payload})
        task=self.env['meli.optimization.task'].create(dict(case_id=case.id,snapshot_id=snap.id,
            task_type='product.facts',payload=dict(schema_version='1',product_snapshot_id=str(snap.id))))
        task._set({'task_type':'research.bestseller'})
        task.prepare_scoped_research()
        user=self.env['res.users'].create(dict(name='V5',login='progress-v5',company_id=self.env.company.id,
            company_ids=[(6,0,self.env.company.ids)],group_ids=[(6,0,[self.env.ref('meli_optimization.group_research_worker').id])]))
        worker=task.with_user(user)
        claim=worker.claim(['research.bestseller'])
        args=(claim['lease_token'],claim['lease_epoch'])
        worker.checkpoint(*args,'initial',dict(request_id='v5-request',state='unknown'))
        terms=[dict(text='lace maxi dress',source='image_fallback'),dict(text='dress women',source='category_anchor')]
        rows=[dict(group=g,text=None,reason='missing_style' if g=='expand' else 'insufficient_features',
                   score=None,status='not_generated',query_index=None,sorts=None,new_items=None,
                   selected=None,passed=None,imported=None) for g in ('exact','similar','expand','fallback')]
        rows[1].update(text=terms[0]['text'],reason=None,score=70,status='completed',query_index=0,sorts=1,new_items=2,passed=1)
        rows[3].update(text=terms[1]['text'],reason=None,status='not_run',query_index=1)
        groups=dict(version=5,digest='a'*64,rows=rows,owners={'shein-us:123':0})
        card=dict(known_products=2,completed_pages=[1,0],selected_per_query=[1,None],threshold_met=1,
            supplemental=0,excluded=1,visual_required=1,visual_done=1,visual_threshold_passed=1,
            visual_supplemental_passed=0,reviews_met=1,reviews_below=0,reviews_unknown=1)
        p=dict(stage='visual',queries=1,reviewed=1,qualified=1,target=5,card_v3=card,
               strategy='shein-home-v1',end_reason=None,search_terms=terms,search_groups_v5=groups)
        worker.research_progress(*args,'v5-request',p)
        public=public_progress(task.research_operator_progress,{'shein-us:123':None})
        self.assertNotIn('owners', public['search_groups_v5'])
        self.assertEqual(public['search_groups_v5']['rows'][1]['imported'],1)
        self.assertNotIn('owners',str(task.status_detail))
        for change in (dict(query_index=1),dict(score=True),dict(score=102),dict(private=1),dict(new_items=-1)):
            bad=dict(groups,rows=[rows[0],dict(rows[1],**change),*rows[2:]])
            with self.assertRaises(ValidationError):
                worker.research_progress(*args,'v5-request',dict(p,search_groups_v5=bad))
