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

    extractor = (Path(__file__).parent / 'chrome_extension/home_suggestions.js').read_text()
    with sync_playwright() as api:
        browser = api.chromium.launch(channel='chrome', headless=False, timeout=remaining())
        try:
            page = browser.new_page(locale='es-MX')
            page.goto('https://www.mercadolibre.com.mx/', wait_until='domcontentloaded', timeout=remaining())
            box = page.locator('input[name=as_word],input.nav-search-input').first
            box.click(timeout=remaining())
            box.press_sequentially(prefix, delay=40, timeout=remaining())
            script = """(prefix) => {
                if(location.origin !== 'https://www.mercadolibre.com.mx') return false;
                const input=document.activeElement;
                const visible=e=>e.getClientRects().length>0 && getComputedStyle(e).visibility==='visible';
                const data=globalThis.HomeSuggestions.extractSuggestions(document,input,prefix,visible);
                const list=document.getElementById(input.getAttribute('aria-controls'));
                const opts=[...(list?.querySelectorAll('[role=option]')||[])].filter(visible);
                data.suggestions=data.suggestions.filter(r=>!opts[r.position-1].matches('[data-type=last_search],.sb-suggestions__item--visited') && r.text.toLowerCase()!==prefix.toLowerCase());
                return data.suggestions.length && data;
            }"""
            page.evaluate(extractor)
            try:
                return page.wait_for_function(script, arg=prefix, timeout=remaining()).json_value()
            except TimeoutError:
                return {'state': 'unavailable', 'suggestions': []}
        except Error:
            return {'state': 'page_unavailable', 'suggestions': []}
        finally:
            browser.close()


if __name__ == '__main__':
    print(json.dumps(read(sys.argv[1], float(sys.argv[2]))))
