'use strict';

// Isolated content script. The worker grants a single attempt to one product tab.
(() => {
    let panel;
    function mount() {
    panel?.remove();
    if (window.top !== window) return;
    const attempt = new URLSearchParams(location.hash.slice(1)).get('odoo-detail-link');
    if (!/^[a-f0-9]{32}$/.test(attempt || '')) return;
    if (location.hostname === 'listado.mercadolibre.com.mx') return;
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
        status.textContent = '';
        try {
            const send = (operation, data, epoch) => chrome.runtime.sendMessage({
                detailLink: true, operation, attempt, data, epoch
            });
            const grant = await send('detail_link_target');
            if (!grant?.ok) throw Error('当前任务或商品不匹配');
            const data = await readDetailLink(grant.target);
            const dates = [...document.body.innerText.split(/Explore your interests|You May Also Like|Productos relacionados/i)[0]
                .matchAll(/(?:^|\n)\s*(?:Date first available|Listing date|Listed on|Fecha de publicación|上架日期)\s*[:：]?\s*(\d{4}-\d{2}-\d{2})\b/gi)]
                .map(match => match[1]);
            if (new Set(dates).size === 1 && Number.isFinite(Date.parse(dates[0])) &&
                new Date(dates[0]).toISOString().startsWith(dates[0]) && Date.parse(dates[0]) <= Date.now()) {
                data.metadata.listed_at = dates[0];
            }
            if (!(await send('detail_link_receipt',data,grant.epoch))?.ok) throw Error('原图清单回传失败');
            status.textContent = '已回传当前商品原图清单';
        } catch (error) {
            status.textContent = error.message;
        } finally {
            // A new worker attempt may reuse this tab after a download failure.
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
