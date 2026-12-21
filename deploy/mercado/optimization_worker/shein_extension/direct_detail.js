'use strict';
const SheinDirectDetail = (() => {
  function readProduct({readId, expected, documentProduct, current, canonical, extract}) {
    const product = current();
    const result = {read_id:readId, product_id:product};
    if (!product || product !== expected) return {...result, status:'identity_mismatch'};
    const mainProduct = canonical();
    if (documentProduct !== product || (mainProduct && mainProduct !== product))
      return {...result, status:'not_ready'};
    const data = extract('shein-us:' + product);
    if (data.blocked) return {...result, status:'blocked'};
    if (current() !== product || !data.identity_matches || data.product_id !== product || !data.title)
      return {...result, status:'not_ready'};
    return {...result, status:'ok', detail_url:data.page_url.split('#')[0], title:data.title, reviews_display:data.reviews_display ?? null,
      rating_display:data.rating_display ?? null, price_observation:data.price_observation ?? null,
      listed_at:data.listed_at ?? null};
  }

  function install(productId, extract) {
    const initial = productId(location.href);
    let panel;
    function update() {
      panel?.remove();
      panel = null;
      const expected = /^#codex-detail=(\d+)$/.exec(location.hash)?.[1];
      if (!expected || !initial) return;
      panel = document.createElement('aside');
      panel.style.cssText = 'position:fixed;bottom:12px;left:12px;z-index:2147483647';
      const root = panel.attachShadow({mode:'closed'});
      const button = document.createElement('button');
      button.textContent = '读取当前商品';
      const output = document.createElement('pre');
      output.setAttribute('role','status');
      output.style.cssText = 'white-space:pre-wrap;max-width:36em;background:white;color:black;margin:0';
      button.addEventListener('click', () => {
        const readId = crypto.randomUUID();
        try {
          const result = readProduct({readId, expected, documentProduct:initial,
            current:()=>productId(location.href),
            canonical:()=>productId(document.querySelector('link[rel="canonical"]')?.href), extract});
          output.textContent = JSON.stringify(result);
        } catch {
          output.textContent = JSON.stringify({read_id:readId,status:'read_failed'});
        }
      });
      root.append(button,output);
      document.body.append(panel);
    }
    update();
    window.addEventListener('hashchange', update);
  }
  return {readProduct, install};
})();
if (typeof module !== 'undefined') module.exports = SheinDirectDetail;
