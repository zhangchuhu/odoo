from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock
import json

from optimization_worker import detail_link_tabs as tabs, detail_link_worker as worker
from optimization_worker.detail_link_codex import marked_link
from optimization_worker.detail_link_receipt import receive


class KeywordTest(TestCase):
    def test_bound_page(self):
        with TemporaryDirectory() as tmp:
            private = Path(tmp)
            job = SimpleNamespace(id=5, company_id=SimpleNamespace(id=1), url='https://us.shein.com/pdsearch/lace/')
            epoch = 'a' * 32
            tabs.request(private, job, 'open', epoch)
            cmd = tabs.row(private, 5)
            tabs.exchange(private, dict(profile='0'*32, operation='detail_tab_ack', ticket=cmd['ticket'],
                                        result='created', win=2, tab=4, session='x'))
            folder = private/'detail-links'/epoch
            folder.mkdir(parents=True)
            grant = dict(platform='shein-us', query='lace', keyword_sort='popular')
            (folder/'grant').write_text(json.dumps(grant))
            url = marked_link(job.url, cmd['owner'])
            msg = dict(operation='detail_link_target', attempt=cmd['owner'], href=url, tab_id=4, window_id=2)
            def send(**params):
                return receive(private, dict(msg, **params), 'shein-us')['ok']
            self.assertFalse(send(tab_id=9))
            self.assertFalse(send(href=url.replace('lace','coat')))
            self.assertFalse(send(href=url.replace('#','?page=2#')))
            self.assertTrue(send())
            self.assertFalse(send(href=url.replace('#','?sort=other#')))
            self.assertTrue(send())
            data = dict(href=url, query='lace', sort='popular', page=1, complete=True, cards=[dict(
                title='Lace',sales_text='500 sold',url='https://us.shein.com/Lace-p-123.html',product_id='123')])
            msg.update(operation='detail_link_receipt', data=data, epoch=epoch)
            for invalid in [dict(sort='rated'),dict(query='x'),dict(page=2),dict(page=True),dict(complete=False),dict(cards=[])]:
                self.assertFalse(send(data=dict(data, **invalid)))
            self.assertTrue(send())
            self.assertFalse(send())
            self.assertEqual(json.loads((folder/'receipt').read_text())['cards'],data['cards'])

    def test_checkpoint_between_sorts(self):
        job=mock.Mock(destination='keyword')
        job._keyword_next.return_value='rated'
        with mock.patch.object(worker,'checkpoint'), mock.patch.object(worker,'capture',return_value={'cards':[]}) as capture:
            worker.collect(job,Path('.'))
            self.assertEqual(capture.call_args.kwargs['keyword_sort'],'rated')
            job._keyword_page.assert_called_once_with('rated',[])
            job._finish.assert_not_called()
