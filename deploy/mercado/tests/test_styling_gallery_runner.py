import unittest
from pathlib import Path
from unittest.mock import MagicMock, call
import runpy

run = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/run_styling_gallery.py'))['run']


class GalleryRunnerTest(unittest.TestCase):
    def setUp(self):
        self.env = MagicMock()
        self.job = self.env.ref.return_value
        self.job.id = 45
        self.job.active = True
        self.job.model_id.model = 'meli.optimization.styling.evidence'
        self.job.code = 'model._cron_styling_backfill()'
        self.cursor = self.env.registry.cursor.return_value.__enter__.return_value
        self.cursor.fetchone.return_value = ('mercado', 'production', False)
        self.cron = self.env['ir.cron']

    def test_only_gallery_id(self):
        run(self.env)
        self.env.ref.assert_called_once_with('meli_optimization.cron_styling_gallery')
        self.assertEqual(self.cron.method_calls, [call._check_version(self.cursor),
                                                call._process_jobs_loop(self.cursor, job_ids=[45])])

    def test_disabled_or_upgrade(self):
        self.job.active = False
        run(self.env)
        self.job.active = True
        self.cursor.fetchone.return_value = ('mercado', 'production', True)
        run(self.env)
        self.cron._process_jobs_loop.assert_not_called()

    def test_unexpected_job_or_database(self):
        self.job.code = 'model.other()'
        with self.assertRaises(RuntimeError):
            run(self.env)
        self.job.code = 'model._cron_styling_backfill()'
        self.cursor.fetchone.return_value = ('mercado', 'test', False)
        with self.assertRaises(RuntimeError):
            run(self.env)
        self.cron._process_jobs_loop.assert_not_called()


if __name__ == '__main__':
    unittest.main()
