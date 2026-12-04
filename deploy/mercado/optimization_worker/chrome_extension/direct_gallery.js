'use strict';

// Collect only loaded originals matching this selection's ordered thumbnails.
const MercadoDirectGallery = (() => {
  function imageId(value) {
    const url = new URL(value);
    if (url.protocol !== 'https:' || !/(^|\.)mlstatic\.com$/.test(url.hostname) ||
        url.username || url.password || url.port || url.hash) throw Error('图片来源无法核对');
    return url.hostname + url.pathname.replace(/-[a-z](?=\.(?:webp|jpe?g|png)$)/i, '')
      .replace(/\.(webp|jpe?g|png)$/i, '');
  }

  function observe(pid, href, page, cache) {
    const url = new URL(href);
    const selected = [...url.searchParams].filter(([k]) => /^(?:sku(?:_code|_?id)?|searchVariation|variation(?:_?id)?|color(?:_?id)?|size(?:_?id)?)$/i.test(k)).sort();
    url.hash = ''; url.search = '';
    const variant = JSON.stringify([url.href, selected, page.variation]);
    const order = page.photoOrder;
    if (!order?.length || new Set(order.map(imageId)).size !== order.length) throw Error('请展开当前规格的完整缩略图列表');
    const signature = JSON.stringify([variant, order]);
    if (cache.signature !== signature) { cache.signature = signature; cache.sources = new Map(); }
    const sources = page.rows.map(row => row.url);
    if (!sources.some(s => order.some(t => imageId(t) === imageId(s)))) throw Error('原图与所选规格不匹配');
    for (const s of sources) cache.sources.set(imageId(s), s);
    return {identity:'mercado-libre-mx:' + pid, detail_url:url.href, variant,
      photos:order.map((thumbnail, index) => ({order:index, thumbnail, source:cache.sources.get(imageId(thumbnail)) || null}))};
  }

  function install(productId, visible, blocked) {
    if (typeof window === 'undefined') return;
    let panel; const cache = {};
    function update() {
      panel?.remove();
      const pid = /^#codex-gallery=(MLMU?\d+)$/.exec(location.hash)?.[1];
      if (!pid || productId(location.href) !== pid) return;
      panel = document.createElement('aside');
      panel.style.cssText = 'position:fixed;bottom:12px;left:12px;z-index:2147483647';
      const root = panel.attachShadow({mode:'closed'}), button = document.createElement('button'), out = document.createElement('pre');
      button.textContent = '读取当前图库'; out.setAttribute('role','status');
      out.style.cssText = 'max-height:35vh;max-width:40em;overflow:auto;white-space:pre-wrap;background:white;color:black';
      function read(memory) {
        if (blocked() || productId(location.href) !== pid) throw Error('无法核对商品页');
        return observe(pid,location.href,readVisibleGallery('mercado-libre-mx',document,visible,false),memory);
      }
      button.onclick = async () => {
        button.disabled = true;
        try {
          const first = read({});
          await new Promise(resolve => setTimeout(resolve,250));
          if (!button.isConnected || JSON.stringify(first) !== JSON.stringify(read({}))) throw Error('商品图库正在切换');
          out.textContent = JSON.stringify(read(cache));
        } catch (e) {out.textContent = e.message;} finally {button.disabled = false;}
      };
      root.append(button,out);document.body.append(panel);
    }
    update();window.addEventListener('hashchange',update);
  }
  return {install,observe};
})();
if (typeof module !== 'undefined') module.exports = MercadoDirectGallery;
