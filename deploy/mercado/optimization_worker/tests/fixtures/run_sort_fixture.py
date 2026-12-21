"""Exercise only intercepted, local fixture pages in a fresh Chrome for Testing profile."""
from pathlib import Path
from tempfile import TemporaryDirectory
from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parent
ext = root.parents[1] / 'shein_extension'
html = (root / 'shein_sort_controls.html').read_text()
with sync_playwright() as pw:
    for scale in (1, 2):
        with TemporaryDirectory() as profile:
            context = pw.chromium.launch_persistent_context(
                profile, channel='chromium', device_scale_factor=scale, headless=True,
                args=[f'--disable-extensions-except={ext}', f'--load-extension={ext}', '--disable-background-networking'])
            try:
                context.route('https://**/*', lambda r: r.fulfill(content_type='text/html', body=html)
                              if r.request.is_navigation_request() else r.abort())
                if not context.service_workers:
                    context.wait_for_event('serviceworker', timeout=8000)
                page = context.pages[0]
                page.set_default_timeout(4000)
                for mode, code in [('legacy','popular'), ('click','popular'), ('click','rated'),
                                   ('hover','popular'), ('delay','rated'), ('selected','popular')]:
                    page.goto('about:blank')
                    page.mouse.move(1, 1)
                    page.goto('https://us.shein.com/pdsearch/dress/?mode='+mode+
                              '#codex-term='+'a'*64+'~dress~0~homepage~sort='+code)
                    page.evaluate('window.scrollTo(0,200)')
                    combo = page.get_by_role('combobox')
                    if mode == 'legacy':
                        combo.locator('input').click()
                        assert combo.get_attribute('aria-expanded') == 'false'
                        assert page.evaluate('document.activeElement.tagName') == 'INPUT'
                        continue
                    # The page adapter uses the exact production sources, outside the extension's isolated world.
                    for name in ('term_collection', 'sort_guard', 'sort_controls'):
                        page.add_script_tag(path=str(ext / (name+'.js')))
                    def run(kind):
                        return page.evaluate("""([type,code])=>SheinSortControls.run({
                            type,code,id:'a'.repeat(64),query:'dress',attempt:'fixture',offset:0,document_id:'doc'},
                            {documentId:'doc',visibleQuery:()=>'dress',blocked:()=>false,
                             empty:()=>false,reserve:async()=>true,timeoutMs:2000})""", [kind,code])
                    result = run('SHEIN_SORT_PREPARE')
                    if mode in ('hover','delay'):
                        assert result['state']=='needs_native', result
                        before = page.evaluate('counts.trigger')
                        combo.hover()
                        page.get_by_role('option', name='Most Popular' if code=='popular' else 'Top Rated').click()
                        assert page.evaluate('counts.trigger') == before
                        result = run('SHEIN_SORT_CHECK')
                    assert result['state']=='verified' and result['selected']==code, result
                    counts = page.evaluate('counts')
                    expected = int(mode!='selected')
                    assert counts == dict(trigger=expected,selected=expected), counts
                    assert result['proof']['refresh']==('replaced' if expected else 'initial')
                    print(scale, mode, code, counts, flush=True)
                # Open the production popup document as a background tab. All messages and
                # storage go through the installed extension in this disposable profile.
                worker = context.service_workers[0]
                popup = context.new_page()
                popup.set_default_timeout(4500)
                popup.on('pageerror',lambda e:print(e,flush=True))
                page.bring_to_front()
                popup_url = worker.url.rsplit('/', 1)[0] + '/popup_entry.html'
                for n, code in enumerate(('popular', 'rated')):
                    url = ('https://us.shein.com/pdsearch/dress/?mode=click#codex-term='+
                           ('bc'[n]*64)+'~dress~0~homepage~sort='+code)
                    page.goto(url)
                    popup.goto(popup_url)
                    popup.locator('#startTerm').wait_for(state='visible')
                    popup.locator('#startTerm').evaluate('button=>button.click()')
                    popup.get_by_role('status').filter(has_text='preparing').wait_for()
                    popup.goto('about:blank')
                    page.get_by_text('New dress').wait_for()
                    popup.goto(popup_url)
                    status = popup.get_by_role('status')
                    for _ in range(18):
                        if '"phase":"capture"' in status.inner_text():
                            break
                        popup.locator('#statusTerm').evaluate('button=>button.click()')
                        popup.wait_for_timeout(200)
                    else:
                        raise AssertionError(status.inner_text())
                    assert page.evaluate('counts.selected')==n+1
                    print('popup / background / content capture gate', scale, code, flush=True)
                # First click is synthetic and only focuses the input. A native arrow
                # followed by a trusted option click must pass through the actual popup CHECK.
                for n, code in enumerate(('popular', 'rated')):
                    page.goto('about:blank')
                    page.goto('https://us.shein.com/pdsearch/dress/?mode=nativeClick#codex-term='+
                              ('de'[n]*64)+'~dress~0~homepage~sort='+code)
                    popup.goto(popup_url)
                    status = popup.get_by_role('status')
                    status.filter(has_text='后台及当前页 controls-v1 visual-native-v1').wait_for()
                    def press(action):
                        popup.locator('#'+action+'Term').evaluate('button=>button.click()')
                    press('start')
                    for _ in range(32):
                        if popup.locator('#takeOverTerm').is_visible():
                            break
                        popup.wait_for_timeout(150)
                        press('status')
                    else:
                        raise AssertionError(status.inner_text())
                    press('takeOver')
                    status.filter(has_text='native_active').wait_for()
                    assert '本次接管成功' in status.inner_text(), status.inner_text()
                    assert 'remaining_ms' in status.inner_text()
                    popup.goto('about:blank')
                    page.get_by_role('button',name='Expand').click()
                    page.get_by_role('option',name='Most Popular' if code=='popular' else 'Top Rated').click()
                    popup.goto(popup_url)
                    status.filter(has_text='native_active').wait_for()
                    assert '本次接管成功' not in status.inner_text()
                    assert '仅复核' in status.inner_text()
                    popup.get_by_label('原生操作结果').select_option('visual_both')
                    press('verifyAndStart')
                    for _ in range(24):
                        if '"phase":"capture"' in status.inner_text():
                            break
                        popup.wait_for_timeout(150)
                        press('status')
                    else:
                        raise AssertionError(status.inner_text())
                    assert '"native_result":"visual_both"' in status.inner_text()
                    assert page.evaluate('counts')==dict(trigger=2,selected=1)
                    print('native popup handoff', scale, code, flush=True)
            finally:
                context.close()
