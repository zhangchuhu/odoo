'use strict';
// Isolated world, shared by the two independently installed readers.
globalThis.KeywordHome = (() => {
    const normalize = s => String(s || '').normalize('NFC').trim().replace(/\s+/g, ' ').toLowerCase();
    const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

    async function collect(query, read, atEnd, wait = pause, progress = () => {}) {
        const rows = new Map();
        let stable = 0;
        for (let pass = 0; pass < 400; pass++) {
            const page = read();
            if (page.error || !Array.isArray(page.observations) ||
                normalize(page.search_query) !== normalize(query)) throw Error('无法核对搜索词或结果列表');
            if (page.no_results === true) {
                if (rows.size || page.observations.length) throw Error('空结果与已读商品冲突');
                return [];
            }
            let changed = false;
            for (const {product_id, title, url, sales_text, is_ad} of page.observations) {
                const prior = rows.get(product_id);
                if (!prior || (!prior.sales_text && sales_text)) {
                    rows.set(product_id, {product_id, title, url, sales_text, is_ad});
                    changed = true;
                }
            }
            progress(rows.size);
            stable = atEnd() && !changed ? stable + 1 : 0;
            if (stable >= 3) {
                if (!rows.size) throw Error('首页尚未加载或未确认空结果');
                return [...rows.values()];
            }
            await wait(stable ? 950 : 450);
        }
        throw Error('未确认首页末尾，未提交部分结果');
    }

    function install(read, blocked) {
        if (window.top !== window) return;
        const owner = new URLSearchParams(location.hash.slice(1)).get('odoo-detail-link');
        if (!/^[a-f0-9]{32}$/.test(owner || '')) return;
        const host = document.createElement('aside');
        host.style.cssText = 'position:fixed;bottom:20px;right:20px;z-index:2147483647';
        const root = host.attachShadow({mode:'closed'});
        const button = document.createElement('button'), status = document.createElement('span');
        button.textContent = '采集搜索首页';
        button.style.cssText = 'background:#245edb;color:white;padding:10px;border:0;border-radius:6px';
        status.style.cssText = 'background:white;color:black;font:14px sans-serif';
        status.setAttribute('role','status');
        root.append(button,status);
        document.body.append(host);
        const send = (operation, data, epoch) => chrome.runtime.sendMessage({
            detailLink:true, operation, attempt:owner, data, epoch
        });
        button.onclick = async event => {
            if (!event.isTrusted || button.disabled) return;
            button.disabled = true;
            try {
                const grant = await send('detail_link_target');
                if (!grant?.ok || !grant.target?.keyword_sort) throw Error('任务标记或搜索页不匹配');
                const {query, keyword_sort:sort} = grant.target;
                const href = location.href;
                const shein = ['us.shein.com', 'www.shein.com.mx'].includes(location.hostname);
                const guard = () => {
                    const page = document.querySelector('[aria-current="page"],.andes-pagination__button--current')?.innerText?.trim();
                    if (document.hidden || blocked() || location.href !== href || (page && Number(page) !== 1))
                        throw Error('当前页发生变化或需要验证');
                    if (shein && (SheinSort.busy() || SheinSort.readSort(document) !== sort))
                        throw Error('请等待指定排序加载完成');
                    if (!shein && (sort !== 'default' || new URL(href).searchParams.has('sort')))
                        throw Error('请使用默认排序');
                };
                window.scrollTo({top:0,behavior:'instant'});
                await pause(600);
                if (shein) await SheinSort.confirm({query, code:sort, id:grant.epoch, offset:0,
                    blocked, empty:()=>read(query).no_results === true});
                const cards = await collect(query, () => { guard(); return read(query); }, () => {
                    const end = Math.ceil(scrollY + innerHeight) >= document.documentElement.scrollHeight;
                    if (!end) window.scrollBy({top:Math.max(1,Math.floor(innerHeight * 0.5)),behavior:'instant'});
                    return end;
                }, pause, count => { status.textContent = '已读 ' + count + ' 件'; });
                guard();
                const data = {query, href, sort, page:1, complete:true, cards, no_results:!cards.length};
                if (!(await send('detail_link_receipt',data,grant.epoch))?.ok) throw Error('首页回传失败');
                status.textContent = '首页已回传 · ' + cards.length + ' 件';
                window.scrollTo({top:0,behavior:'instant'});
            } catch (error) {
                status.textContent = '采集失败 · ' + error.message;
            } finally {
                button.disabled = false;
            }
        };
    }
    return {collect, install};
})();
if (typeof module !== 'undefined') module.exports = globalThis.KeywordHome;
