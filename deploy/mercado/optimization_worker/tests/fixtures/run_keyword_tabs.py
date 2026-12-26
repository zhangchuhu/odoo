"""Run the real MV3 tabs API against a temporary mailbox and offline product pages."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock

from playwright.sync_api import sync_playwright

from optimization_worker import detail_link_tabs as tabs, detail_link_worker as worker

EXTENSION = Path(__file__).resolve().parents[2] / 'chrome_extension'


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type', 'text/html')
        self.end_headers()
        self.wfile.write(b'<title>Offline item</title>')

    def log_message(self, *args):
        pass


def exercise(browser, private, port):
    background = browser.service_workers[0] if browser.service_workers else browser.wait_for_event('serviceworker')
    jobs, records = Mock(), {}
    jobs.browse.return_value.exists.side_effect = lambda: [records[i] for i in tabs.tracked(private)]

    def dispatch():
        command = tabs.exchange(private, dict(operation='detail_tab_poll', profile='a'*32))['command']
        result = background.evaluate("cmd => module.exports({...cmd,profile:'a'.repeat(32)})", command)
        assert tabs.exchange(private, dict(operation='detail_tab_ack', profile='a'*32,
                                           ticket=command['ticket'], **result))['ok']
        return result

    binding = None
    for number in range(101, 196):
        job = records[number] = Mock(id=number, destination='keyword_item', state='queued', message='',
                                     target={'platform':'shein-us'}, company_id=SimpleNamespace(id=1),
                                     url=f'http://127.0.0.1:{port}/Dress-p-{number}.html')
        worker.reconcile_tabs(jobs, private, job)
        tabs.request(private, job, 'open', str(number))
        reply = dispatch()
        assert reply['result'] == ('reused' if binding else 'created'), reply
        identity = reply['win'], reply['tab']
        binding = binding or identity
        assert binding == identity
        background.evaluate("""async ({win,tab,url,owner}) => {
            for (let i=0;i<250;i++){
                const pages=await chrome.tabs.query({windowId:win});
                const page=pages.find(t=>t.id===tab);
                if (pages.length!==3) throw Error('unexpected page count '+pages.length);
                if (page.status==='complete' && page.title==='Offline item' && !page.pendingUrl && page.url.startsWith(url+'#') &&
                    new URLSearchParams(new URL(page.url).hash.slice(1)).get('odoo-detail-link')===owner) return;
                await new Promise(r=>setTimeout(r,20));
            }
            throw Error('navigation not confirmed '+url);
        }""", tabs.row(private, job.id))
        tabs.end_attempt(private, job.id, str(number))
        job.state = 'done'
    worker.reconcile_tabs(jobs, private)
    assert dispatch()['result'] == 'closed'
    worker.reconcile_tabs(jobs, private)
    assert not tabs.tracked(private)
    print('95 products, one window, one detail tab, final close confirmed')


if __name__ == '__main__':
    with TemporaryDirectory() as folder, sync_playwright() as playwright:
        private = Path(folder)
        ext = private / 'extension'
        ext.mkdir()
        (ext / 'manifest.json').write_text(json.dumps(dict(
            manifest_version=3, name='Offline keyword tabs', version='1.0', permissions=['tabs','storage'],
            background={'service_worker':'worker.js'})))
        (ext / 'detail-window.html').write_bytes((EXTENSION / 'detail-window.html').read_bytes())
        (ext / 'worker.js').write_text("const module={exports:{}},sessionId=async()=>'offline';\n" +
                                       (EXTENSION / 'detail_windows.js').read_text())
        with playwright.chromium.launch_persistent_context(
                private / 'profile', channel='chromium', headless=True,
                args=[f'--disable-extensions-except={ext}', f'--load-extension={ext}']) as browser:
            with ThreadingHTTPServer(('127.0.0.1', 0), Fixture) as server:
                Thread(target=server.serve_forever, daemon=True).start()
                try:
                    exercise(browser, private, server.server_port)
                finally:
                    server.shutdown()
