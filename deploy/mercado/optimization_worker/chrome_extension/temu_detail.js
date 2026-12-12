'use strict';

// Temu exposes the main gallery as numbered radio controls. Never scan the
// recommendation grid, reviews or arbitrary images for additional photos.
async function readDetailLink(target) {
    const href = location.href;
    const url = new URL(href);
    const item = url.pathname.match(/-g-(\d+)\.html\/?$/)?.[1] || url.searchParams.get('goods_id');
    if (url.origin !== 'https://www.temu.com' || target.platform !== 'temu' || item !== target.item ||
        !target.selectors.every(([key,value]) => url.searchParams.get(key) === value)) {
        throw Error('Temu 商品或规格已变化');
    }
    const label = el => el.getAttribute('aria-label') || el.alt || '';
    const position = el => label(el).match(/^(?:Product image|Imagen del producto|商品图片?)\s*(\d+)\s*(?:of|de|\/)\s*(\d+)$/i);
    const controls = [...document.querySelectorAll('[role="radio"],input[type="radio"]')]
        .filter(el => position(el) && el.getClientRects().length);
    const title = document.querySelector('h1')?.innerText.trim().split('\n').filter(Boolean).at(-1);
    if (!title || !controls.length || controls.length > 100 ||
        controls.some((el,i) => +position(el)[1] !== i+1 || +position(el)[2] !== controls.length)) {
        throw Error('Temu 商品标题或主图序号不完整');
    }
    const original = img => {
        const src = (img.currentSrc || img.src || '').split('?')[0];
        if (!/^https:\/\/img\.kwcdn\.com\/product\/[\w/-]+\.(jpg|jpeg|webp|png)$/.test(src)) {
            throw Error('Temu 原图地址无法核验');
        }
        return src;
    };
    const images = [];
    for (const control of controls) {
        if (location.href !== href || !control.isConnected) throw Error('Temu 商品页已变化');
        const thumb = control.querySelector('img') || (control.matches('img') ? control : null);
        if (thumb?.src?.includes('kwcdn.com/product/')) {
            images.push(original(thumb));
            continue;
        }
        control.click();
        let main;
        for (let step=0; step<30; step++) {
            await new Promise(resolve => setTimeout(resolve,100));
            main = [...document.querySelectorAll('img[alt],img[aria-label]')].find(img =>
                label(img) === label(control) && img.width >= 200 && img.complete && img.naturalWidth);
            if (main) break;
        }
        if (!main) throw Error('Temu 商品大图未加载');
        images.push(original(main));
    }
    const first = url.searchParams.get('top_gallery_url');
    if (location.href !== href || (first && first !== images[0]) || new Set(images).size !== images.length) {
        throw Error('Temu 规格首图或图片顺序不匹配');
    }
    return {href, metadata:{title}, listing:'', observation:{item, selectors:target.selectors, images}};
}
