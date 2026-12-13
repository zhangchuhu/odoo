// Invoked inside a dedicated product tab with the existing extension gallery readers.
async function readDetailLink(target) {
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
    const title = await wait(() => firstText('h1'));
    const href = location.href;
    let observation;
    let searchColor = null;
    const selectedColor = () => {
        const swatches = [...document.querySelectorAll('.ui-pdp-outside_variations__thumbnails__item--SELECTED[aria-label]')]
            .filter(visible).filter(el => el.querySelector('img'));
        if (swatches.length !== 1) return null;
        const label = swatches[0].getAttribute('aria-label');
        if (!/, Seleccionado, .+/i.test(label)) return null;
        const img = swatches[0].querySelector('img');
        return {label, id:MercadoDirectGallery.imageId(img.currentSrc || img.src)};
    };
    let listing = '';
    if (target.platform === 'shein-us') {
        const canonical = document.querySelector('link[rel="canonical"]')?.href;
        if (canonical && !new URL(canonical).pathname.endsWith('-p-' + target.item + '.html'))
            throw Error('页面声明的商品与目标不一致');
        const read = () => readVisibleGallery(target.platform, document, visible);
        const memory = {};
        const observe = () => {
            const page = read();
            return SheinDirectGallery.collect(target.platform + ':' + target.item, href, page,
                page.rows.map(row => row.url), memory);
        };
        const initial = await wait(observe);
        const thumbs = [...document.querySelectorAll('ul.one-picture__thumbs > li')].filter(el =>
            visible(el) && el.querySelector('img') && !el.querySelector('.thumbs-video'));
        for (const photo of initial.photos) {
            if (observe().photos[photo.order]?.source) continue;
            const thumb = thumbs.find(el => el.querySelector('img').currentSrc === photo.thumbnail);
            if (!thumb) throw Error('所选款式的缩略图顺序已变化');
            thumb.click();
            await wait(() => observe().photos[photo.order]?.source);
        }
        observation = observe();
        if (initial.variant !== observation.variant ||
            JSON.stringify(initial.photos.map(p=>p.thumbnail)) !== JSON.stringify(observation.photos.map(p=>p.thumbnail)))
            throw Error('采集期间款式或图库已变化');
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
        if (target.selectors.some(([key]) => key.toLowerCase() === 'searchvariation')) {
            searchColor = selectedColor();
        }
        figure.click();
        const read = () => ({...readVisibleGallery(target.platform, document, visible, {includeVideo:true}),page_url:href});
        await wait(() => read().sourceArea === 'viewer');
        observation = await MercadoDirectGallery.walk(target.item, href, read,
            (before,dir) => moveVisibleGallery(document,visible,read(),before,dir),sleep);
        if (readListing() !== listing) throw Error('采集期间刊登已变化');
        if (!JSON.parse(observation.variant)[2].length && document.querySelector('.ui-pdp-variations, .ui-pdp-outside_variations'))
            throw Error('有多个规格，当前选中规格无法核对');
    }
    const productUrl = value => {
        const url = new URL(value);
        const fragment = new URLSearchParams(url.hash.slice(1));
        fragment.delete('gid');
        fragment.delete('pid');
        url.hash = fragment.toString();
        return url.href;
    };
    if (productUrl(location.href) !== productUrl(href)) throw Error('采集期间详情链接已变化');
    const selected = JSON.parse(observation.variant)[2];
    // A URL option alone is not evidence that the page applied it.
    for (const [key,value] of target.selectors) {
        // Search links carry a numeric hint. Bind the rendered colour to the
        // first original, never compare the hint to a translated colour name.
        if (target.platform === 'mercado-libre-mx' && key.toLowerCase() === 'searchvariation') {
            const ids = [...new URL(href).searchParams, ...new URLSearchParams(new URL(href).hash.slice(1))]
                .filter(([k]) => k.toLowerCase() === 'searchvariation').map(([,v]) => v);
            if (/^[0-9]+$/.test(value) && ids.length && ids.every(id => id === value)
                && searchColor && selected.includes(searchColor.label)
                && JSON.stringify(selectedColor()) === JSON.stringify(searchColor)
                && searchColor.id === MercadoDirectGallery.imageId(observation.photos[0].source)) continue;
            throw Error('无法从页面核对链接指定的规格');
        }
        if (!selected.some(text => text.toLowerCase().split(/[:：]/).at(-1).trim() === value.toLowerCase()))
            throw Error('无法从页面核对链接指定的规格');
    }
    const metadata = {title};
    const sizes = [...document.querySelectorAll('.product-intro__size [role="radio"], [data-testid="size-selector"] [role="radio"], .ui-pdp-variations [aria-label^="Talla"]')]
        .filter(visible).map(el => (el.innerText || el.getAttribute('aria-label') || '').trim()).filter(Boolean);
    if (sizes.length) metadata.available_sizes = [...new Set(sizes)].slice(0, 100);
    const price = firstText('.ui-pdp-price__second-line .andes-money-amount, .product-intro__head-mainprice, .product-price-current');
    if (price) metadata.price_display = price.replace(/\s+/g,' ');
    const currency = document.querySelector('meta[itemprop=priceCurrency]')?.content;
    if (currency) metadata.currency = currency;
    const sold = firstText('.ui-pdp-header__subtitle');
    if (sold && /vendidos?/i.test(sold)) metadata.sold_display = sold;
    const rating = firstText('.ui-pdp-review__rating');
    if (rating) metadata.rating_display = rating;
    const reviews = firstText('.ui-pdp-review__amount');
    if (reviews) metadata.reviews_display = reviews;
    return {observation, metadata, listing, href};
}
