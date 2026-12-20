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
  function galleryPacket(pid, observation) {
    const {identity,photos}=observation;
    if (!/^\d+$/.test(pid) || identity!=='shein-us:'+pid ||
        !Array.isArray(photos) || !photos.length || photos.length>100)
      throw Error('无法核对当前商品图库');
    const missing=photos.flatMap((row,i)=>row.source ? [] : [i+1]);
    if (missing.length) throw Error('请依次查看第 '+missing.join('、')+' 张大图，每次加载后重新读取');
    if (photos.some((row,i)=>row.order!==i || key(row.source)!==key(row.thumbnail)) ||
        new Set(photos.map(row=>key(row.source))).size!==photos.length)
      throw Error('无法核对图库顺序');
    const packet={operation:'direct_gallery_manifest',data:{identity,observation}};
    return {
      filename:'shein-gallery-'+pid+'-'+crypto.randomUUID().replaceAll('-','')+'.json',
      blob:new Blob([JSON.stringify(packet)],{type:'application/json'})
    };
  }
  async function walk(initial,read,select,sleep) {
    const signature=o=>JSON.stringify([o.identity,o.variant,o.photos.map(p=>p.thumbnail)]);
    const expected=signature(initial);
    function checked() {
      const current=read();
      if (signature(current)!==expected) throw Error('采集期间款式或图库已变化');
      return current;
    }
    for (const photo of initial.photos) {
      if (photo.source || checked().photos[photo.order].source) continue;
      select(photo.thumbnail,photo.order);
      let loaded=false, lastReason='';
      for (let attempt=0;attempt<32;attempt++) {
        await sleep(250);
        try {
          if (checked().photos[photo.order].source) {loaded=true;break;}
          lastReason='';
        } catch (e) {
          if (!/^(gallery_image_not_loaded|gallery_thumbnail_only)/.test(e.message)) throw e;
          lastReason=e.message;
        }
      }
      if (!loaded) throw Error((lastReason ? lastReason+'。' : '') +
        '已检查 32 次，请查看第 '+(photo.order+1)+' 张大图，加载后重新读取');
    }
    return checked();
  }
  function install(productId,visible,blocked,rendered=visible) {
    const original=productId(location.href), memory={};
    let panel,downloadUrl;
    function clearExport() {
      if (downloadUrl) URL.revokeObjectURL(downloadUrl);
      downloadUrl=null;
    }
    function update() {
      clearExport();
      panel?.remove();
      const match=/^#codex-(gallery|visual)=(\d+)$/.exec(location.hash);
      const pid=match?.[2], visualOnly=match?.[1]==='visual';
      if (!pid || original!==pid) return;
      panel=document.createElement('aside'); panel.style.cssText='position:fixed;bottom:12px;left:12px;z-index:2147483647';
      const root=panel.attachShadow({mode:'closed'}), button=document.createElement('button'), out=document.createElement('pre');
      button.textContent='读取当前图库';out.setAttribute('role','status');out.style.cssText='white-space:pre-wrap;max-height:35vh;max-width:40em;overflow:auto;background:white;color:black';
      function observe(cache,phase) {
          const canonical=productId(document.querySelector('link[rel="canonical"]')?.href);
          if(blocked() || productId(location.href)!==pid || (canonical && canonical!==pid)) throw Error('页面或身份尚未核实');
          let page;
          try {
            page=readVisibleGallery('shein-us',document,visible,visualOnly,rendered);
          } catch (error) {
            if (/^gallery_/.test(error.message)) error.message+=' ['+phase+']';
            throw error;
          }
          const images=[...document.querySelectorAll('.product-intro__gallery img,.product-intro__galleryWrap img,.product-intro__gallery-wrap img,section.main-picture img,.big-picture img')].filter(i=>i.complete && Math.min(i.naturalWidth,i.naturalHeight)>=500 && !i.closest('ul.one-picture__thumbs,ul.big-picture__thumbs,.thumbs-video') && /^https:\/\//.test(i.currentSrc));
          const sources=images.map(i=>i.currentSrc).filter(s=>{try{return !!key(s)}catch{return false}});
          return collect('shein-us:'+pid,location.href,page,[...sources,...page.rows.map(r=>r.url)],cache,visualOnly);
      }
      button.onclick=async()=>{
        button.disabled=true;
        clearExport();
        out.textContent='正在核对图库';
        try {
          // Check a second render before merging into this tab's accumulated originals.
          const snapshot=observe({},'初读');
          await new Promise(resolve=>setTimeout(resolve,250));
          const confirmed=observe({},'复核');
          if(JSON.stringify(snapshot)!==JSON.stringify(confirmed)) throw Error('图库正在切换，请重新读取');
          if (!button.isConnected) return;
          const initial=observe(memory,'汇总');
          if (visualOnly) {out.textContent=JSON.stringify(initial);return;}
          const read=()=>{
            if (!button.isConnected || location.hash!=='#codex-gallery='+pid) throw Error('图库已关闭');
            return observe(memory,'遍历');
          };
          const select=(thumbnail,order)=>{
            const selector='ul.one-picture__thumbs > li,ul.big-picture__thumbs > li';
            const items=[...document.querySelectorAll(selector)].filter(el=>rendered(el) &&
              !el.querySelector('.thumbs-video') && el.querySelector('img')?.currentSrc===thumbnail);
            if (items.length!==1 || items[0].closest('a[href]')) throw Error('缩略图位置不明确，请手动查看大图后重新读取');
            const thumb=items[0];
            out.textContent='正在读取第 '+(order+1)+'/'+initial.photos.length+' 张大图';
            thumb.scrollIntoView({block:'nearest'});
            thumb.dispatchEvent(new MouseEvent('mouseover',{bubbles:true}));
            thumb.dispatchEvent(new MouseEvent('mouseenter'));
            thumb.querySelector('img').dispatchEvent(new MouseEvent('mouseenter'));
            thumb.click();
          };
          const result=await walk(initial,read,select,ms=>new Promise(resolve=>setTimeout(resolve,ms)));
          const {filename,blob}=galleryPacket(pid,result);
          const link=document.createElement('a');
          downloadUrl=URL.createObjectURL(blob);
          link.href=downloadUrl;
          link.download=filename;
          link.textContent='导出图库清单 '+filename;
          link.style.cssText='color:#0645ad;overflow-wrap:anywhere';
          link.onclick=event=>{
            try {
              if (!link.isConnected || location.hash!=='#codex-gallery='+pid ||
                  JSON.stringify(observe(memory,'导出'))!==JSON.stringify(result))
                throw Error('图库或规格已改变，请重新读取');
            } catch (e) {
              event.preventDefault();
              clearExport();
              out.textContent=e.message;
            }
          };
          out.replaceChildren('已核对 '+result.photos.length+' 张原图 ',link);
        } catch(e){out.textContent=String(e.message)} finally {button.disabled=false;}
      };
      root.append(button,out);document.body.append(panel);
    }
    update();window.addEventListener('hashchange',update);
  }
  return {collect,galleryPacket,walk,install};
})();
if(typeof module!=='undefined') module.exports=SheinDirectGallery;
