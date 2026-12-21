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
                context.route('**/*', lambda r: r.fulfill(content_type='text/html', body=html)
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
            finally:
                context.close()
