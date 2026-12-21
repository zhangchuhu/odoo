"""Read one dropdown in an isolated Chrome session; requires playwright==1.57.0."""
import json
from pathlib import Path
import sys
import time

from playwright.sync_api import Error, TimeoutError, sync_playwright


def read(prefix, seconds):
    deadline = time.monotonic() + seconds

    def remaining():
        return max(1, int((deadline - time.monotonic()) * 1000))

    from optimization_worker.domain import PLURAL_WORDS
    extractor = (Path(__file__).parent / 'chrome_extension/home_suggestions.js').read_text()
    with sync_playwright() as api:
        browser = api.chromium.launch(channel='chrome', headless=False, timeout=remaining())
        try:
            page = browser.new_page(locale='es-MX')
            page.goto('https://www.mercadolibre.com.mx/', wait_until='domcontentloaded', timeout=remaining())
            box = page.locator('input[name=as_word],input.nav-search-input').first
            box.click(timeout=remaining())
            box.press_sequentially(prefix, delay=40, timeout=remaining())
            script = r"""(prefix) => {
                if(location.origin !== 'https://www.mercadolibre.com.mx') return false;
                const input=document.activeElement;
                const visible=e=>e.getClientRects().length>0 && getComputedStyle(e).visibility==='visible';
                const words=s=>s.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g,'').trim().split(/\s+/).map(w=>globalThis.titlePluralWords[w]||w);
                const matches=(text,p)=>words(p).every((w,i)=>words(text)[i]===w);
                const data=globalThis.HomeSuggestions.extractSuggestions(document,input,prefix,visible,matches);
                const list=document.getElementById(input.getAttribute('aria-controls'));
                const opts=[...(list?.querySelectorAll('[role=option]')||[])].filter(visible);
                data.suggestions=data.suggestions.filter(r=>!opts[r.position-1].matches('[data-type=last_search],.sb-suggestions__item--visited') && r.text.toLowerCase()!==prefix.toLowerCase());
                if(data.suggestions.length) return data;
                if(input.matches('input.nav-search-input,input[name=as_word]') && input.value===prefix &&
                   input.getAttribute('aria-expanded')==='true' && list && list.getAttribute('aria-busy')!=='true')
                    return {state:'no_suggestions',suggestions:[]};
                return false;
            }"""
            page.evaluate(extractor)
            page.evaluate("(words)=>{globalThis.titlePluralWords=words}", PLURAL_WORDS)
            try:
                # Wait for actual suggestions before treating a rendered empty list as final.
                observed = "(prefix)=>{const data=(" + script + ")(prefix);return data && data.state==='observed' && data;}"
                return page.wait_for_function(observed, arg=prefix, timeout=remaining()).json_value()
            except TimeoutError:
                return page.evaluate(script, prefix) or {'state': 'browser_timeout', 'suggestions': []}
        except TimeoutError:
            return {'state': 'browser_timeout', 'suggestions': []}
        except Error:
            return {'state': 'page_unavailable', 'suggestions': []}
        finally:
            browser.close()


if __name__ == '__main__':
    try:
        result = read(sys.argv[1], float(sys.argv[2]))
    except TimeoutError:
        result = {'state': 'browser_timeout', 'suggestions': []}
    print(json.dumps(result))
