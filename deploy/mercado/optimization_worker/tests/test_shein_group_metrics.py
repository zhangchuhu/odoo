import unittest
from test_shein_four_groups import v5case
from optimization_worker.search_term_metrics import group_progress


class Metrics(unittest.TestCase):
    def test_attribution(self):
        selection=v5case(self,style='').seal()
        ledger=dict(sorts={0:1,1:1},started={0,1},complete={0,1},finished=True,
                    exposures=[('12',0,False),('12',1,True),('12',1,True)],
                    passed={'12'},selected={'12'},imported={'12'})
        rows=group_progress(selection,ledger)
        self.assertEqual([r['new_items'] for r in rows],[1,0,None,None])
        self.assertEqual([r['imported'] for r in rows],[0,1,None,None])
        self.assertEqual(rows[2]['reason'],'missing_style')
        self.assertEqual(rows[3]['status'],'not_run')
        self.assertEqual(rows[3]['reason'],'early_stop')

    def test_wrong_index(self):
        with self.assertRaises(ValueError):
            group_progress(v5case(self).seal(),dict(exposures=[('13',4,True)]))

    def test_three_sorts_report_one_completed_page_per_query(self):
        from optimization_worker.search_term_metrics import sync_ranked_pages
        progress=dict(card_v3=dict(completed_pages=[0,0,0]),search_groups_v5=dict(rows=[
            dict(query_index=0,status='completed',passed=3),dict(query_index=1,status='active',passed=0),
            dict(query_index=None,status='not_generated',passed=None),dict(query_index=2,status='not_run',passed=None)]))
        sync_ranked_pages(progress)
        self.assertEqual(progress['card_v3']['completed_pages'],[1,0,0])
        self.assertEqual(progress['card_v3']['selected_per_query'],[3,0,None])
        self.assertEqual(progress['queries'],1)
