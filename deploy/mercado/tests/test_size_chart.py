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

    def test_rejects_ambiguous_sizes_and_empty_measurements(self):
        for sizes, measurements in [(['CH', 'CH'], {'vest_length': ['46', '47']}),
                                    (['CH', 'M'], {'vest_length': ['46', None]})]:
            with self.assertRaises(ValueError):
                chart.verify_columns(sizes, measurements)
