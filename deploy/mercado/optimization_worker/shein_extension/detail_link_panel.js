'use strict';

// Isolated content script. The worker grants a single attempt to one product tab.
(() => {
    function failureCode(error) {
        if (error.diagnostic) return error.diagnostic;
        const text = String(error.message || '');
        if (text.includes('未显示缩略图')) return 'thumbs_missing';
        const code = text.match(/^gallery_(?:image_not_loaded|thumbnail_only|source_untrusted|not_visible|ambiguous|viewer_image_missing|viewer_unsettled|viewer_video|order_unverified)\b/);
        if (code) return code[0];
        if (text.includes('缩略图顺序')) return 'thumbnail_changed';
        if (text.includes('款式或图库已变化')) return 'gallery_changed';
        if (text.includes('详情链接已变化')) return 'url_changed';
        if (text.includes('商品与目标不一致')) return 'item_mismatch';
        if (text.includes('详情页或图库尚未就绪')) return 'initial_timeout';
        if (text.includes('图片来源未核实')) return 'gallery_source_untrusted';
        return 'unexpected';
    }
    let panel;
    function mount() {
    panel?.remove();
    if (window.top !== window) return;
    const attempt = new URLSearchParams(location.hash.slice(1)).get('odoo-detail-link');
    if (!/^[a-f0-9]{32}$/.test(attempt || '')) return;
    if (['us.shein.com', 'www.shein.com.mx'].includes(location.hostname) && /^\/pdsearch\//i.test(location.pathname)) return;
    const host = document.createElement('aside');
    host.style.cssText = 'position:fixed;bottom:20px;left:20px;z-index:2147483647';
    panel = host;
    const root = host.attachShadow({mode:'closed'});
    const button = document.createElement('button');
    const status = document.createElement('span');
    status.setAttribute('role','status');
    button.textContent = '采集此商品到爆款图库';
    button.onclick = async event => {
        if (!event.isTrusted || button.disabled) return;
        button.disabled = true;
        const start = performance.now();
        let epoch, current;
        const report = (stage, position=0, total=0, code='started') => {
            current = {stage, position, total};
            // Never send error text, page content or image URLs as diagnostics.
            try {
                chrome.runtime.sendMessage({detailLink:true, operation:'detail_link_diagnostic', attempt, epoch,
                    data:{...current, code, elapsed_ms:Math.round(performance.now()-start)}
                }).catch(() => {});
            } catch { /* a disconnected diagnostic channel must not fail collection */ }
        };
        try {
            const send = (operation, data, epoch) => chrome.runtime.sendMessage({
                detailLink: true, operation, attempt, data, epoch
            });
            const grant = await send('detail_link_target');
            if (!grant?.ok) throw Error('当前任务或商品不匹配');
            epoch = grant.epoch;
            const data = await readDetailLink(grant.target, report);
            const dates = [...document.body.innerText.split(/Explore your interests|You May Also Like|Productos relacionados/i)[0]
                .matchAll(/(?:^|\n)\s*(?:Date first available|Listing date|Listed on|Fecha de publicación|上架日期)\s*[:：]?\s*(\d{4}-\d{2}-\d{2})\b/gi)]
                .map(match => match[1]);
            if (new Set(dates).size === 1 && Number.isFinite(Date.parse(dates[0])) &&
                new Date(dates[0]).toISOString().startsWith(dates[0]) && Date.parse(dates[0]) <= Date.now()) {
                data.metadata.listed_at = dates[0];
            }
            report('submit', 0, data.observation.photos.length);
            const reply = await send('detail_link_receipt',data,epoch);
            if (!reply?.ok) throw Object.assign(Error('原图清单回传失败'), {
                diagnostic:reply?.bridgeError ? 'bridge_error' : 'receipt_rejected'
            });
            status.textContent = '已回传当前商品原图清单';
        } catch (error) {
            if (epoch && current) report(current.stage, current.position, current.total, failureCode(error));
            status.textContent = error.message;
            button.disabled = false;
        }
    };
    root.append(button,status);
    document.body.append(host);
    }
    let previous = location.hash.match(/odoo-detail-link=[a-f0-9]{32}/)?.[0];
    window.addEventListener('hashchange', () => {
        const next = location.hash.match(/odoo-detail-link=[a-f0-9]{32}/)?.[0];
        if (next !== previous) {previous=next; mount();}
    });
    mount();
})();
