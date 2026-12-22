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
                              if r.request.is_navigation_request() and r.request.url.startswith('https://us.shein.com/pdsearch/dress/') else r.abort())
                if not context.service_workers:
                    context.wait_for_event('serviceworker', timeout=8000)
                page = context.pages[0]
                page.set_default_timeout(8000)
                for mode, code in [('legacy','popular'), ('click','popular'), ('click','rated'),
                                   ('hover','popular'), ('delay','rated'), ('selected','popular'), ('noRefresh','rated')]:
                    page.goto('about:blank')
                    page.mouse.move(1, 1)
                    page.goto('https://us.shein.com/pdsearch/dress/?mode='+mode)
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
                    if mode != 'selected':
                        if mode in ('hover','delay'):
                            combo.hover()
                        else:
                            combo.click()
                        page.get_by_role('option',name='Most Popular' if code=='popular' else 'Top Rated').click()
                        if mode!='noRefresh':
                            page.get_by_text('New dress').wait_for()
                    assert not page.evaluate('location.hash')
                    result = page.evaluate("""async code=>{
                        const id='a'.repeat(64);
                        location.hash='#codex-term='+id+'~dress~0~homepage~sort='+code;
                        try {
                            return await SheinSortControls.confirm({id,query:'dress',code,offset:0},
                              {visibleQuery:()=>'dress',blocked:()=>false,empty:()=>false});
                        } catch(e) { return {error:e.message}; }
                    }""",code)
                    assert page.evaluate('counts')==dict(trigger=int(mode in ('click','noRefresh')),
                                                         selected=int(mode!='selected'))
                    if mode=='noRefresh':
                        assert result==dict(error='sort_refresh_unconfirmed'),result
                    else:
                        assert result['sort_code']==code,result
                        assert result['refresh']==('initial' if mode=='selected' else 'replaced'),result
                    print(scale, mode, code, flush=True)
            finally:
                context.close()
