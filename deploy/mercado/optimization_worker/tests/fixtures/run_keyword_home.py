"""Exercise both manifests offline, including switching sorts in one SHEIN tab."""
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]


def exercise(browser, shein, *, mexico=False):
    folder = ROOT / ('shein_extension' if shein else 'chrome_extension')
    scripts = json.loads((folder / 'manifest.json').read_text())['content_scripts'][-1]['js']
    page = browser.new_page(viewport={'width': 1090, 'height': 740})
    host = 'www.shein.com.mx' if mexico else 'us.shein.com'
    url = (f'https://{host}/pdsearch/lace/' if shein
           else 'https://listado.mercadolibre.com.mx/lace')
    sales = '1,2 mil+ vendidos' if mexico else '1.2k+ sold' if shein else '+500 vendidos'
    html = '<input type="search" name="as_word" value="lace"><h1>Search results for "lace"</h1>'
    if shein:
        sort, popular, rated = (('Ordenar por', 'Más populares', 'Mejor valorados') if mexico
                                else ('Sort By', 'Most Popular', 'Top Rated'))
        if mexico:
            html = '<input placeholder="Buscar" value="lace">'
        html += (f'<select aria-label="{sort}"><option>{popular}</option><option>{rated}</option></select>'
                 '<div class="product-list-v2__section"><div class="product-list">')
    else:
        html += '<div class="ui-search-layout">'
    for n in range(101, 121):
        tag = 'bs-product-card product-list__item' if shein else 'ui-search-layout__item'
        href = (f'https://{host}/Lace-p-{n}.html' if shein else
                f'https://articulo.mercadolibre.com.mx/MLM-{n}-lace-_JM')
        html += f"""<div class="{tag}" style="height:170px"><a href="{href}" style="display:block">
            <img alt="lace" style="width:60px;height:85px;display:block"
                class="crop-image-container__img poly-component__picture">
            <h2 style="margin:0">Lace {n}</h2></a><span class="bs-product-card__sales-label">{sales}</span></div>"""
    if mexico:
        html += ('<div class="bs-product-card product-list__item">'
                 '<a href="https://us.shein.com/Dress-p-456.html">Dress</a></div>')
    page.route('**/*', lambda route: route.fulfill(content_type='text/html; charset=utf-8', body=html + '</div></div>')
               if route.request.is_navigation_request() else route.abort())
    page.goto(url + '#odoo-detail-link=' + 'a' * 32)
    # Substitute the native bridge and expose the isolated button to Playwright.
    page.evaluate("""() => {
        const attach = Element.prototype.attachShadow;
        Element.prototype.attachShadow = function() { return attach.call(this, {mode:'open'}); };
        window.chrome ||= {};
        window.chrome.runtime = {onMessage:{addListener(){}}, sendMessage:async (msg) => {
            if (msg.attempt !== 'a'.repeat(32)) throw Error('owner changed');
            if (msg.operation === 'detail_link_target')
                return {ok:true, epoch:window.sortCode, target:{query:'lace', keyword_sort:window.sortCode}};
            window.result = msg.data;
            return {ok:true};
        }};
    }""")
    for script in scripts:
        page.add_script_tag(path=str(folder / script))
    for code in (('popular', 'rated') if shein else ('default',)):
        page.evaluate('code => {window.sortCode = code; window.result = null;}', code)
        if code == 'rated':
            page.locator('select').select_option(label=rated)
            page.evaluate("history.pushState(null, '', '?sort=8&source=sort&sourceStatus=1&page=1&force_suggest=1')")
            assert '#' not in page.url
            page.evaluate("location.hash = 'odoo-detail-link=' + 'a'.repeat(32)")
            page.locator('.product-list').evaluate('(list) => list.replaceWith(list.cloneNode(true))')
        page.get_by_text('采集搜索首页').click()
        page.wait_for_function("""() => window.result ||
            document.querySelector('aside')?.shadowRoot?.textContent.includes('采集失败')""", timeout=25000)
        result = page.evaluate('window.result')
        assert result, page.locator('aside').evaluate('e => e.shadowRoot.textContent')
        assert result['href'] == page.url
        assert result['sort'] == code and result['page'] == 1 and result['complete']
        assert len(result['cards']) == 20 and all(c['sales_text'] == sales for c in result['cards'])
        if shein:
            assert all(c['url'].startswith(f'https://{host}/') for c in result['cards'])
        print(url, code, len(result['cards']), flush=True)
    page.close()


if __name__ == '__main__':
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        try:
            exercise(chromium, False)
            exercise(chromium, True)
            exercise(chromium, True, mexico=True)
        finally:
            chromium.close()
