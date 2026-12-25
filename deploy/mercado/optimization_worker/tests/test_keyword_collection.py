import io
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

    def test_shein_sort_strips_fragment_in_bound_tab(self):
        query = 'Evening Gown Women Dresses Elegant'
        url = 'https://us.shein.com/pdsearch/Evening%20Gown%20Women%20Dresses%20Elegant/'
        sorted_url = url + '?sort=8&source=sort&sourceStatus=1&page=1&force_suggest=1'
        with TemporaryDirectory() as tmp:
            private = Path(tmp)
            job = SimpleNamespace(id=34, company_id=SimpleNamespace(id=1), url=url)
            epoch = 'b' * 32
            tabs.request(private, job, 'open', epoch)
            cmd = tabs.row(private, job.id)
            tabs.exchange(private, dict(profile='0'*32, operation='detail_tab_ack', ticket=cmd['ticket'],
                                        result='created', win=2, tab=4, session='x'))
            folder = private/'detail-links'/epoch
            folder.mkdir(parents=True)
            grant = dict(platform='shein-us', query=query, keyword_sort='popular')
            (folder/'grant').write_text(json.dumps(grant))
            msg = dict(operation='detail_link_target', attempt=cmd['owner'], href=sorted_url, tab_id=4, window_id=2)

            def send(**params):
                return receive(private, dict(msg, **params), 'shein-us')['ok']

            for bad in [url, sorted_url + '#odoo-detail-link=' + 'f'*32, sorted_url + '#other',
                        sorted_url.replace('Evening', 'Morning'), sorted_url.replace('page=1', 'page=2'),
                        sorted_url.replace('source=sort', 'source=other'), sorted_url + '&sort=9',
                        sorted_url.replace('sort=8', 'sort=invalid')]:
                with self.subTest(url=bad):
                    self.assertFalse(send(href=bad))
            self.assertFalse(send(tab_id=5))
            self.assertFalse(send(window_id=7))
            self.assertFalse(send(attempt='e'*32))
            self.assertFalse(receive(private, msg, 'mercado-libre-mx')['ok'])
            self.assertFalse(send())
            sorted_url = marked_link(sorted_url, cmd['owner'])
            msg['href'] = sorted_url
            self.assertFalse(send(href=sorted_url.replace('page=1', 'page=2')))
            self.assertFalse(send(href=sorted_url.replace('Evening', 'Morning')))
            self.assertTrue(send())
            data = dict(href=sorted_url, query=query, sort='popular', page=1, complete=True,
                        cards=[dict(product_id='123')])
            msg.update(operation='detail_link_receipt', data=data, epoch=epoch)
            self.assertFalse(send(epoch='c'*32))
            self.assertFalse(send(data=dict(data, sort='rated')))
            self.assertFalse(send(data=dict(data, href=url)))
            self.assertFalse(send(data=dict(data, href=sorted_url + '#odoo-detail-link=' + 'e'*32)))
            self.assertFalse(send(data=dict(data, href=sorted_url.replace('sort=8', 'sort=7'))))
            self.assertFalse(send(href=sorted_url+'&new=1', data=dict(data, href=sorted_url+'&new=1')))
            self.assertTrue(send())
            self.assertFalse(send())
            with tabs.database(private) as db:
                events = [r[0] for r in db.execute("SELECT reason FROM events WHERE command='keyword_target'")]
            self.assertIn('marker_mismatch', events)
            self.assertIn('search_mismatch', events)
            self.assertIn('platform_mismatch', events)
            self.assertIn('marked_page_bound', events)
            with tabs.database(private) as db:
                receipts = [r[0] for r in db.execute("SELECT reason FROM events WHERE command='keyword_receipt'")]
            self.assertIn('receipt_url_mismatch', receipts)
            self.assertIn('receipt_invalid', receipts)
            self.assertEqual(receipts.count('saved'), 1)
            self.assertNotIn(cmd['owner'], str(events))
            self.assertNotIn(query, str(events))
            tabs.end_attempt(private, job.id, epoch)
            self.assertFalse(send(operation='detail_link_target'))

    def test_sort_handoff_only_once_in_original_tab(self):
        from optimization_worker import detail_link_codex as link
        job = mock.Mock(id=34, destination='keyword', url='https://us.shein.com/pdsearch/lace/',
                        target=dict(query='lace', platform='shein-us'))
        first = dict(result='created', number=1, reason='', win=1, tab=2, session='s', owner='a'*32)
        for changes, launches in [({}, 2), ({'tab':3}, 1), ({'win':2}, 1), ({'owner':'b'*32}, 1),
                                  ({'session':'other'}, 1), ({'result':'created'}, 1)]:
            with (self.subTest(changes=changes), TemporaryDirectory() as tmp,
                  mock.patch.object(link, 'codex_settings', return_value=dict(env={}, cwd=tmp, mcp_override='x')),
                  mock.patch.object(link, 'tabs') as coordinator,
                  mock.patch.object(link, 'chrome_event_verified', return_value=True),
                  mock.patch.object(link.subprocess, 'Popen') as popen):
                second = dict(first, number=2, result='reused')
                second.update(changes)
                coordinator.row.side_effect = [dict(first), second]
                def spawn(*args, **kwargs):
                    child = mock.Mock(returncode=0)
                    child.stdout = io.StringIO(json.dumps(dict(item=dict(type='agent_message', text='SORT_SELECTED'))))
                    child.poll.return_value = 0
                    return child
                popen.side_effect = spawn
                with self.assertRaisesRegex(RuntimeError, '排序|原任务页'):
                    link.capture(job, Path(tmp), lambda: None, keyword_sort='rated')
                self.assertEqual(popen.call_count, launches)
                self.assertEqual(coordinator.request.call_count, 2)
                self.assertEqual(coordinator.end_attempt.call_count, 2)

    def test_checkpoint_between_sorts(self):
        job=mock.Mock(destination='keyword')
        job._keyword_next.return_value='rated'
        with mock.patch.object(worker,'checkpoint'), mock.patch.object(worker,'capture',return_value={'cards':[]}) as capture:
            worker.collect(job,Path('.'))
            self.assertEqual(capture.call_args.kwargs['keyword_sort'],'rated')
            job._keyword_page.assert_called_once_with('rated',[])
            job._finish.assert_not_called()

    def test_explicit_item_resume_authorizes_one_revisit_and_keeps_tab_binding(self):
        with TemporaryDirectory() as tmp:
            private = Path(tmp)
            job = SimpleNamespace(id=35, destination='keyword_item', company_id=SimpleNamespace(id=1),
                                  url='https://us.shein.com/Dress-p-523929394.html')
            def poll():
                return tabs.exchange(private, dict(operation='detail_tab_poll', profile='0'*32))['command']
            tabs.request(private, job, 'open', 'a'*32)
            original = poll()
            self.assertFalse(original.get('resume_verification'))
            tabs.exchange(private, dict(operation='detail_tab_ack', profile='0'*32, ticket=original['ticket'],
                                        result='verification', session='chrome', win=2, tab=4))
            tabs.request(private, job, 'resume', 'b'*32)
            resumed = poll()
            self.assertEqual(resumed['command'], 'open')
            self.assertTrue(resumed['resume_verification'])
            self.assertEqual((resumed['owner'], resumed['win'], resumed['tab'], resumed['number']),
                             (original['owner'], 2, 4, 2))
            self.assertFalse(tabs.active_grant(private, original['owner'], 4, 2))
            tabs.request(private, job, 'open', 'c'*32)
            self.assertFalse(poll().get('resume_verification'))

    def test_only_operator_retry_of_shein_keyword_item_sends_resume(self):
        from optimization_worker import detail_link_codex as link
        for destination, platform, state, message, expected in [
            ('keyword_item', 'shein-us', 'queued', '等待重试', 'resume'),
            ('keyword_item', 'shein-us', 'queued', '排队中', 'open'),
            ('keyword_item', 'shein-us', 'running', '等待重试', 'open'),
            ('keyword_item', 'mercado-libre-mx', 'queued', '等待重试', 'open'),
            ('bestseller', 'shein-us', 'queued', '等待重试', 'open'),
        ]:
            job = mock.Mock(id=35, destination=destination, state=state, message=message,
                            company_id=SimpleNamespace(id=1), target=dict(platform=platform, item='123'),
                            url='https://us.shein.com/Test-p-123.html')
            with (self.subTest(destination=destination, platform=platform, state=state, message=message),
                  TemporaryDirectory() as tmp, mock.patch.object(worker, 'checkpoint') as check,
                  mock.patch.object(link, 'codex_settings', return_value=dict(env={}, cwd=tmp, mcp_override='x'))):
                private = Path(tmp)
                def tick(_):
                    cmd = tabs.row(private, job.id)
                    if not cmd.get('command'):
                        return
                    self.assertEqual(cmd['command'], expected)
                    tabs.exchange(private, dict(operation='detail_tab_ack', profile='0'*32,
                                              ticket=cmd['ticket'], result='verification', tab=2, win=1))
                check.side_effect = tick
                with self.assertRaises(worker.Verification):
                    worker.collect(job, private)
