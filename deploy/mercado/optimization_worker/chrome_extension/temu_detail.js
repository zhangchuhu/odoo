'use strict';

// Temu exposes the main gallery as numbered radio controls. Never scan the
// recommendation grid, reviews or arbitrary images for additional photos.
async function readDetailLink(target) {
    const currentGallery = target.capture_mode === 'current_gallery';
    const href = location.href;
    const url = new URL(href);
    const item = url.pathname.match(/-g-(\d+)\.html\/?$/)?.[1] || url.searchParams.get('goods_id');
    if (url.origin !== 'https://www.temu.com' || target.platform !== 'temu' || item !== target.item ||
        !target.selectors.every(([key,value]) => url.searchParams.get(key) === value)) {
        throw Error('Temu 商品或规格已变化');
    }
    const label = el => el.getAttribute('aria-label') || el.alt || '';
    const position = el => label(el).match(/^(?:Product image|Imagen del producto|商品图片?)\s*(\d+)\s*(?:of|de|\/)\s*(\d+)$/i);
    const readControls = () => [...document.querySelectorAll('[role="radio"],input[type="radio"]')]
        .filter(el => position(el) && el.getClientRects().length);
    const controls = readControls();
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
    const selection = !target.garment && !currentGallery && temuColorSelection();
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
    if (currentGallery) {
        const final = readControls();
        if (final.length !== controls.length || final.some((el,i) => {
            const thumb = el.querySelector('img');
            return el !== controls[i] || +position(el)[1] !== i+1 || +position(el)[2] !== final.length ||
                (thumb?.src?.includes('kwcdn.com/product/') && original(thumb) !== images[i]);
        })) throw Error('采集期间图库已变化');
    }
    const first = !target.garment && url.searchParams.get('top_gallery_url');
    // A Temu video poster can also be the selected colour's lead photo.
    // Require independent evidence from both controls before adding it.
    if (first && !images.includes(first) && images.length < 100) {
        const visible = [...document.querySelectorAll('[role="radio"]')]
            .filter(el => el.getClientRects().length);
        const videos = visible.filter(el => /^(?:Product video|Video del producto) 1 (?:of|de) 1$/i.test(label(el)));
        const matches = el => {
            const img = el.querySelector('img');
            return img && (img.currentSrc || img.src || '').split('?')[0] === first && original(img) === first;
        };
        const variants = visible.filter(el => el.getAttribute('aria-checked') === 'true' &&
            label(el) && !position(el) && !videos.includes(el) && matches(el));
        if (videos.length === 1 && matches(videos[0]) && variants.length === 1) {
            images.unshift(first);
        }
    }
    if (location.href !== href || (!currentGallery && first && first !== images[0]) || new Set(images).size !== images.length) {
        throw Error(currentGallery ? '采集期间图库已变化或图片重复' : 'Temu 规格首图或图片顺序不匹配');
    }
    const heading = document.querySelector('h1');
    const clean = heading.cloneNode(true);
    clean.querySelectorAll('button,[role="button"]').forEach(node => node.remove());
    const metadata = {title:clean.textContent.trim() || title};
    // Limit evidence to the product section before variants and the review header.
    const lines = document.body.innerText.split(heading.innerText).at(-1);
    const summary = lines.split(/\b(?:Color|Colour|Size|Talla|Cantidad|Qty|Add to cart|Product details|Explore your interests)\b/i)[0].slice(0,1200);
    const price = summary.match(/(?:MX\$|US\$|\$|€|£)\s*[\d,.]+/)?.[0];
    const sold = summary.match(/\+?[\d.,]+[KM]?\+?\s+(?:sold|vendid[oa]s?)\b/i)?.[0];
    const rating = [...document.querySelectorAll('[aria-label]')].find(el =>
        el.getClientRects().length && (heading.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING)
        && /^[0-5](?:[.,]\d+)? (?:out of 5 stars|out of five stars|de 5 estrellas)/i.test(el.getAttribute('aria-label')));
    const reviews = lines.split(/Product details|Explore your interests|Detalles del producto/i)[0]
        .match(/(?:^|\n)\s*([\d.,]+[KM]?\+?)\s+(?:reviews?|reseñas?|opiniones)\s*(?:\n|$)/i)?.[1];
    if (price) metadata.price_display = price;
    if (sold) metadata.sold_display = sold;
    if (rating) metadata.rating_display = rating.getAttribute('aria-label').split(' ')[0];
    if (reviews) metadata.reviews_display = reviews;
    const receipt = {href, metadata, listing:'', observation:{item, selectors:target.selectors, images}};
    if (target.garment || currentGallery) {
        const color = lines.match(/(?:^|\n)\s*(?:Colou?r|颜色)\s*[:：][ \t]*([^\n]{1,80})(?:\n|$)/i)?.[1].trim();
        if (color) metadata.color_name = color;
        if (currentGallery && !color) {
            const selected = [...document.querySelectorAll('[role="radiogroup"][aria-label="Color" i] [role="radio"][aria-checked="true"]')]
                .filter(el => el.getClientRects().length);
            if (selected.length === 1 && label(selected[0])) metadata.color_name = label(selected[0]);
        }
        return receipt;
    }
    const evidence = temuColorEvidence(target,images,selection);
    if (evidence) receipt.color_evidence = evidence;
    return receipt;
}

