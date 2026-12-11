import json
from pathlib import Path
import tempfile
import unittest
from optimization_worker.detail_link_receipt import parse_detail_link, receive
from types import SimpleNamespace
from optimization_worker import detail_link_tabs as tabs
from optimization_worker.detail_link_codex import marked_link


class DetailLinkReceiptTests(unittest.TestCase):
    def test_task_platform_tab_and_listing_are_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            private=Path(tmp)
            nonce='f'*32
            job=SimpleNamespace(id=3,company_id=SimpleNamespace(id=1),url='example')
            tabs.request(private,job,'open',nonce)
            command=tabs.exchange(private,{'operation':'detail_tab_poll','profile':'0'*32})['command']
            ack=dict(profile='0'*32,operation='detail_tab_ack',ticket=command['ticket'],result='created',win=2,tab=4,session='abc')
            self.assertTrue(tabs.exchange(private,ack)['ok'])
            self.assertFalse(tabs.exchange(private,ack)['ok'])
            url=marked_link('https://www.mercadolibre.com.mx/example/up/MLMU6100402959?pdp_filters=item_id%3AMLM3892034031#wid=MLM3892034031',command['owner'])
            target=parse_detail_link(url)
            folder=private/'detail-links'/nonce
            folder.mkdir(parents=True)
            (folder/'grant').write_text(json.dumps(target))
            msg=dict(operation='detail_link_target',attempt=command['owner'],href=url,tab_id=4,window_id=2)
            platform=target['platform']
            self.assertFalse(receive(private,msg,'shein-us')['ok'])
            self.assertEqual(receive(private,msg,platform)['target'],target)
            msg.update(operation='detail_link_receipt',epoch=nonce,data={'href':url})
            self.assertFalse(receive(private,dict(msg,tab_id=5),platform)['ok'])
            self.assertFalse(receive(private,dict(msg,href=url.replace('3892034031','777')),platform)['ok'])
            self.assertFalse(receive(private,dict(msg,epoch='expired'),platform)['ok'])
            self.assertTrue(receive(private,msg,platform)['ok'])
            self.assertFalse(receive(private,msg,platform)['ok'])
            self.assertEqual(json.loads((folder/'receipt').read_text()),msg['data'])
