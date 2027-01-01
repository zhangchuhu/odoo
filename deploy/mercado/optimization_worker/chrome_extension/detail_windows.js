'use strict';
// Only the Mercado coordinator consumes commands. Both product readers remain tab-scoped.
(() => {
    const api = chrome;
    const host = 'local.odoo.collector_binding';
    const token = () => crypto.randomUUID().replaceAll('-', '');
    const page = api.runtime.getURL('detail-window.html');
    const key = 'odoo-detail-link';

    function mark(raw, owner, ticket) {
        const url = new URL(raw);
        const hash = new URLSearchParams(url.hash.slice(1));
        hash.set(key, owner);
        if (ticket) hash.set('odoo-detail-open',ticket);
        url.hash = hash.toString();
        return url.href;
    }
    function marker(raw) {
        return new URLSearchParams(new URL(raw).hash.slice(1)).get(key);
    }
    function sameProduct(raw, original, mode) {
        const a = new URL(raw), b = new URL(original);
        if (a.origin !== b.origin || a.pathname !== b.pathname) return false;
        const selectors = url => [...url.searchParams,...new URLSearchParams(url.hash.slice(1))]
            .filter(([k]) => /^(top_gallery_url|goods_id|spec_id|spec_ids|spec_gallery_id|wid|pdp_filters|attributes|sku|sku_id|sku_code|searchvariation|variation|variation_id|color|color_id|size|size_id)$/i.test(k)).sort();
        const identity = url => selectors(url).filter(([key,value]) => {
            if (mode !== 'current_gallery') return true;
            if (/^color(_id)?$/i.test(key)) return false;
            if (url.hostname === 'www.temu.com' && key === 'top_gallery_url') return false;
            return !(/\.mercadolibre\.com\.mx$/.test(url.hostname) && /^attributes$/i.test(key) &&
                /^COLOR_SECONDARY_COLOR:[A-Za-z0-9+/]+={0,2}$/.test(value));
        });
        return JSON.stringify(identity(a)) === JSON.stringify(identity(b));
    }

    async function resumeChallenge(cmd, known, win, matches) {
        if (known.pendingUrl || !known.url) return;
        const challenge = new URL(known.url);
        const redirects = challenge.searchParams.getAll('redirection');
        const owners = new URLSearchParams(challenge.hash.slice(1)).getAll(key);
        if (!['https://us.shein.com', 'https://www.shein.com.mx'].includes(challenge.origin) ||
            challenge.origin !== new URL(cmd.url).origin ||
            challenge.pathname !== '/risk/challenge' || redirects.length !== 1 ||
            !/-p-\d+\.html$/.test(new URL(cmd.url).pathname) ||
            (owners.length && (owners.length !== 1 || owners[0] !== cmd.owner))) return;
        // Check the platform's return target, but navigate only to the stored task URL.
        try {
            const target = new URL(redirects[0], challenge);
            if (target.username || target.password || !sameProduct(target.href,cmd.url,cmd.capture_mode)) return;
        } catch { return; }
        const slot='detailResumeTicket';
        if ((await api.storage.session.get(slot))[slot] === cmd.ticket) return;
        await api.storage.session.set({[slot]:cmd.ticket});
        const fresh=await api.tabs.get(known.id);
        if (fresh.windowId!==win || fresh.pendingUrl || fresh.url!==challenge.href) return;
        await api.tabs.update(known.id,{url:mark(cmd.url,cmd.owner,cmd.ticket)});
        // Never authorize collection on a pending URL or a second challenge.
        const end=Date.now()+20000;
        while (Date.now()<end) {
            const current=await api.tabs.get(known.id);
            if (current.windowId!==win) return;
            if (!current.pendingUrl && current.status!=='loading') {
                if (matches(current)) return current;
                if (current.url!==challenge.href) return;
            }
            await new Promise(resolve=>setTimeout(resolve,250));
        }
    }

    async function reuseKeywordTab(cmd, inside, win, session) {
        const old = cmd.previous;
        if (!old || cmd.command !== 'open' || cmd.capture_mode !== 'current_gallery' ||
            !cmd.ticket || !old.owner || old.owner === cmd.owner || old.session !== session ||
            old.win !== win || !Number.isInteger(old.tab)) return;
        const owned = t => t && t.id === old.tab && t.windowId === win && !t.incognito &&
            !t.pinned && !t.pendingUrl && t.url && marker(t.url) === old.owner &&
            sameProduct(t.url, old.url, 'current_gallery');
        const prior = inside.find(owned);
        if (!prior) return;
        // Re-read the exact tab immediately before replacing its URL. Never
        // adopt a copied marker, a verification page or a tab moved by hand.
        const fresh = await api.tabs.get(prior.id).catch(() => null);
        if (!owned(fresh) || fresh.url !== prior.url) return;
        return api.tabs.update(fresh.id,{url:mark(cmd.url,cmd.owner,cmd.ticket),active:true});
    }

    async function run(cmd) {
        const anchor=cmd.profile;
        const anchorUrl = page+'#'+anchor;
        const tabs = await api.tabs.query({windowType:'normal'});
        const persistentUrl='about:blank#odoo-detail-window-'+anchor;
        const byUrl=url=>tabs.filter(t=>!t.incognito && (t.pendingUrl || t.url)===url);
        const anchors=byUrl(anchorUrl), pins=byUrl(persistentUrl);
        if (anchors.length>1 || pins.length>1 || (anchors.length && pins.length && anchors[0].windowId!==pins[0].windowId)) {
            throw Error('专用窗口标识有歧义');
        }
        let win=(pins[0] || anchors[0])?.windowId;
        const session = await sessionId();
        const finish = (result,tab,reason) => ({result,win,session,tab,reason});
        if (!win) {
            if (cmd.command!=='open') return finish('released',null,'专用窗口已关闭');
            win = (await api.windows.create({type:'normal',url:persistentUrl,focused:false})).id;
        }
        if (!pins[0]?.pinned) {
            const existing=(await api.tabs.query({windowId:win})).find(t=>(t.pendingUrl||t.url)===persistentUrl);
            if (existing) await api.tabs.update(existing.id,{pinned:true});
            else await api.tabs.create({windowId:win,url:persistentUrl,pinned:true,active:false});
        }
        if (!anchors.length) await api.tabs.create({windowId:win,url:anchorUrl,active:false});
        const inside = tabs.filter(t => t.windowId===win && !t.incognito);
        const known = cmd.session===session && cmd.win===win ? inside.find(t=>t.id===cmd.tab) : null;
        const raw = t=>t.pendingUrl || t.url;
        const matches = t=>raw(t) && sameProduct(raw(t),cmd.url,cmd.capture_mode) && marker(raw(t))===cmd.owner;
        const candidates = inside.filter(matches);
        if (candidates.length>1) throw Error('任务页归属有歧义');
        // Same-session numeric IDs are authoritative. A copied marked URL must
        // never substitute for a closed/moved bound tab during cleanup.
        const replay = cmd.command==='open' && cmd.ticket && candidates.find(t =>
            new URLSearchParams(new URL(raw(t)).hash.slice(1)).get('odoo-detail-open')===cmd.ticket);
        const recoverByMarker = !cmd.tab || cmd.session!==session;
        let tab = known && matches(known) ? known : (replay || (recoverByMarker && candidates[0]));
        // A challenge may strip the fragment; only the original live binding can establish ownership.
        const challenge = known && new URL(raw(known)).origin===new URL(cmd.url).origin &&
            /^\/(risk\/challenge|bgn_verification\.html|verify|captcha|login)(\/|$)/i.test(new URL(raw(known)).pathname);
        if (!tab && challenge && cmd.command==='open' && cmd.resume_verification &&
            cmd.ticket && cmd.capture_mode==='current_gallery') {
            const landed=await resumeChallenge(cmd,known,win,matches);
            if (landed) {
                await api.windows.update(win,{focused:true});
                await api.tabs.update(landed.id,{active:true});
                return finish('reused',landed.id,'已返回原商品页');
            }
        }
        if (!tab && challenge) tab=known;
        if (cmd.command==='close') {
            if (!tab) return finish('released',null,'原页已关闭、移动或改变商品');
            const fresh=await api.tabs.get(tab.id);
            if (fresh.windowId!==win || fresh.pinned || fresh.pendingUrl || raw(fresh)!==raw(tab)) return finish('released',null,'页面已改变');
            await api.tabs.remove(tab.id);
            return finish('closed',tab.id,'已关闭任务页');
        }
        if (!tab && known && cmd.command==='open' && sameProduct(raw(known),cmd.url,cmd.capture_mode) && !marker(raw(known))) {
            tab=await api.tabs.update(known.id,{url:mark(raw(known),cmd.owner)});
        }
        if (!tab && cmd.command==='focus') return finish('released',null,'原验证页已失效');
        if (!tab) tab=await reuseKeywordTab(cmd,inside,win,session);
        const reused=Boolean(tab);
        if (!tab) tab=await api.tabs.create({windowId:win,url:mark(cmd.url,cmd.owner,cmd.ticket),active:true});
        await api.windows.update(win,{focused:true});
        await api.tabs.update(tab.id,{active:true});
        return finish(cmd.command==='focus'?'focused':challenge?'verification':reused?'reused':'created',
                      tab.id,reused?'已复用原页':'已建立任务页');
    }
    let busy=false;
    async function poll() {
        if (busy) return;
        busy=true;
        try {
            let {detailWindowMarker:anchor} = await api.storage.local.get('detailWindowMarker');
            if (!anchor) {
                anchor = token();
                await api.storage.local.set({detailWindowMarker:anchor});
            }
            const {command}=await api.runtime.sendNativeMessage(host,{operation:'detail_tab_poll',profile:anchor});
            if (!command) return;
            let outcome;
            try { outcome=await run({...command,profile:anchor}); }
            catch(e) { outcome={result:'error',reason:String(e.message),session:command.session,win:command.win,tab:command.tab}; }
            await api.runtime.sendNativeMessage(host,{operation:'detail_tab_ack',profile:anchor,ticket:command.ticket,...outcome});
        } catch (_) { /* The next alarm retries unacknowledged commands. */ }
        finally {busy=false;}
    }
    if (typeof module !== 'undefined' && module.exports) { module.exports = run; return; }
    api.alarms.create('odoo-detail-tabs',{periodInMinutes:0.5});
    api.alarms.onAlarm.addListener(a=>{if(a.name==='odoo-detail-tabs')void poll();});
    void poll();
})();