// Some storefronts put "Color: <em>…</em>" immediately before the
// swatches. No platform ID is exposed on those controls. Keep the name
// as identity and require an independent match to the linked cover.
function temuCaptionSelection() {
    const captions = [...document.querySelectorAll('span > em')].filter(el =>
        el.getClientRects().length && /^(?:colou?r|颜色)\s*[:：]\s*$/i.test(
            el.parentElement.textContent.trim().slice(0, -el.textContent.trim().length)));
    if (captions.length !== 1) return;
    const caption = captions[0];
    const name = caption.textContent.trim();
    let heading = caption.parentElement;
    while (heading && !heading.nextElementSibling) heading = heading.parentElement;
    const group = heading?.nextElementSibling;
    if (!name || !group || heading.innerText.trim() !== caption.parentElement.innerText.trim()) return;
    const radios = [...group.querySelectorAll('[role="radio"]')];
    if (radios.length < 2 || radios.some(el => el.parentElement !== group)) return;
    const options = [], covers = [];
    let index = -1;
    for (const radio of radios) {
        const label = radio.getAttribute('aria-label')?.trim();
        const checked = radio.getAttribute('aria-checked');
        const img = radio.querySelector('img');
        if (!label || !radio.getClientRects().length || !['true', 'false'].includes(checked) ||
            radio.matches('[data-spec-id],[data-spec-gallery-id],[data-sku-id]') ||
            (radio.hasAttribute('aria-setsize') && Number(radio.getAttribute('aria-setsize')) !== radios.length) ||
            !img?.complete || !img.naturalWidth || img.alt.trim() !== label) return;
        const cover = img.currentSrc.split('?')[0];
        if (!/^https:\/\/img\.kwcdn\.com\/product\/[\w/-]+\.(jpg|jpeg|webp|png)$/.test(cover) ||
            covers.includes(cover) || options.some(opt => opt.name === label)) return;
        if (checked === 'true') {
            if (index !== -1 || label !== name) return;
            index = options.length;
        }
        covers.push(cover);
        options.push({name:label, id:'', spec_ids:[], sku_ids:[]});
    }
    if (index >= 0) return {options, covers, index, captionOnly:true};
}

// A gallery radio, a size radio and a colour radio can all be checked at
// once. Only a labelled colour group establishes the colour axis.
function temuColorSelection() {
    const groups = [...document.querySelectorAll('[role="radiogroup"]')];
    const groupLabel = el => el.getAttribute('aria-label') ||
        document.getElementById(el.getAttribute('aria-labelledby'))?.textContent || '';
    const colors = groups.filter(el => /^(?:colou?r|颜色)\s*[:：]?$/i.test(groupLabel(el).trim()));
    const sizes = groups.filter(el => /^(?:size|talla|尺码)\s*[:：]?$/i.test(groupLabel(el).trim()));
    if (!colors.length) return temuCaptionSelection();
    if (colors.length !== 1 || sizes.length > 1) return;
    const radios = [...colors[0].querySelectorAll('[role="radio"],input[type="radio"]')];
    const checked = el => el.checked || el.getAttribute('aria-checked') === 'true';
    const selected = radios.filter(checked);
    if (selected.length !== 1 || !selected[0].getClientRects().length) return;
    const size = sizes[0] ? [...sizes[0].querySelectorAll('[role="radio"],input[type="radio"]')].filter(checked) : [];
    if (size.length > 1) return;
    const options = [], covers = [];
    for (const radio of radios) {
        const count = radio.getAttribute('aria-setsize');
        if ((count || radios.length === 1) && Number(count) !== radios.length) return;
        const {specId, specGalleryId, skuId} = radio.dataset;
        const name = radio.getAttribute('aria-label') || radio.innerText.trim();
        const img = radio.querySelector('img');
        if (!name || !img?.complete || !img.naturalWidth || !/^\d+$/.test(specId)) return;
        covers.push(img.currentSrc.split('?')[0]);
        options.push({name, id:specId, spec_ids:[specId,specGalleryId].filter(Boolean), sku_ids:skuId ? [skuId] : []});
    }
    return {options, covers, index:radios.indexOf(selected[0]), size:size[0]?.dataset.specId};
}

function temuColorEvidence(target, images, initial) {
    if (!initial || JSON.stringify(initial) !== JSON.stringify(temuColorSelection())) return;
    const {options, covers, index, size} = initial;
    const selected = options[index];
    if (covers[index] !== images[0] || covers.some((url,i) => i !== index && images.includes(url))) return;
    const selectors = Object.fromEntries(target.selectors);
    const specs = selectors.spec_ids?.split(',') || [];
    if (initial.captionOnly) {
        // The same URL was checked before and after gallery extraction.
        // Associate only this cover-bound link's spec, never a size or SKU.
        if (!selectors.spec_id || !selectors.spec_gallery_id || selectors.sku_id ||
            selectors.top_gallery_url !== covers[index] ||
            (specs.length && !specs.includes(selectors.spec_id))) return;
        selected.spec_ids = [selectors.spec_id, selectors.spec_gallery_id];
        return {item:target.item, listing:'', selected_id:'', selected_name:selected.name,
            options, matched_selectors:target.selectors, images};
    }
    if ((selectors.spec_id && selectors.spec_id !== selected.id) ||
        (selectors.spec_gallery_id && selectors.spec_gallery_id !== selected.spec_ids[1]) ||
        (specs.length && (!specs.includes(selected.id) || specs.some(v => v !== selected.id && v !== size))) ||
        (selectors.sku_id && !selected.sku_ids.includes(selectors.sku_id))) return;
    if (options.length > 1 && !selectors.spec_id && !specs.length && !selectors.spec_gallery_id && !selectors.sku_id) return;
    return {item:target.item, listing:'', selected_id:selected.id, selected_name:selected.name,
        options, matched_selectors:target.selectors, images};
}
