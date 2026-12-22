"""Unpacked extension, intercepted storefront, and temporary Worker database only."""
import base64
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

from playwright.sync_api import sync_playwright

from test_homepage_flow import Flow

FIXTURES = Path(__file__).resolve().parents[1] / 'fixtures'
EXT = FIXTURES.parents[1] / 'shein_extension'


def run_marker_rounds(*, quick: bool, scale: int) -> dict:
    flow = Flow()
    try:
        case = flow.make('global-pool-v2', quick=quick)
        with TemporaryDirectory() as profile, sync_playwright() as pw:
            ctx = pw.chromium.launch_persistent_context(
                profile, channel='chromium', device_scale_factor=scale, headless=True,
                args=[f'--disable-extensions-except={EXT}', f'--load-extension={EXT}',
                      '--disable-background-networking'])
            try:
                return exercise(ctx, case)
            finally:
                ctx.close()
    finally:
        flow.doCleanups()


def exercise(ctx, case):
    step = case.step()
    query = step['query']
    base = 'https://us.shein.com/pdsearch/' + quote(query, safe='') + '/?mode=nativeClick'
    html = (FIXTURES / 'shein_sort_controls.html').read_text().replace('"dress"', '"'+query+'"')
    html = html.replace('/abc.jpg', 'https://img.ltwebstatic.com/abc.jpg')
    ctx.route('**/*', lambda r: r.fulfill(content_type='text/html', body=html)
              if r.request.url == base else r.abort())
    worker = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event('serviceworker')
    worker.evaluate("""() => {
      globalThis.packets=[];
      globalThis.nativeCalls=0;
      chrome.runtime.sendNativeMessage=async (_,m)=>{
        // The separate legacy challenge listener watches tab activation.
        if(m.operation==='watch')return {};
        nativeCalls++;
        throw Error('unexpected native call');
      };
      chrome.downloads.download=async ({url})=>{
        packets.push(JSON.parse(atob(url.split(',')[1])).data);
        return packets.length;
      };
    }""")
    page = ctx.pages[0]
    helper = ctx.new_page()
    helper.set_default_timeout(6000)
    page.bring_to_front()
    page.goto(base)
    helper.goto(worker.url.rsplit('/', 1)[0] + '/popup_entry.html')
    helper.evaluate("globalThis.view=()=>chrome.extension.getViews({type:'popup'})[0]")

    def click_popup(action, *, release_focus=False):
        worker.evaluate('chrome.action.openPopup()')
        try:
            helper.wait_for_function("id=>view()?.document.getElementById(id)?.disabled===false", arg=action)
            if action == 'startTerm':
                assert worker.evaluate('packets.length') == len(confirmed)
            if release_focus:
                # #961: simulate a toolbar popup owning focus on macOS. Use a
                # real popup close, background message and intercepted export.
                helper.evaluate('''() => {
                    view().chrome.windows.get = async id => ({id, type:'normal', focused:false});
                }''')
            helper.evaluate('id=>view().document.getElementById(id).click()', action)
            if release_focus:
                helper.wait_for_function("()=>!view()")
                return None
            helper.wait_for_function("()=>view()?.document.querySelector('#statusTerm')?.disabled===false")
            status = helper.evaluate("()=>view().document.querySelector('[role=status]').textContent")
            return json.loads(status[status.index('{'):])
        except Exception:
            print((helper.evaluate('()=>view()?.document.body.innerText') or '')[:300], flush=True)
            raise
        finally:
            helper.evaluate('()=>view()?.close()')

    confirmed, acked, ids, starts = [], 0, set(), 0
    for code in ('popular', 'rated'):
        assert step['sort_code'] == code and step['term_id'] not in ids
        ids.add(step['term_id'])
        assert query in page.locator('h1').inner_text()
        combo = page.get_by_role('combobox', name='Sort By')
        combo.locator('input').click()
        assert combo.get_attribute('aria-expanded') == 'false'
        assert combo.locator('input').evaluate('el=>document.activeElement===el')
        page.keyboard.press('Space')
        assert combo.get_attribute('aria-expanded') == 'true'
        page.get_by_role('option', name=step['sort_label']).click()
        page.locator('a[href*="-p-'+('456' if code=='popular' else '789')+'.html"]').wait_for()
        assert combo.locator('input').input_value() == step['sort_label']
        assert worker.evaluate('packets.length') == len(confirmed)
        page.evaluate('fragment=>location.hash=fragment', step['fragment'])
        assert page.url == base + step['fragment']
        image = base64.b64encode(page.screenshot(type='jpeg')).decode()
        worker.evaluate("img=>{chrome.tabs.captureVisibleTab=async()=> 'data:image/jpeg;base64,'+img}", image)
        release_focus = scale == 2 and code == 'popular'
        result = click_popup('startTerm', release_focus=release_focus)
        if not release_focus:
            assert result.get('running'), result
        starts += 1
        for _ in range(90):
            if worker.evaluate('packets.length') > len(confirmed):
                break
            page.wait_for_timeout(100)
        packet = worker.evaluate('packets.at(-1)')
        assert packet and packet['reason']=='end' and packet['final_count']==1, str(packet)[:280]
        proof = packet['batches'][0]['sort_proof']
        assert proof['round_id']==step['term_id'] and proof['refresh'] in ('changed','replaced')
        assert proof['sort_code']==code
        confirmed.append(code)
        step = case.step('search_term_save', packet)
        # Lost response. Replaying identical bytes must recover the original receipt.
        replay = case.step('search_term_save', packet)
        assert replay['ack_fragment']==step['ack_fragment'] and replay['receipt']==step['receipt']
        assert step['receipt']['term_id']==proof['round_id']
        page.evaluate('fragment=>location.hash=fragment', step['ack_fragment'])
        assert click_popup('ackTerm')['acknowledged']
        acked += 1
    assert page.evaluate('counts') == dict(trigger=2, selected=2)
    return dict(started=starts, confirmed_sorts=confirmed,
                duplicate_batches=worker.evaluate('packets.length')-len(ids),
                native_sort_calls=worker.evaluate('nativeCalls'), acked=acked)


if __name__ == '__main__':
    for quick in (False, True):
        for scale in (1, 2):
            result = run_marker_rounds(quick=quick, scale=scale)
            print(quick, scale, result, flush=True)
            assert result == dict(started=2, confirmed_sorts=['popular', 'rated'],
                                  duplicate_batches=0, native_sort_calls=0, acked=2)
