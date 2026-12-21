import json
import sqlite3
import unittest

from optimization_worker.card_sales_v3_checkpoints import initialize
from optimization_worker.card_sales_v3_pipeline import initialize_pipeline
from optimization_worker.search_term_metrics import (
    blind_samples, recommend_order, sample_ids, term_report, summarize_labels,
)


class TermReportTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        initialize(self.db)
        initialize_pipeline(self.db)
        self.key = ('req', 'hash', 2)
        self.config = dict(platform='shein-us', min_sold=100, homepage_rounds=True)
        self.selection = dict(profile=dict(category_code='dress'), search_tiers=[
            dict(text=q, audit=dict(origin='keyword', keyword_indices=[1]))
            for q in ['shirt dress', 'long dress', 'dress']])
        for i, ids in enumerate([['a', 'b'], ['b', 'c'], []]):
            self.db.execute('INSERT INTO card_v3_queries VALUES (?,?,?,?,?)',
                            (*self.key, i, self.selection['search_tiers'][i]['text']))
            if ids:
                body = [dict(product_id=pid, sales_text='600 sold') for pid in ids]
                self.db.execute('INSERT INTO card_v3_batches VALUES (?,?,?,?,?,?,?)',
                                (*self.key, i, 1, 0, json.dumps(body)))
        self.db.execute('INSERT INTO card_v3_pages VALUES (?,?,?,?,?,?)',
                        (*self.key, 0, 1, 'home_complete'))
        for i, (pid, level) in enumerate(zip('abc', ['review', 'reject', 'competitor'])):
            result = dict(level=level, matches=['structure'] if i == 0 else [],
                          unknown=['length'] if i == 0 else [])
            evidence = dict(identity=pid, candidate=dict(category='dress'), result=result)
            self.db.execute('INSERT INTO card_v3_visual VALUES (?,?,?,?,?,?)',
                            (*self.key, i, pid, json.dumps(result)))
            self.db.execute('INSERT INTO card_v3_visual_evidence VALUES (?,?,?,?,?)',
                            (*self.key, i, json.dumps(evidence)))
        self.db.execute('INSERT INTO card_v3_batches VALUES (?,?,?,?,?,?,?)',
                        ('req', 'hash', 1, 0, 1, 0, '[{"product_id":"x"}]'))

    def test_first_seen_and_unsearched(self):
        rows = term_report(self.db, self.key, self.selection, self.config, set())
        self.assertEqual([r['new'] for r in rows], [2, 1, 0])
        self.assertEqual([r['execution'] for r in rows], ['completed', 'interrupted', 'not_run'])
        self.assertIsNone(rows[-1]['actual'])
        self.assertEqual(rows[0]['structure_rate'], 0.5)
        self.assertEqual(rows[0]['numeric'], 2)
        self.assertEqual(rows[0]['unknown_counts'], {'length': 1})
        self.assertIsNone(rows[-1]['structure_rate'])
        self.assertEqual(sum(r['visual_pass'] for r in rows), 1)
        self.assertEqual(sum(r['imported'] for r in rows), 0)
        self.assertEqual(sum(r['pending_review'] for r in rows), 1)
        self.assertEqual(sum(r['reject'] for r in rows), 1)
        self.assertEqual(rows[0]['keyword_indices'], [1])

    def test_anonymous_export_does_not_reveal_term_or_arm(self):
        self.assertEqual(sample_ids(set('abc'), 2), ['c', 'b'])
        rows = term_report(self.db, self.key, self.selection, self.config, set())
        samples = blind_samples(rows, 'ref.png', {'a': '1.jpg', 'b': '2.jpg', 'c': '3.jpg'})
        self.assertEqual({s['candidate'] for s in samples}, {'1.jpg', '2.jpg'})
        self.assertEqual(set(samples[0]), {'sample', 'reference', 'candidate', 'label'})
        with self.assertRaises(ValueError):
            blind_samples(rows, 'ref.png', {})

    def test_weight_and_minimums(self):
        rows = [dict(platform='shein-us', category='dress', visual_version='same',
                     product=i, execution='completed', reviewed=10, slot=q, index=j,
                     labels=['same', 'unknown'] if j == 3 else ['same', 'same'])
                for i in range(3) for j, q in [(3, 'first'), (4, 'second')]]
        self.assertEqual(recommend_order(rows[:4]), [])
        self.assertEqual(recommend_order(rows), ['second', 'first'])
        rows[0]['reviewed'] = 9
        self.assertEqual(recommend_order(rows), [])
        rows[0]['reviewed'] = 20
        self.assertAlmostEqual(summarize_labels(rows[:2])['rate'], 2/3)
        rows[-1]['visual_version'] = 'different'
        self.assertEqual(recommend_order(rows), [])
        rows[-1].update(visual_version='same', execution='interrupted')
        self.assertEqual(recommend_order(rows), [])
        rows[-1].update(execution='completed', labels=[])
        self.assertEqual(recommend_order(rows), [])

    def test_absent_ledger_is_not_an_empty_result(self):
        with self.assertRaises(ValueError):
            term_report(self.db, ('other', 'hash', 2), self.selection, self.config, set())

    def test_review_labels_join_by_id_independent_of_order(self):
        from optimization_worker.search_term_metrics import apply_labels
        rows = term_report(self.db, self.key, self.selection, self.config, set())
        samples = blind_samples(rows, 'ref', {'a': 'x', 'b': 'y'})
        samples[0]['label'] = 'same'
        samples[1]['label'] = 'unknown'
        apply_labels(rows, 'ref', samples[::-1])
        self.assertEqual(summarize_labels(rows[:1])['rate'], 0.5)
        with self.assertRaises(ValueError):
            apply_labels(rows, 'ref', [samples[0], samples[0]])

    def test_timeout_before_first_card_counts_as_attempt(self):
        self.db.execute('CREATE TABLE shein_term_runs(request_id,plan_digest,lease_epoch,query_index,reason)')
        self.db.execute("INSERT INTO shein_term_runs VALUES ('req','hash',2,2,'viewport_timeout')")
        row = term_report(self.db, self.key, self.selection, self.config, set())[-1]
        self.assertEqual((row['execution'], row['actual']), ('interrupted', 'dress'))

    def test_zero_reviewed_page_counts_in_page_average(self):
        rows = [dict(labels=['same'], reviewed=10), dict(labels=[], reviewed=0)]
        self.assertEqual(summarize_labels(rows), dict(rate=1, per_page=5))
        self.assertEqual(summarize_labels(rows[1:]), dict(rate=None, per_page=0))
