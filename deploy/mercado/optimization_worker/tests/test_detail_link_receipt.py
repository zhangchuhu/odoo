import json
from pathlib import Path
import tempfile
import unittest
from optimization_worker.detail_link_receipt import parse_detail_link, receive
from types import SimpleNamespace
from optimization_worker import detail_link_tabs as tabs
from optimization_worker.detail_link_codex import marked_link, retry_missing_window, unsupported_model


class DetailLinkReceiptTests(unittest.TestCase):
    def test_link_capture_model_default_and_override(self):
        from unittest.mock import Mock, patch
        from optimization_worker import detail_link_codex as link
        job = Mock(id=1, destination='library', target={'platform':'temu','item':'123'},
                   url='https://www.temu.com/item-g-123.html')
        binding = dict(result='created', number=1, reason='', win=1, tab=2, owner='abc')
        for override, expected in [('', 'gpt-6.1-terra'), ('other-model', 'other-model')]:
            with (
                self.subTest(override=override),
                tempfile.TemporaryDirectory() as tmp,
                patch.dict(link.os.environ, DETAIL_LINK_CODEX_MODEL=override),
                patch.object(link, 'codex_settings', return_value=dict(env={}, cwd=tmp, mcp_override='test')),
                patch.object(link, 'tabs') as tabs_mock,
                patch.object(link.subprocess, 'Popen', side_effect=OSError('stop before launch')) as popen,
            ):
                tabs_mock.row.return_value = binding
                with self.assertRaisesRegex(OSError, 'stop before launch'):
                    link.capture(job, Path(tmp), lambda: None)
                argv = popen.call_args.args[0]
                self.assertEqual(argv[argv.index('-m') + 1], expected)
                self.assertIn('model_reasoning_effort="medium"', argv)

    def test_model_rejection_is_distinct_from_nonfatal_warning(self):
        msg = "The 'example' model is not supported when using Codex with a ChatGPT account."
        self.assertTrue(unsupported_model(dict(type='error', message=msg)))
        self.assertTrue(unsupported_model(dict(type='turn.failed', error=dict(message=msg))))
        self.assertFalse(unsupported_model(dict(type='item.completed', item=dict(message=msg))))
        self.assertFalse(unsupported_model(dict(type='error', message='service tier not supported')))

    def test_only_retry_clean_exit_without_window_or_interaction(self):
        status = dict(native=False, wait=False, extension=False, reason=None)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertTrue(retry_missing_window(status, 0, folder))
            self.assertFalse(retry_missing_window(status, 1, folder))
            for key in ('native', 'wait', 'extension', 'unsupported_model', 'reason'):
                self.assertFalse(retry_missing_window(dict(status, **{key: True}), 0, folder))
            for name in ('tab', 'pending', 'receipt'):
                (folder/name).touch()
                self.assertFalse(retry_missing_window(status, 0, folder))
                (folder/name).unlink()

    def test_task_platform_tab_and_listing_are_bound(self):
        self.check_receipt('https://www.mercadolibre.com.mx/example/up/MLMU6100402959?pdp_filters=item_id%3AMLM3892034031#wid=MLM3892034031','3892034031')

    def test_temu_spec_and_owner_are_bound(self):
        self.check_receipt('https://www.temu.com/mx-en/dress-g-601099848512931.html?spec_id=2001','2001')

    def test_temu_cdn(self):
        from optimization_worker.gallery_download import supported_url
        url = 'https://img.kwcdn.com/product/fancy/test-01.jpg'
        self.assertTrue(supported_url(url,'temu'))
        for invalid in (url+'?resize=200',url.replace('kwcdn.com','kwcdn.com.example.org'),
                        url.replace('product','other'),url.replace('https','http')):
            self.assertFalse(supported_url(invalid,'temu'))

    def test_evidence_bound_to_attempt(self):
        self.check_receipt('https://www.temu.com/dress-g-98.html?spec_id=11','11',color=True)

    def test_garment_grant_ignores_color_evidence_but_still_binds_product(self):
        self.check_receipt('https://www.temu.com/dress-g-98.html?spec_id=11','11', garment=True)

    def check_receipt(self, source, selector, color=False, garment=False):
        with tempfile.TemporaryDirectory() as tmp:
            private=Path(tmp)
            nonce='f'*32
            job=SimpleNamespace(id=3,company_id=SimpleNamespace(id=1),url='example')
            tabs.request(private,job,'open',nonce)
            command=tabs.exchange(private,{'operation':'detail_tab_poll','profile':'0'*32})['command']
            ack=dict(profile='0'*32,operation='detail_tab_ack',ticket=command['ticket'],result='created',win=2,tab=4,session='abc')
            self.assertTrue(tabs.exchange(private,ack)['ok'])
            self.assertFalse(tabs.exchange(private,ack)['ok'])
            url=marked_link(source,command['owner'])
            target=parse_detail_link(url)
            folder=private/'detail-links'/nonce
            folder.mkdir(parents=True)
            if garment:
                target = dict(target, garment=True)
            (folder/'grant').write_text(json.dumps(target))
            msg=dict(operation='detail_link_target',attempt=command['owner'],href=url,tab_id=4,window_id=2)
            platform='mercado-libre-mx'
            self.assertFalse(receive(private,msg,'shein-us')['ok'])
            self.assertEqual(receive(private,msg,platform)['target'],target)
            msg.update(operation='detail_link_receipt',epoch=nonce,data={'href':url})
            if color:
                images = ['https://img.kwcdn.com/product/front.jpg']
                evidence = dict(item='98',listing='',selected_name='Azul',selected_id='11',
                                options=[dict(name='Azul',id='11',sku_ids=[],spec_ids=['11'])],
                                matched_selectors=[['spec_id','11']],images=images)
                msg['data'].update(listing='',color_evidence=evidence,
                                   observation=dict(item='98',selectors=[['spec_id','11']],images=images))
                for fault in (dict(item='99'),dict(matched_selectors=[]),dict(images=[])):
                    data = dict(msg['data'],color_evidence=dict(evidence,**fault))
                    self.assertEqual(receive(private,dict(msg,data=data),platform),{'ok':False})
            self.assertEqual(receive(private,dict(msg,window_id=3),platform),{'ok':False})
            self.assertFalse(receive(private,dict(msg,tab_id=5),platform)['ok'])
            self.assertFalse(receive(private,dict(msg,href=url.replace(selector,'777')),platform)['ok'])
            self.assertFalse(receive(private,dict(msg,epoch='expired'),platform)['ok'])
            if garment:
                msg['data']['color_evidence'] = {'selected_name':'conflicting'}
            self.assertTrue(receive(private,msg,platform)['ok'])
            if garment:
                del msg['data']['color_evidence']
            self.assertFalse(receive(private,msg,platform)['ok'])
            self.assertEqual(json.loads((folder/'receipt').read_text()),msg['data'])

    def test_current_gallery_locks_landed_href_and_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            private = Path(tmp)
            epoch = '1'*32
            url = 'https://us.shein.com/Test-p-801.html?color=Blue&sku_id=12'
            job = SimpleNamespace(id=3,company_id=SimpleNamespace(id=1),url=url,destination='bestseller')
            tabs.request(private,job,'open',epoch)
            cmd = tabs.exchange(private,dict(operation='detail_tab_poll',profile='0'*32))['command']
            self.assertEqual(cmd['capture_mode'],'current_gallery')
            ack = dict(profile='0'*32,operation='detail_tab_ack',ticket=cmd['ticket'],result='created',win=2,tab=4)
            self.assertTrue(tabs.exchange(private,ack)['ok'])
            folder = private/'detail-links'/epoch
            folder.mkdir(parents=True)
            grant = dict(parse_detail_link(url), capture_mode='current_gallery')
            (folder/'grant').write_text(json.dumps(grant))
            landed = marked_link(url.replace('Blue','Pink'),cmd['owner'])
            msg = dict(operation='detail_link_target',attempt=cmd['owner'],href=landed,tab_id=4,window_id=2,reader_version=2)
            for bad in ('sku_id=12','801'):
                self.assertFalse(receive(private,dict(msg,href=landed.replace(bad,'999')),'shein-us')['ok'])
            self.assertEqual(receive(private,msg,'shein-us')['target'],dict(parse_detail_link(landed),capture_mode='current_gallery'))
            self.assertTrue(receive(private,dict(msg, reader_version=None),'shein-us')['target']['garment'])
            msg.update(operation='detail_link_receipt',epoch=epoch,data=dict(href=landed,color_evidence={'invalid':True}))
            changed = landed.replace('Pink','Green')
            self.assertFalse(receive(private,dict(msg,href=changed,data=dict(href=changed)),'shein-us')['ok'])
            self.assertFalse(receive(private,dict(msg,tab_id=5),'shein-us')['ok'])
            self.assertTrue(receive(private,msg,'shein-us')['ok'])
            self.assertEqual(json.loads((folder/'receipt').read_text()),dict(href=landed))
