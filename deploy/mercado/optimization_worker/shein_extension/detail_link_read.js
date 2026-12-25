// Called only after the reader found one gallery but no usable current image.
// A video elsewhere on the page or in a neighboring slide must not trigger a click.
function sheinVideoStartPhoto(doc, visible) {
    if ([...doc.querySelectorAll('.big-picture')].some(visible)) return;
    const lists = [...doc.querySelectorAll('ul.one-picture__thumbs')].filter(visible);
    if (lists.length !== 1) return;
    const gallery = lists[0].closest(SHEIN_MAIN_GALLERY);
    if (!gallery || !visible(gallery)) return;
    const active = [...lists[0].querySelectorAll(':scope > li.thumbs-picture__column-active')].filter(visible);
    if (active.length) {
        if (active.length !== 1 || !active[0].querySelector('.thumbs-video')) return;
    } else {
        const centered = [...gallery.querySelectorAll('video, [class*="video-player"] img')].some(el => {
            const box = el.getBoundingClientRect();
            return visible(el) && box.width >= 150 && box.height >= 150 &&
                el.closest('.simple-swiper__container') && sheinSlideCentered(el, box);
        });
        if (!centered) return;
    }
    return sheinPhotoOrder(doc, visible, 1)?.[0];
}

// Invoked inside a dedicated product tab with the existing extension gallery readers.
async function readDetailLink(target, report = () => {}) {
    const productLevel = target.garment || target.capture_mode === 'current_gallery';
    const visible = el => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
    const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
    const wait = async (read, timeout = 12000) => {
        let last;
        for (const end = Date.now() + timeout; Date.now() < end; ) {
            try { const value = read(); if (value) return value; }
            catch (error) { last = error; }
            await sleep(250);
        }
        throw last || Error('详情页或图库尚未就绪');
    };
    const firstText = selector => [...document.querySelectorAll(selector)].find(visible)?.innerText?.trim();
    report('title');
    const title = await wait(() => firstText('h1') || firstText('[role="heading"][aria-level="1"]') || (target.platform === 'shein-us' && document.title.includes(' | SHEIN') && document.title.split(' | SHEIN')[0].trim()));
    const href = location.href;
    let observation, evidence;
    let listing = '';
    if (target.platform === 'shein-us') {
        report('initial');
        const checkProduct = () => {
            const canonical = document.querySelector('link[rel="canonical"]')?.href;
            const matches = url => new URL(url).pathname.endsWith('-p-' + target.item + '.html');
            if (!matches(href) || (canonical && !matches(canonical)))
                throw Error('页面声明的商品与目标不一致');
        };
        checkProduct();
        const read = () => readVisibleGallery(target.platform, document, visible);
        const observe = () => {
            if (location.href !== href) throw Error('采集期间详情链接已变化');
            const page = read();
            if (productLevel) {
                if (page.variantUnverified) page.variation = [];
                page.variantUnverified = false;
                page.productLevel = true;
            }
            const active = [...document.querySelectorAll(
                'ul.one-picture__thumbs > li.thumbs-picture__column-active,ul.big-picture__thumbs > li.thumbs-picture__column-active'
            )].filter(visible);
            if (active.length === 1) page.activeThumbnail = active[0].querySelector('img')?.currentSrc;
            return SheinDirectGallery.collect(target.platform + ':' + target.item, href, page);
        };
        const select = thumbnail => {
            const items = [...document.querySelectorAll('ul.one-picture__thumbs > li,ul.big-picture__thumbs > li')]
                .filter(el => visible(el) && !el.querySelector('.thumbs-video') &&
                    el.querySelector('img')?.currentSrc === thumbnail);
            if (items.length !== 1 || items[0].closest('a[href]')) throw Error('所选款式的缩略图顺序已变化');
            const thumb = items[0];
            thumb.scrollIntoView({block:'nearest'});
            thumb.dispatchEvent(new MouseEvent('mouseover',{bubbles:true}));
            thumb.dispatchEvent(new MouseEvent('mouseenter'));
            thumb.querySelector('img').dispatchEvent(new MouseEvent('mouseenter'));
            thumb.click();
        };
        // As in the independent gallery reader, confirm two consecutive
        // observations before locking the order. Lazy mounting can expose
        // only the first thumbnail while the product is still loading.
        let previous, switchedVideo = false;
        const initial = await wait(() => {
            const before = previous;
            previous = undefined;
            let frame;
            try {
                frame = observe();
            } catch (error) {
                if (!/^gallery_(thumbnail_only|image_not_loaded)\b/.test(error.message)) throw error;
                const first = sheinVideoStartPhoto(document, visible);
                if (!first) throw error;
                if (switchedVideo) {
                    error.diagnostic = 'video_switch_stuck';
                    throw error;
                }
                checkProduct();
                select(first);
                switchedVideo = true;
                report('initial', 0, 0, 'video_to_photo');
                return;
            }
            previous = JSON.stringify(frame);
            return before === previous && frame;
        });
        observation = await SheinDirectGallery.walk(initial, observe, select, sleep, {retrySelection:true, report});
        report('confirm', 0, initial.photos.length);
        const final = observe();
        if (initial.variant !== final.variant || final.current !== observation.photos.at(-1).source ||
            JSON.stringify(initial.photos.map(p=>p.thumbnail)) !== JSON.stringify(final.photos.map(p=>p.thumbnail)))
            throw Error('采集期间款式或图库已变化');
        if (!productLevel) evidence = sheinColorEvidence(target, observation, visible);
    } else {
        const readListing = () => {
            const ids = new Set();
            for (const el of document.querySelectorAll('.ui-pdp-container form input[name=item_id], meta[itemprop=sku], meta[property="al:android:url"], meta[property="al:ios:url"]')) {
                const value = el.value || el.content || '';
                const match = /(?:^|[/?=&:])(MLM\d+)(?:$|[/?&#])/i.exec(value);
                if (match) ids.add(match[1].toUpperCase());
            }
            const path = /\/(MLM)-?(\d+)(?:-|\/|$)/i.exec(location.pathname);
            if (path) ids.add('MLM'+path[2]);
            if (ids.size > 1) throw Error('当前刊登身份存在冲突');
            return [...ids][0] || '';
        };
        listing = readListing();
        if (target.listing && listing !== target.listing) throw Error('指定刊登未匹配，请核对页面卖家与刊登');
        const figure = await wait(() => [...document.querySelectorAll('.ui-pdp-gallery__figure img.ui-pdp-gallery__figure__image')].find(visible));
        figure.click();
        const read = () => ({...readVisibleGallery(target.platform, document, visible, {includeVideo:true}),page_url:href});
        await wait(() => read().sourceArea === 'viewer');
        observation = await MercadoDirectGallery.walk(target.item, href, read,
            (before,dir) => moveVisibleGallery(document,visible,read(),before,dir),sleep);
        if (readListing() !== listing) throw Error('采集期间刊登已变化');
        if (!JSON.parse(observation.variant)[2].length && document.querySelector('.ui-pdp-variations, .ui-pdp-outside_variations'))
            throw Error('有多个规格，当前选中规格无法核对');
    }
    if (location.href !== href) throw Error('采集期间详情链接已变化');
    const selected = JSON.parse(observation.variant)[2];
    // A URL option alone is not evidence that the page applied it.
    for (const [,value] of productLevel ? [] : target.selectors) {
        if (!evidence && !selected.some(text => text.toLowerCase().split(/[:：]/).at(-1).trim() === value.toLowerCase()))
            throw Error('无法从页面核对链接指定的规格');
    }
    report('metadata', 0, observation.photos.length);
    const metadata = {title};
    const sizes = [...document.querySelectorAll('.product-intro__size [role="radio"], [data-testid="size-selector"] [role="radio"], .ui-pdp-variations [aria-label^="Talla"]')]
        .filter(visible).map(el => (el.innerText || el.getAttribute('aria-label') || '').trim()).filter(Boolean);
    if (sizes.length) metadata.available_sizes = [...new Set(sizes)].slice(0, 100);
    const price = SheinHomeSales.productPrice(document,visible);
    const reviews = SheinHomeSales.productReviews(document,visible);
    const rating = SheinHomeSales.productRating(document,visible);
    const sold = firstText('.product-intro__head-sales, .product-intro__head-sold, [data-testid="product-sales"]')
        || firstText('.product-intro__head')?.match(/(?:^|\s)([\d.,]+[km]?\+?\s+sold)\b/i)?.[1];
    if (price) metadata.price_display = 'USD ' + price.amount;
    else {
        const display = firstText('#productMainPriceId, .product-intro__head-mainprice, .product-price-current');
        if (display) metadata.price_display = display;
    }
    if (reviews) metadata.reviews_display = reviews;
    if (rating) metadata.rating_display = rating;
    if (sold && /sold/i.test(sold)) metadata.sold_display = sold;
    const receipt = {observation, metadata, listing, href};
    if (evidence) receipt.color_evidence = evidence;
    return receipt;
}

// The product group binds the page URL, colour and ordered thumbnails to
// its size variants. Colour controls may still offer other colourways.
function sheinColorEvidence(target, observation, visible) {
    const group = sheinProductGroup(document);
    const thumbnails = observation.photos.map(p => p.thumbnail);
    const name = singleGalleryColor(group, thumbnails);
    const labels = JSON.parse(observation.variant)[2];
    if (!name || !labels.includes('Color: ' + name)) return;
    const images = observation.photos.map(p => p.source);
    // ProductGroup can enumerate only sizes of the default colour, even
    // before a multi-colour picker mounts. Never invent a swatch from it.
    const controls = [...document.querySelectorAll(
        '.product-intro__color [role="radio"], .product-intro__color-block, ' +
        '[data-testid="color-selector"] [role="radio"], ' +
        '.main-sales-attr__header:has(h2.color-block) [role="radio"]')];
    const options = [];
    let selected;
    for (const el of controls) {
        const value = (el.getAttribute('aria-label') || el.title || el.innerText).replace(/^colou?r\s*:\s*/i,'').trim();
        const count = el.getAttribute('aria-setsize');
        if (!value || (count && Number(count) !== controls.length)) return;
        const option = {id:el.dataset.colorId || '',name:value,sku_ids:[],spec_ids:[]};
        options.push(option);
        const img = el.querySelector('img');
        const active = el.matches('[aria-checked="true"],.product-intro__color-block_active');
        if (active) {
            if (selected || !visible(el) || value !== name || (el.dataset.goodsId && el.dataset.goodsId !== target.item)) return;
            if (img && !singleGalleryColor(group, [img.currentSrc, ...thumbnails.slice(1)])) return;
            selected = option;
        } else if (img && images.includes(img.currentSrc)) return;
    }
    if (!selected) return;
    const size = labels.find(label => label.startsWith('Size: '))?.slice(6);
    const variants = group.hasVariant.filter(v => !size || v.size === size);
    if (!variants.length) return;
    selected.sku_ids = variants.map(v => v.sku).filter(s => typeof s === 'string' && s.trim());
    const explicit = target.selectors.some(([key]) => /^color(?:_id)?$|^sku(?:_id|_code)?$/i.test(key));
    // A selector can render just its active swatch before loading the rest.
    if (!explicit && (options.length > 1 || controls[0].getAttribute('aria-setsize') !== '1')) return;
    for (const [key,value] of target.selectors) {
        switch (key.toLowerCase()) {
            case 'color': if (value !== name) return; break;
            case 'color_id': if (value !== selected.id) return; break;
            case 'size': if (value !== size) return; break;
            case 'sku': case 'sku_id': case 'sku_code':
                if (!selected.sku_ids.includes(value)) return;
                break;
            default: return;
        }
    }
    return {item:target.item, listing:'', selected_id:selected.id, selected_name:name,
        options, matched_selectors:target.selectors, images};
}
