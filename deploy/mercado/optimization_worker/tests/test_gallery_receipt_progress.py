import importlib
import unittest

from optimization_worker.domain import _domain

progress = importlib.import_module(_domain.__name__ + '.operator_progress')


class ReceiptProgressTest(unittest.TestCase):
    def test_last_receipt_precedes_a_stale_reconcile_heartbeat(self):
        previous = dict(stage='reconcile_import', current='shein-us:567786383', retry=True,
                        connection='recovering')
        public = progress.public_progress(previous, {'shein-us:567786383': None}, finished=True)
        self.assertEqual((public['stage'], public['current'], public['retry']), ('finish', '', False))
        self.assertEqual(previous['stage'], 'reconcile_import')

    def test_confirm_only_matching_items_and_keep_unconfirmed_item_visible(self):
        items = [dict(identity='shein-us:1', state='imported', library_id=683, reason=''),
                 dict(identity='shein-us:2', state='reconciling', library_id=None, reason='')]
        stale = dict(items=items, total=2, completed=1, skipped=0, current='shein-us:2',
                     retry=1, stage='reconcile_import')
        unrelated = {'shein-us:1': 683, 'shein-us:3': 687}
        self.assertEqual(progress.public_gallery_progress(stale, unrelated, finished=False), stale)
        view = progress.public_gallery_progress(stale, {'shein-us:1':683, 'shein-us:2':687}, finished=True)
        self.assertEqual((view['completed'],view['current'],view['stage'],view['retry']), (2,'','finish',0))
        self.assertEqual((view['items'][1]['library_id'],view['items'][1]['state']), (687,'imported'))
        self.assertEqual((stale['completed'],items[1]['state']), (1,'reconciling'))
