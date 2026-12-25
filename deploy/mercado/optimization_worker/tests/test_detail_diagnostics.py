import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

from optimization_worker import detail_link_codex as link, detail_link_tabs as tabs
from optimization_worker.detail_link_receipt import parse_detail_link, receive


class DetailDiagnostics(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.private = Path(tmp.name)
        url = 'https://us.shein.com/Private-p-123.html'
        self.job = mock.Mock(id=35, destination='keyword_item', company_id=SimpleNamespace(id=7),
                             url=url, target=parse_detail_link(url))
        self.epoch = 'a'*32

    def bind(self):
        cmd = tabs.exchange(self.private, dict(operation='detail_tab_poll', profile='0'*32))['command']
        tabs.exchange(self.private, dict(operation='detail_tab_ack', profile='0'*32,
                      ticket=cmd['ticket'], result='created', win=1, tab=2))
        self.msg = dict(attempt=cmd['owner'], href=link.marked_link(self.job.url, cmd['owner']),
                        tab_id=2, window_id=1, epoch=self.epoch)
        return tabs.row(self.private, self.job.id)

    def send(self, op='diagnostic', **kwargs):
        return receive(self.private, dict(self.msg, operation='detail_link_'+op, **kwargs), 'shein-us')['ok']

    def events(self):
        with tabs.database(self.private) as db:
            return [tuple(row) for row in db.execute(
                "SELECT job,number,command,result,reason FROM events WHERE command LIKE 'detail_%' ORDER BY rowid")]

    def test_diagnostics_bound_and_never_create_receipt(self):
        tabs.request(self.private, self.job, 'open', self.epoch)
        self.bind()
        folder = self.private/'detail-links'/self.epoch
        folder.mkdir(parents=True)
        (folder/'grant').write_text(json.dumps(dict(self.job.target, capture_mode='current_gallery')))
        data = dict(stage='photo', code='selection_stuck', position=3, total=6, elapsed_ms=8100)
        self.assertFalse(self.send(data=data))
        self.assertTrue(self.send('target'))
        for override in [dict(tab_id=4), dict(window_id=5), dict(epoch='b'*32),
                         dict(data=dict(data, code='Private')), dict(data=dict(data, position=7)),
                         dict(data=dict(data, elapsed_ms=True)), dict(data=dict(data, stage='receipt'))]:
            self.assertFalse(self.send(**dict({'data':data}, **override)))
        self.assertTrue(self.send(data=dict(data, href=self.msg['href'])))
        self.assertFalse((folder/'receipt').exists())
        self.assertFalse(self.send('receipt', data={'href':'https://us.shein.com/Private-p-456.html'}))
        self.assertTrue(self.send('receipt', data={'href':self.msg['href']}))
        tabs.end_attempt(self.private, self.job.id, self.epoch)
        self.assertFalse(self.send(data=data))
        events = self.events()
        self.assertEqual([row[:3] for row in events], [(35,1,k) for k in
            ['detail_target','detail_step','detail_receipt','detail_receipt']])
        self.assertEqual(json.loads(events[1][-1]), data)
        self.assertEqual(events[2][-1], 'receipt_url_mismatch')
        for secret in ['Private', self.msg['attempt'], self.epoch, 'https:']:
            self.assertNotIn(secret, str(events))

    def test_video_switch_attempt_and_timeout_have_distinct_diagnostics(self):
        from optimization_worker import detail_link_diagnostics as diagnostics
        tabs.request(self.private, self.job, 'open', self.epoch)
        self.bind()
        for code in ('video_to_photo', 'video_switch_stuck'):
            data = dict(stage='initial', code=code, position=0, total=0, elapsed_ms=1250)
            self.assertTrue(diagnostics.step(self.private, self.epoch, data))
            self.assertIn(code, diagnostics.last_step(self.private, self.job.id, 1))

    def test_native_port_keeps_diagnostic_frames_separate_from_real_receipts(self):
        from optimization_worker import native_collector_host as host
        root = self.private
        self.private = root/'.local'/'optimization-codex-worker'
        self.private.mkdir(parents=True)
        tabs.request(self.private, self.job, 'open', self.epoch)
        self.bind()
        folder = self.private/'detail-links'/self.epoch
        folder.mkdir(parents=True)
        (folder/'grant').write_text(json.dumps(dict(self.job.target, capture_mode='current_gallery')))
        inputs, outputs = io.BytesIO(), io.BytesIO()
        peer = 'p'*32
        for op, data in [
            ('target', None),
            ('diagnostic', dict(stage='photo',code='started',position=1,total=2,elapsed_ms=450)),
            ('diagnostic', dict(stage='photo',code='reselect',position=1,total=2,elapsed_ms=4500)),
            ('receipt', {'href':self.msg['href']}),
        ]:
            host.write_message(inputs, dict(self.msg, operation='detail_link_'+op, data=data))
        inputs.seek(0)
        with (mock.patch.object(host, '__file__', str(root/'a/b/c/native.py')),
              mock.patch.object(host, 'private_config', return_value={'extension_ids':[peer],'peer_extension_id':peer}),
              mock.patch.object(host.sys, 'argv', ['native', 'chrome-extension://'+peer+'/']),
              mock.patch.object(host.sys, 'stdin', SimpleNamespace(buffer=inputs)),
              mock.patch.object(host.sys, 'stdout', SimpleNamespace(buffer=outputs))):
            host.main()
        outputs.seek(0)
        self.assertTrue(all(host.read_message(outputs)['ok'] for _ in range(4)))
        self.assertEqual([r[2] for r in self.events()],
                         ['detail_target','detail_step','detail_step','detail_receipt'])
        self.assertEqual(json.loads((folder/'receipt').read_text()), {'href':self.msg['href']})

    def test_worker_preserves_last_step_after_cleanup_and_separates_retries(self):
        real_row = tabs.row
        def row(*args):
            with mock.patch.object(tabs, 'row', real_row):
                return self.bind()
        def spawn(*args, **kwargs):
            self.assertTrue(self.send('target'))
            if self.epoch == 'a'*32:
                self.assertTrue(self.send(data=dict(stage='photo', code='selection_stuck',
                                                    position=3, total=6, elapsed_ms=8100)))
            child = mock.Mock(returncode=0)
            child.stdout = io.StringIO(json.dumps(dict(item=dict(type='agent_message', text='RECEIPT_FAILED'))))
            child.poll.return_value = 0
            return child
        with (mock.patch.object(link, 'codex_settings', return_value=dict(env={}, cwd='.', mcp_override='x')),
              mock.patch.object(link, 'chrome_event_verified', return_value=True),
              mock.patch.object(link.secrets, 'token_hex', side_effect=lambda n:self.epoch),
              mock.patch.object(tabs, 'row', side_effect=row),
              mock.patch.object(link.subprocess, 'Popen', side_effect=spawn)):
            for epoch in ['a'*32,'b'*32]:
                self.epoch = epoch
                with self.assertRaises(RuntimeError) as err:
                    link.capture(self.job,self.private,lambda:None)
                self.assertEqual('3/6' in str(err.exception), epoch == 'a'*32)
                self.assertFalse((self.private/'detail-links'/epoch).exists())
        ends = [e for e in self.events() if e[2]=='detail_end']
        self.assertEqual([e[1] for e in ends], [1,2])
        self.assertTrue(all(e[3]=='no_receipt' and 'RECEIPT_FAILED' in e[4] for e in ends))
