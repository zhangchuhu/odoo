'use strict';
const SheinDirectGallery = (() => {
  function key(value) {
    const u = new URL(value);
    if (u.protocol !== 'https:' || u.port || u.hash || u.username || u.password ||
        !/(^|\.)(ltwebstatic|sheincdn)\.com$/i.test(u.hostname)) throw Error('图片来源未核实');
    return u.host + u.pathname.replace(/_thumbnail_\d+(?:x\d*)?(?=\.[a-z0-9]+$)/i,'').replace(/\.(webp|jpe?g|png)$/i,'');
  }
  function collect(identity, href, page, sources, memory, visualOnly=false) {
    if (!page.photoOrder?.length || page.variantUnverified) throw Error('请核对选中规格并显示缩略图');
    const url = new URL(href);
    const sku = [...url.searchParams].filter(([k]) => /^(?:sku(?:_code|_?id)?|searchVariation|variation(?:_?id)?|color(?:_?id)?|size(?:_?id)?)$/i.test(k)).sort(([a],[b])=>a.localeCompare(b));
    url.search=''; url.hash='';
    if (!url.pathname.endsWith('-p-'+identity.split(':')[1]+'.html') || (!sku.length && !page.variation.length && !page.productLevel)) throw Error('未核实商品或变体');
    const variant=JSON.stringify([url.href,sku,page.variation,...(!sku.length && !page.variation.length ? ['product']:[])]);
    const thumbnails=[...new Map(page.photoOrder.map(t=>[key(t),t])).values()];
    const signature=JSON.stringify([identity,variant,thumbnails]);
    if (signature!==memory.signature) {memory.signature=signature; memory.urls=new Map();}
    const keys=new Set(thumbnails.map(key));
    if ((!visualOnly || page.rows.length) && !page.rows.some(r=>keys.has(key(r.url)))) throw Error('主图与当前缩略图不一致');
    for (const source of sources) if(keys.has(key(source))) memory.urls.set(key(source),source);
    return {identity,detail_url:url.href,variant,photos:thumbnails.map((thumbnail,order)=>({order,thumbnail,source:memory.urls.get(key(thumbnail)) || null}))};
  }
  function install(productId,visible,blocked,rendered=visible) {
    const original=productId(location.href), memory={};
    let panel;
    function update() {
      panel?.remove();
      const match=/^#codex-(gallery|visual)=(\d+)$/.exec(location.hash);
      const pid=match?.[2], visualOnly=match?.[1]==='visual';
      if (!pid || original!==pid) return;
      panel=document.createElement('aside'); panel.style.cssText='position:fixed;bottom:12px;left:12px;z-index:2147483647';
      const root=panel.attachShadow({mode:'closed'}), button=document.createElement('button'), out=document.createElement('pre');
      button.textContent='读取当前图库';out.setAttribute('role','status');out.style.cssText='white-space:pre-wrap;max-height:35vh;max-width:40em;overflow:auto;background:white;color:black';
      function observe(cache) {
          const canonical=productId(document.querySelector('link[rel="canonical"]')?.href);
          if(blocked() || productId(location.href)!==pid || (canonical && canonical!==pid)) throw Error('页面或身份尚未核实');
          const page=readVisibleGallery('shein-us',document,visible,visualOnly,rendered);
          const images=[...document.querySelectorAll('.product-intro__gallery img,.product-intro__galleryWrap img,.product-intro__gallery-wrap img,section.main-picture img,.big-picture img')].filter(i=>i.complete && Math.min(i.naturalWidth,i.naturalHeight)>=500 && !i.closest('ul.one-picture__thumbs,ul.big-picture__thumbs,.thumbs-video') && /^https:\/\//.test(i.currentSrc));
          const sources=images.map(i=>i.currentSrc).filter(s=>{try{return !!key(s)}catch{return false}});
          return collect('shein-us:'+pid,location.href,page,[...sources,...page.rows.map(r=>r.url)],cache,visualOnly);
      }
      button.onclick=async()=>{
        button.disabled=true;
        try {
          // Check a second render before merging into this tab's accumulated originals.
          const snapshot=observe({});
          await new Promise(resolve=>setTimeout(resolve,250));
          const confirmed=observe({});
          if(JSON.stringify(snapshot)!==JSON.stringify(confirmed)) throw Error('图库正在切换，请重新读取');
          if (!button.isConnected) return;
          out.textContent=JSON.stringify(observe(memory));
        } catch(e){out.textContent=String(e.message)} finally {button.disabled=false;}
      };
      root.append(button,out);document.body.append(panel);
    }
    update();window.addEventListener('hashchange',update);
  }
  return {collect,install};
})();
if(typeof module!=='undefined') module.exports=SheinDirectGallery;
