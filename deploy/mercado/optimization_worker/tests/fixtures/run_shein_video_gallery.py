"""Offline SHEIN product DOM, including the video-first layout seen in #37/#38."""
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

EXT = Path(__file__).resolve().parents[2] / 'shein_extension'
CDN = 'https://img.ltwebstatic.com/'
HTML = f"""
<h1>Dress</h1>
<section class="main-picture">
  <ul class="one-picture__thumbs">
    <li class="thumbs-picture__column-active"><span class="thumbs-video">Video</span></li>
    <li><img src="{CDN}first_thumb.jpg"></li>
    <li><img src="{CDN}next_thumb.jpg"></li>
  </ul>
  <div class="simple-swiper__container" style="width:350px;height:450px;overflow:hidden">
    <div class="video-player"><img src="{CDN}poster.jpg" width="350" height="450"></div>
    <img src="{CDN}first.jpg" width="350" height="450">
    <img src="{CDN}next.jpg" width="350" height="450">
  </div>
</section>
<script>
const list = document.querySelector('ul'), slides = document.querySelector('.simple-swiper__container');
const clicks = [], steps = [];
function show(index) {{
  Array.from(list.children).forEach((el,i)=>el.classList.toggle('thumbs-picture__column-active', i===index));
  Array.from(slides.children).forEach((el,i)=>el.style.display=i<index?'none':'block');
}}
Array.from(list.children).forEach((el,i)=>el.onclick=()=>{{
  clicks.push(i);
  if (!window.stuck) show(i);
}});
</script>"""
IMAGE = '<svg xmlns="http://www.w3.org/2000/svg" width="900" height="1200"/>'


def product_page(browser):
    page = browser.new_page()
    page.route('**/*', lambda r: r.fulfill(content_type='text/html', body=HTML)
               if r.request.is_navigation_request() else r.fulfill(content_type='image/svg+xml', body=IMAGE))
    page.goto('https://us.shein.com/Dress-p-123.html#odoo-detail-link=' + 'a'*32)
    return page


def check_panel(browser):
    page = product_page(browser)
    page.evaluate('''() => {
        window.receipts = [];
        window.chrome ||= {};
        window.chrome.runtime = {onMessage:{addListener(){}}, sendMessage:async msg => {
            if (msg.operation === 'detail_link_target')
                return {ok:true, epoch:'b'.repeat(32), target:{platform:'shein-us',item:'123',capture_mode:'current_gallery'}};
            if (msg.operation === 'detail_link_diagnostic') steps.push(msg.data.code);
            if (msg.operation === 'detail_link_receipt') receipts.push(msg.data.observation.photos.map(p=>p.source));
            return {ok:true};
        }};
        const attach = Element.prototype.attachShadow;
        Element.prototype.attachShadow = function() { return attach.call(this, {mode:'open'}); };
    }''')
    for script in json.loads((EXT/'manifest.json').read_text())['content_scripts'][0]['js']:
        page.add_script_tag(path=EXT / script)
    page.get_by_text('采集此商品到爆款图库').click()
    page.get_by_text('已回传当前商品原图清单').wait_for(timeout=10000)
    assert page.evaluate('steps.filter(s=>s==="video_to_photo").length') == 1
    assert page.evaluate('receipts') == [[CDN+'first.jpg', CDN+'next.jpg']]
    page.close()
    print('manifest and panel receipt OK', flush=True)


def check(browser, name, setup='', *, success=False, switch=False, error_after_click=None):
    page = product_page(browser)
    for script in ('gallery_visible.js', 'direct_gallery.js', 'home_sales.js', 'detail_link_read.js'):
        page.add_script_tag(path=EXT / script)
    if setup:
        page.evaluate('() => {' + setup + '}')
    result = page.evaluate("""async () => {
        let now = 0;
        Date.now = () => now;
        window.setTimeout = (cb, ms) => { now += ms; cb(); };
        const target = {platform:'shein-us',item:'123',capture_mode:'current_gallery'};
        try {
            const receipt = await readDetailLink(target, (...step)=>steps.push(step));
            return {clicks, steps, photos:receipt.observation.photos.map(p=>p.source)};
        } catch (error) { return {clicks, steps, error:error.message, code:error.diagnostic}; }
    }""")
    page.close()
    if success:
        assert result.get('photos') == [CDN+'first.jpg', CDN+'next.jpg'], (name, result)
    else:
        assert 'error' in result and 'photos' not in result, (name, result)
    if error_after_click:
        assert error_after_click in result['error'] and result['clicks'] == [1], (name, result)
    else:
        assert result['clicks'] == ([1] if switch else []) + ([1, 2] if success else []), (name, result)
    assert result['steps'].count(['initial', 0, 0, 'video_to_photo']) == int(switch), (name, result)
    if switch and not success:
        assert result.get('code') == 'video_switch_stuck', result
    print(name, 'OK', flush=True)


if __name__ == '__main__':
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            check(browser, 'active video', success=True, switch=True)
            check(browser, 'centered video without active class', 'list.firstElementChild.className=""',
                  success=True, switch=True)
            check(browser, 'already on photo', 'show(1)', success=True)
            check(browser, 'identical thumbnails select distinct slides after a video', """
                const [first, second] = list.querySelectorAll("img");
                Object.defineProperty(second, "currentSrc", {get:() => first.currentSrc});
            """, success=True, switch=True)
            check(browser, 'refreshed thumbnails at each read', """
                show(1);
                let generation = 0;
                for (const [i,img] of list.querySelectorAll("img").entries()) {
                    Object.defineProperty(img,"currentSrc",{get:() =>
                        "https://img.sheincdn.com/thumb/" + i + "-" + generation++ + ".webp"});
                }
            """, success=True)
            check(browser, 'viewer shares URLs with background gallery', """
                show(1);
                const background = list.cloneNode(true);
                document.querySelector("section").prepend(background);
                const viewer = document.createElement("div");
                viewer.className = "big-picture";
                document.body.append(viewer);
                list.className = "big-picture__thumbs";
                viewer.append(list, slides);
            """, success=True)
            check(browser, 'product changes during walk', """
                show(1);
                list.children[1].addEventListener("click", () => {
                    const canonical=document.createElement("link");
                    canonical.rel="canonical";
                    canonical.href="/Dress-p-999.html";
                    document.head.append(canonical);
                });
            """, error_after_click='商品与目标不一致')
            check(browser, 'missing photo during walk', """
                show(1);
                list.children[1].addEventListener("click", () => list.children[2].remove());
            """, error_after_click='图库已变化')
            check(browser, 'ignored click', 'window.stuck=true', switch=True)
            check(browser, 'video only', 'list.children[2].remove();list.children[1].remove()')
            check(browser, 'two galleries', 'document.body.append(document.querySelector("section").cloneNode(true))')
            check(browser, 'link thumbnail', 'list.children[1].innerHTML="<a href=\'/\'>"+list.children[1].innerHTML+"</a>"')
            check(browser, 'wrong product', 'history.replaceState(null,"","/Dress-p-999.html")')
            check(browser, 'small photo', 'show(1); slides.children[1].width=90')
            check(browser, 'off-center poster', 'list.firstElementChild.className=""; slides.firstElementChild.style.marginTop="500px"')
            check(browser, 'ambiguous thumbnails', 'list.after(list.cloneNode(true))')
            check(browser, 'open viewer', 'document.body.insertAdjacentHTML("beforeend","<div class=big-picture>viewer</div>")')
            check_panel(browser)
        finally:
            browser.close()
