'use strict';
const SheinDirectGallery = (() => {
  function key(value) {
    const u = new URL(value);
    if (u.protocol !== 'https:' || u.port || u.hash || u.username || u.password ||
        !/(^|\.)(ltwebstatic|sheincdn)\.com$/i.test(u.hostname)) throw Error('图片来源未核实');
    return u.host + u.pathname.replace(/_thumbnail_\d+(?:x\d*)?(?=\.[a-z0-9]+$)/i,'').replace(/\.(avif|webp|jpe?g|png)$/i,'');
  }
  function collect(identity, href, page, visualOnly=false) {
    if (page.variantUnverified) throw Error('请核对选中规格');
    if (!page.photoOrder?.length) throw Error('gallery_order_unverified：未显示缩略图');
    const url = new URL(href);
    const sku = [...url.searchParams].filter(([k]) => /^(?:sku(?:_code|_?id)?|searchVariation|variation(?:_?id)?|color(?:_?id)?|size(?:_?id)?)$/i.test(k)).sort(([a],[b])=>a.localeCompare(b));
    url.search=''; url.hash='';
    if (!url.pathname.toLowerCase().replace(/\/$/, '').endsWith('-p-'+identity.split(':')[1]+'.html') || (!sku.length && !page.variation.length && !page.productLevel)) throw Error('未核实商品或变体');
    const variant=JSON.stringify([url.href,sku,page.variation,...(!sku.length && !page.variation.length ? ['product']:[])]);
    const thumbnails=page.photoOrder;
    // Each non-video slot is clickable even when several share the same preview.
    thumbnails.forEach(key);
    const current=page.rows.length===1 ? page.rows[0].url : null;
    if (current) key(current);
    if (!visualOnly && !current) throw Error('gallery_image_not_loaded：未能确定唯一的当前大图');
    const photos=thumbnails.map((thumbnail,order)=>({order,thumbnail,source:null}));
    const observation={identity,detail_url:url.href,variant,photos};
    const selected=photos.length===1 ? 0 : (page.activePhotoIndex ?? -1);
    if (visualOnly) {
      if (selected>=0) photos[selected].source=current;
      return observation;
    }
    return {...observation,current,selected};
  }
  function packet(pid,message) {
    return {
      filename:'shein-gallery-'+pid+'-'+crypto.randomUUID().replaceAll('-','')+'.json',
      blob:new Blob([JSON.stringify(message)],{type:'application/json'})
    };
  }
  function failurePacket(pid,error) {
    if (!/^\d+$/.test(pid) || !/^gallery_(image_not_loaded|thumbnail_only|source_untrusted|order_unverified|not_visible|ambiguous)\b/.test(error.message)) return null;
    return packet(pid,{operation:'candidate_failure',data:{
      identity:'shein-us:'+pid,stage:'gallery',code:'gallery_not_available'
    }});
  }
  function galleryPacket(pid, observation) {
    const {identity,photos}=observation;
    if (!/^\d+$/.test(pid) || identity!=='shein-us:'+pid ||
        !Array.isArray(photos) || !photos.length || photos.length>100)
      throw Error('无法核对当前商品图库');
    const missing=photos.flatMap((row,i)=>row.source ? [] : [i+1]);
    if (missing.length) throw Error('请依次查看第 '+missing.join('、')+' 张大图，每次加载后重新读取');
    photos.forEach(row=>key(row.thumbnail));
    if (photos.some((row,i)=>row.order!==i) ||
        new Set(photos.map(row=>key(row.source))).size!==photos.length)
      throw Error('gallery_order_unverified：无法核对图库顺序或图片重复');
    return packet(pid,{operation:'direct_gallery_manifest',data:{identity,observation}});
  }
  // Only a preview unique in both snapshots can identify a moved photo.
  // A repeated or refreshed preview never determines the click target.
  function uniquePositions(urls) {
    const positions=new Map();
    urls.forEach((url,i)=>{
      const asset=key(url);
      positions.set(asset,positions.has(asset) ? null : i);
    });
    return positions;
  }
  function sameOrder(photos,urls) {
    if (photos.length!==urls.length) return false;
    const before=uniquePositions(photos.map(p=>p.thumbnail));
    const after=uniquePositions(urls);
    for (const [asset,i] of before) {
      const j=after.get(asset);
      if (i!=null && j!=null && i!==j) return false;
    }
    return true;
  }
  function sameGallery(a,b) {
    return a.identity===b.identity && a.variant===b.variant &&
      sameOrder(a.photos,b.photos.map(p=>p.thumbnail));
  }
  function sameFrame(a,b) {
    return a.current===b.current && a.selected===b.selected && sameGallery(a,b) &&
      a.photos.every((p,i)=>p.source===b.photos[i].source);
  }
  function matchesLastPhoto(result,frame) {
    const last=result.photos.at(-1);
    return sameGallery(result,frame) && frame.current===last.source &&
      (frame.selected<0 || frame.selected===last.order);
  }
  function selectPhoto(doc,rendered,order,initial) {
    // Only video startup may select a partial strip, before the gallery is locked.
    const strip=sheinPhotoStrip(doc,rendered,initial ? Infinity : 1);
    const thumb=strip?.items[order];
    if (!thumb || thumb.closest('a[href]') || thumb.querySelector('a[href]') ||
        (initial && !sameOrder(initial.photos,strip.urls)))
      throw Error('gallery_order_unverified：缩略图位置不明确');
    thumb.scrollIntoView({block:'nearest'});
    thumb.dispatchEvent(new MouseEvent('mouseover',{bubbles:true}));
    thumb.dispatchEvent(new MouseEvent('mouseenter'));
    thumb.querySelector('img').dispatchEvent(new MouseEvent('mouseenter'));
    thumb.click();
  }
  async function walk(initial,read,select,sleep,{retrySelection=false,report=()=>{}}={}) {
    const {identity,detail_url,variant}=initial;
    const photos=[], seen=new Set();
    for (const {thumbnail,order} of initial.photos) {
      report('photo',order+1,initial.photos.length,'started');
      select(order);
      let previous=null, lastReason='', reselected=false, diagnostic='slide_unstable';
      for (let attempt=0;attempt<32;attempt++) {
        await sleep(250);
        try {
          const frame=read();
          if (!sameGallery(initial,frame)) throw Error('采集期间款式或图库已变化');
          // During a slide transition Chrome can still show the previous original.
          const source=frame.current;
          const asset=key(source);
          const switching=frame.selected>=0 && frame.selected!==order;
          // If the carousel ignored a click, retry that exact position once
          // within the original timeout, only after checking the gallery signature.
          if (retrySelection && !reselected && switching && attempt>=15) {
            reselected=true;
            report('photo',order+1,initial.photos.length,'reselect');
            select(order);
            previous=null;
            continue;
          }
          const staleFirst=order===0 && initial.selected>0 && asset===key(initial.current);
          if (!switching && !staleFirst && source===previous && !seen.has(asset)) {
            photos.push({order,thumbnail,source});
            seen.add(asset);
            break;
          }
          diagnostic = switching ? 'selection_stuck' : seen.has(asset) ? 'duplicate_source' : 'slide_unstable';
          previous=switching || staleFirst ? null : source;
          lastReason='';
        } catch (e) {
          if (!/^(gallery_image_not_loaded|gallery_thumbnail_only)/.test(e.message)) throw e;
          previous=null;
          lastReason=e.message;
          diagnostic=e.message.startsWith('gallery_thumbnail_only') ? 'gallery_thumbnail_only' : 'gallery_image_not_loaded';
        }
      }
      if (photos.length!==order+1) throw Object.assign(Error('gallery_order_unverified：'+(lastReason ? lastReason+'。' : '') +
        '已检查 32 次，无法核实第 '+(order+1)+' 张大图'), {diagnostic});
    }
    return {identity,detail_url,variant,photos};
  }
  function install(productId,visible,blocked,rendered=visible) {
    const original=productId(location.href);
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
      function verifyPage() {
          const canonical=productId(document.querySelector('link[rel="canonical"]')?.href);
          if(blocked() || productId(location.href)!==pid || (canonical && canonical!==pid)) throw Error('页面或身份尚未核实');
      }
      function observe(phase) {
          verifyPage();
          let page;
          try {
            page=readVisibleGallery('shein-us',document,visible,visualOnly,rendered);
          } catch (error) {
            if (/^gallery_/.test(error.message)) error.message+=' ['+phase+']';
            throw error;
          }
          return collect('shein-us:'+pid,location.href,page,visualOnly);
      }
      function offer({filename,blob},label,verify) {
        const link=document.createElement('a');
        downloadUrl=URL.createObjectURL(blob);
        link.href=downloadUrl;
        link.download=filename;
        link.textContent=label+' '+filename;
        link.style.cssText='color:#0645ad;overflow-wrap:anywhere';
        link.onclick=event=>{
          try {
            if (!link.isConnected || location.hash!=='#codex-gallery='+pid) throw Error('图库已关闭');
            verify();
          } catch (e) {
            event.preventDefault();
            clearExport();
            out.textContent=e.message;
          }
        };
        out.append(link);
      }
      button.onclick=async()=>{
        button.disabled=true;
        clearExport();
        out.textContent='正在核对图库';
        try {
          const snapshot=observe('初读');
          await new Promise(resolve=>setTimeout(resolve,250));
          const confirmed=observe('复核');
          if(!sameFrame(snapshot,confirmed)) throw Error('图库正在切换，请重新读取');
          if (!button.isConnected) return;
          const initial=confirmed;
          if (visualOnly) {out.textContent=JSON.stringify(initial);return;}
          const read=()=>{
            if (!button.isConnected || location.hash!=='#codex-gallery='+pid) throw Error('图库已关闭');
            return observe('遍历');
          };
          const select=order=>{
            out.textContent='正在读取第 '+(order+1)+'/'+initial.photos.length+' 张大图';
            selectPhoto(document,rendered,order,initial);
          };
          const result=await walk(initial,read,select,ms=>new Promise(resolve=>setTimeout(resolve,ms)));
          out.textContent='已核对 '+result.photos.length+' 张原图 ';
          offer(galleryPacket(pid,result),'导出图库清单',()=>{
            const frame=observe('导出');
            if (!matchesLastPhoto(result,frame))
              throw Error('图库或规格已改变，请重新读取');
          });
        } catch(e) {
          out.textContent=String(e.message)+' ';
          const failure=!visualOnly && failurePacket(pid,e);
          if (failure && button.isConnected) offer(failure,'导出单件失败回执',verifyPage);
        } finally {button.disabled=false;}
      };
      root.append(button,out);document.body.append(panel);
    }
    update();window.addEventListener('hashchange',update);
  }
  return {collect,galleryPacket,failurePacket,walk,install,sameFrame,matchesLastPhoto,selectPhoto};
})();
if(typeof module!=='undefined') module.exports=SheinDirectGallery;
