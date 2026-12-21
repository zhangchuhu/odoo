import importlib.util
from io import BytesIO
from pathlib import Path
import unittest

from PIL import Image

spec = importlib.util.spec_from_file_location(
    'size_chart', Path(__file__).resolve().parents[1] / 'addons/meli_optimization/domain/size_chart.py')
chart = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chart)


class SizeChartTests(unittest.TestCase):
    def test_incomplete_columns_are_removed_across_all_sizes(self):
        data = chart.verify_columns(['CH', 'M'], {
            'vest_chest': ['90', '94'],
            'trouser_waist': ['80', None],
            'vest_length': ['46', 'unreadable'],
        })
        self.assertEqual(data['columns'], {'vest_chest': ['90', '94']})
        self.assertEqual(data['removed']['trouser_waist'], {'M': 'missing'})
        self.assertEqual(data['removed']['vest_length'], {'M': 'unreadable'})
        self.assertEqual(data['removed']['hip'], {'column': 'missing'})
        with Image.open(BytesIO(chart.render_chart(data))) as output:
            self.assertEqual(output.size, (1200, 1200))

    def test_source_dress_chart_preserves_local_labels_without_model(self):
        sizes = ['S (CH)', 'M (M)', 'L (G)', 'XL (XG)']
        values = dict(reference_id='10', model_id=None, unit='cm', sizes=sizes, measurements={
            'bust': ['98', '102', '108', '114'], 'waist': ['85', '89', '95', '101'],
            'skirt_length': ['90', '91', '92', '93'], 'hip': ['99', None, '115', '119']})
        chart.verify_draft(dict(issue=None, values=values), ['10'])
        report = chart.verify_columns(sizes, values['measurements'])
        self.assertEqual(list(report['columns']), ['bust', 'waist', 'skirt_length'])
        self.assertEqual(report['sizes'], sizes)
        self.assertEqual(report['columns']['waist'], ['85', '89', '95', '101'])
        self.assertTrue(chart.render_chart(report, unit='cm').startswith(b'\x89PNG'))
        with self.assertRaises(ValueError):
            chart.verify_draft(dict(issue=None, values=values), ['11'])

    def test_mixed_selection_uses_product_originals_only(self):
        plan = dict(selection_version=2, snapshot_id=50, source_manifest=[
            dict(artifact_id='1', origins=[dict(snapshot_id=50)]),
            dict(artifact_id='2', origins=[dict(garment_id=9)]),
            dict(artifact_id='3', origins=[dict(snapshot_id=49)])])
        self.assertEqual(chart.chart_source_ids(plan, ['1','2','3']), ['1'])
        self.assertEqual(chart.chart_source_ids({}, ['1','2']), ['1','2'])

    def test_rejects_ambiguous_sizes_and_empty_measurements(self):
        for sizes, measurements in [(['CH', 'CH'], {'vest_length': ['46', '47']}),
                                    (['CH', 'M'], {'vest_length': ['46', None]})]:
            with self.assertRaises(ValueError):
                chart.verify_columns(sizes, measurements)
