import json
from pathlib import Path
import tempfile
import unittest
from optimization_worker.detail_link_receipt import parse_detail_link, receive
from optimization_worker.detail_link_codex import marked_link


class DetailLinkReceiptTests(unittest.TestCase):
    def test_task_platform_tab_and_listing_are_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            private=Path(tmp)
            nonce='f'*32
            url=marked_link('https://www.mercadolibre.com.mx/example/up/MLMU6100402959?pdp_filters=item_id%3AMLM3892034031#wid=MLM3892034031',nonce)
            target=parse_detail_link(url)
            folder=private/'detail-links'/nonce
            folder.mkdir(parents=True)
            (folder/'grant').write_text(json.dumps(target))
            msg=dict(operation='detail_link_target',attempt=nonce,href=url,tab_id=4)
            platform=target['platform']
            self.assertFalse(receive(private,msg,'shein-us')['ok'])
            self.assertEqual(receive(private,msg,platform)['target'],target)
            msg.update(operation='detail_link_receipt',data={'href':url})
            self.assertFalse(receive(private,dict(msg,tab_id=5),platform)['ok'])
            self.assertFalse(receive(private,dict(msg,href=url.replace('3892034031','777')),platform)['ok'])
            self.assertTrue(receive(private,msg,platform)['ok'])
            self.assertEqual(json.loads((folder/'receipt').read_text()),msg['data'])
