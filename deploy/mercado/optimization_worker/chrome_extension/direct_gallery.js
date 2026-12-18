'use strict';

// Collect only loaded originals matching this selection's ordered thumbnails.
const MercadoDirectGallery = (() => {
  function imageId(value) {
    const url = new URL(value);
    if (url.protocol !== 'https:' || !/(^|\.)mlstatic\.com$/.test(url.hostname) ||
        url.username || url.password || url.port || url.hash) throw Error('图片来源无法核对');
    const asset=/\/(?:D_[A-Z0-9_]+_)?(\d+-[A-Z]{3}\d+_\d{6})-[A-Z](?:-[^/]*)?\.(?:webp|jpe?g|png)$/i.exec(url.pathname);
    if(asset)return url.hostname+'/'+asset[1];
    return url.hostname + url.pathname.replace(/-[a-z](?=\.(?:webp|jpe?g|png)$)/i, '')
      .replace(/\.(webp|jpe?g|png)$/i, '');
  }

  function observe(pid, href, page, cache) {
    const url = new URL(href);
    const selected = [...url.searchParams].filter(([k]) => /^(?:attributes|sku(?:_code|_?id)?|searchVariation|variation(?:_?id)?|color(?:_?id)?|size(?:_?id)?)$/i.test(k)).sort();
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

  function taskProduct(hash) {
    const params=new URLSearchParams(hash.slice(1));
    const pid=params.get('codex-gallery');
    return /^MLMU?\d+$/.test(pid) && params.getAll('codex-gallery').length===1 ? pid : null;
  }

  async function walk(pid,href,read,move,sleep) {
    let first;
    async function stable(position,previous) {
      let last;
      for(let attempt=0;attempt<40;attempt++) {
        let page;
        try {page=read();} catch(error) {
          if(!/^gallery_(viewer_unsettled|viewer_image_missing|image_not_loaded)/.test(error.message))throw error;
        }
        if(page) {
          if(page.sourceArea!=='viewer'||!Number.isInteger(page.slideTotal)||page.slideTotal<1||page.slideTotal>200||
             !Number.isInteger(page.slidePosition)||page.slidePosition<1||page.slidePosition>page.slideTotal||
             !Number.isInteger(page.photoTotal)||page.photoTotal<1||page.photoTotal>100||page.photoTotal>page.slideTotal)
            throw Error('无法核对放大图库的页数');
          if(first && (page.slideTotal!==first.slideTotal||page.photoTotal!==first.photoTotal||
              JSON.stringify(page.variation)!==JSON.stringify(first.variation)))throw Error('规格或图库总数已改变');
          if(position && page.slidePosition!==position && page.slidePosition!==previous.slidePosition)
            throw Error('轮播位置已改变');
          const recognized=(page.kind==='video' && page.rows.length===0)||(page.kind==='photo' && page.rows.length===1);
          const sameOld=previous?.kind==='photo' && page.kind==='photo' && previous.rows[0].url===page.rows[0].url;
          const key=JSON.stringify([page.slidePosition,page.slideTotal,page.photoTotal,page.kind,page.rows,page.variation]);
          if(recognized && (!position||page.slidePosition===position) && !sameOld && last===key)return page;
          last=key;
        } else last=null;
        await sleep(180);
      }
      throw Error('图库当前项尚未稳定');
    }
    first=await stable();
    let page=first;
    async function step(direction) {
      move(page,direction);
      return stable(page.slidePosition+(direction==='next'?1:-1),page);
    }
    while(page.slidePosition>1)page=await step('previous');
    const photos=[];
    for(;;) {
      if(page.kind==='photo')photos.push(page.rows[0].url);
      if(page.slidePosition===first.slideTotal)break;
      page=await step('next');
    }
    if(photos.length!==first.photoTotal)throw Error('核验的原图数与页面标注不一致');
    return observe(pid,href,{variation:first.variation,photoOrder:photos,rows:photos.map(url=>({url}))},{});
  }

  // A native accessibility read can clip a long status node in mid-URL.
  // Hand the complete observation to the existing request-scoped bridge instead.
  function galleryPacket(pid, observation) {
    if (!/^MLMU?\d+$/.test(pid) || observation.identity !== 'mercado-libre-mx:' + pid ||
        !Array.isArray(observation.photos) || !observation.photos.length || observation.photos.length > 100 ||
        observation.photos.some((row,i)=>row.order!==i || !row.source || imageId(row.source)!==imageId(row.thumbnail)))
      throw Error('无法核对完整图库');
    const packet = {operation:'direct_gallery_manifest',data:{identity:observation.identity,observation}};
    return {
      filename:'mercado-gallery-'+pid+'-'+crypto.randomUUID().replaceAll('-','')+'.json',
      blob:new Blob([JSON.stringify(packet)],{type:'application/json'})
    };
  }

  function install(productId, visible, blocked) {
    if (typeof window === 'undefined') return;
    let panel,installedFor,downloadUrl;
    function clearExport() {
      if (downloadUrl) URL.revokeObjectURL(downloadUrl);
      downloadUrl = null;
    }
    function update() {
      const pid=taskProduct(location.hash);
      if(pid && pid===installedFor && panel?.isConnected)return;
      clearExport();
      panel?.remove();installedFor=pid;
      if (!pid || productId(location.href) !== pid) return;
      panel = document.createElement('aside');
      panel.style.cssText = 'position:fixed;bottom:12px;left:12px;z-index:2147483647';
      const root = panel.attachShadow({mode:'closed'}), button = document.createElement('button'), out = document.createElement('pre');
      button.textContent = '读取当前图库'; out.setAttribute('role','status');
      out.style.cssText = 'max-height:35vh;max-width:40em;overflow:auto;white-space:pre-wrap;background:white;color:black';
      const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
      button.onclick = async () => {
        button.disabled = true;
        clearExport();
        out.textContent='正在核对图库…';
        const href=location.href,base=href.split('#')[0];
        function read() {
          if (!button.isConnected || blocked() || taskProduct(location.hash)!==pid ||
              location.href.split('#')[0]!==base || productId(location.href)!==pid)throw Error('无法核对商品页或规格');
          return {...readVisibleGallery('mercado-libre-mx',document,visible,{includeVideo:true}),page_url:base};
        }
        try {
          if(!document.querySelector('.pswp.pswp--open, .pswp[aria-hidden="false"]')) {
            const first=[...document.querySelectorAll('.ui-pdp-gallery__figure img.ui-pdp-gallery__figure__image')].find(visible);
            if(!first)throw Error('请先打开商品主图的放大图库');
            first.click();
            for(let i=0;i<25 && !document.querySelector('.pswp.pswp--open, .pswp[aria-hidden="false"]');i++)await sleep(100);
          }
          const result=await walk(pid,href,read,(expected,direction)=>moveVisibleGallery(document,visible,read(),expected,direction),sleep);
          read(); // Recheck the tab and variation URL after walking the viewer.
          const {filename,blob}=galleryPacket(pid,result);
          const link=document.createElement('a');
          downloadUrl=URL.createObjectURL(blob);
          link.href=downloadUrl;
          link.download=filename;
          link.textContent='导出图库清单 '+filename;
          link.onclick=event=>{
            try {
              const page=read();
              if (JSON.stringify(page.variation)!==JSON.stringify(JSON.parse(result.variant)[2]))
                throw Error('规格已改变，请重新读取图库');
            } catch (e) {
              event.preventDefault();
              clearExport();
              out.textContent=e.message;
            }
          };
          out.replaceChildren('已核对 '+result.photos.length+' 张原图 ',link);
        } catch (e) {out.textContent = e.message;} finally {button.disabled = false;}
      };
      root.append(button,out);document.body.append(panel);
    }
    update();window.addEventListener('hashchange',update);
  }
  return {install,observe,walk,taskProduct,imageId,galleryPacket};
})();
if (typeof module !== 'undefined') module.exports = MercadoDirectGallery;
