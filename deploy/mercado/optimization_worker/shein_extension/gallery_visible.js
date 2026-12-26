'use strict';

function galleryPhotoCount(container, isVisible) {
  if (!container) return null;
  const totals = new Set();
  for (const button of container.querySelectorAll('button[aria-label]')) {
    if (!isVisible(button)) continue;
    const match = /^Imagen\s+(\d+)\s+de\s+(\d+)\b/i.exec(button.getAttribute('aria-label') || '');
    if (match && Number(match[1]) > 0 && Number(match[1]) <= Number(match[2])) totals.add(Number(match[2]));
  }
  return totals.size === 1 ? [...totals][0] : null;
}

function galleryError(code, message) {
  throw Error(code + '：' + message);
}

function sheinPhotoStrip(doc, isVisible, limit=Infinity) {
  const viewers=[...doc.querySelectorAll('ul.big-picture__thumbs')].filter(isVisible);
  const galleries=[...doc.querySelectorAll('ul.one-picture__thumbs')].filter(isVisible);
  const viewerOpen=[...doc.querySelectorAll('.big-picture')].some(isVisible);
  const roots=viewerOpen ? viewers : galleries;
  if(roots.length!==1)return null;
  const items=[], urls=[];
  let active=-1;
  for(const item of roots[0].querySelectorAll(':scope > li')) {
    if(!isVisible(item))return null;
    if(item.querySelector('.thumbs-video'))continue;
    const image=item.querySelector('img');
    if(!image?.complete || image.naturalWidth===0 || image.naturalHeight===0)return null;
    if(item.classList?.contains('thumbs-picture__column-active')) {
      if(active!==-1)return null;
      active=items.length;
    }
    try {
      const url=new URL(image.currentSrc);
      if(url.protocol!=='https:' || !/(^|\.)(ltwebstatic|sheincdn)\.com$/.test(url.hostname) || url.port || url.username || url.password)return null;
      items.push(item);
      urls.push(url.href);
      if (urls.length===limit) break;
    } catch (_) {return null;}
  }
  return urls.length ? {items,urls,active} : null;
}

function sheinProductGroup(doc) {
  // Only an explicit variant enumeration for this exact product establishes product scope.
  const page = doc.location?.href;
  if (!page) return false;
  const groups = [];
  for (const script of doc.querySelectorAll('script[type="application/ld+json"]')) {
    try {
      const root = JSON.parse(script.textContent);
      for (const entry of Array.isArray(root) ? root : root?.['@graph'] || [root]) {
        if (entry?.['@type'] === 'ProductGroup' && entry.url &&
            new URL(entry.url,page).origin === new URL(page).origin &&
            new URL(entry.url,page).pathname === new URL(page).pathname) groups.push(entry);
      }
    } catch (_) {}
  }
  return groups.length===1 ? groups[0] : null;
}

function singleGalleryColor(group,order) {
  if (!group || typeof group.color!=='string' || !group.color.trim() ||
      !Array.isArray(group.variesBy) || group.variesBy.length!==1 ||
      group.variesBy[0]!=='https://schema.org/size' || !Array.isArray(group.hasVariant) || !group.hasVariant.length ||
      !group.hasVariant.every(v=>v?.['@type']==='Product' && v.size && (!v.color || v.color===group.color))) return null;
  if (!Array.isArray(group.image) || !order?.length || order.length!==group.image.length)return null;
  function asset(raw) {
    const url=new URL(raw);
    if (url.protocol!=='https:' || url.port || url.username || url.password || !/(^|\.)(ltwebstatic|sheincdn)\.com$/i.test(url.hostname))throw Error();
    return url.origin+url.pathname.replace(/_thumbnail_\d+(?:x\d*)?(?=\.[a-z0-9]+$)/i,'').replace(/\.(webp|jpe?g|png)$/i,'');
  }
  try{return order.every((v,i)=>asset(v)===asset(group.image[i])) ? group.color.trim() : null;}
  catch{return null;}
}

function sheinSelectedVariant(doc,isVisible) {
  const visible = selector => [...doc.querySelectorAll(selector)].filter(isVisible);
  const placeholder = /^(?:(?:select|choose)(?: an?)?\s+)?(?:colou?r|size|option)s?\s*:?$|^(?:selected|select|choose)$/i;
  const selected = (selector,axis) => visible(selector).flatMap(el => {
    const values=[el.getAttribute('aria-label'),el.getAttribute('title'),el.innerText]
      .filter(value=>typeof value==='string').map(value=>value.trim());
    return values.map(value=>value.replace(new RegExp('^'+axis+'\\s*:\\s*','i'),'').trim())
      .filter(value=>value && !placeholder.test(value));
  });
  const colorSelector='.product-intro__color [aria-checked="true"], .product-intro__color-block_active, [data-testid="color-selector"] [aria-checked="true"]';
  const colors=selected(colorSelector,'colou?r');
  const headings=visible('.product-intro__color-title');
  for (const heading of visible('.main-sales-attr__header h2.color-block')) {
    const label = heading.querySelector('.title')?.textContent?.trim();
    const value = heading.querySelector('.sub-title')?.textContent?.trim();
    if (/^colou?r\s*:$/i.test(label || '') && value && !placeholder.test(value)) colors.push(value);
  }
  for(const el of headings) {
    const match=/^colou?r\s*:\s*(.+?)\s*$/i.exec(el.innerText || '');
    if(match && !placeholder.test(match[1]))colors.push(match[1]);
  }
  const sizes=selected('.product-intro__size [aria-checked="true"], [data-testid="size-selector"] [aria-checked="true"]','size');
  const unique=values=>[...new Map(values.map(v=>[v.toLowerCase(),v])).values()];
  const color=unique(colors),size=unique(sizes);
  const colorControls=headings.length || doc.querySelectorAll('.product-intro__color,.product-intro__color-block,[data-testid="color-selector"]').length;
  const unresolved=!!((colorControls && color.length!==1) || color.length>1 || size.length>1);
  return {variation:[...color.map(v=>'Color: '+v),...size.map(v=>'Size: '+v)],unresolved};
}

const SHEIN_MAIN_GALLERY = '.product-intro__gallery, .product-intro__gallery-wrap, .product-intro__galleryWrap, [data-testid="product-gallery"], section.main-picture';

function sheinSlideCentered(el, box) {
  const swiper = el.closest('.simple-swiper__container');
  if (!swiper) return true;
  const viewport = swiper.getBoundingClientRect();
  const x = viewport.left + viewport.width / 2, y = viewport.top + viewport.height / 2;
  return viewport.width > 0 && viewport.height > 0 &&
    box.left <= x && x < box.left + box.width && box.top <= y && y < box.top + box.height;
}

// Only use loaded image URLs from the visible main gallery, including its opened viewer.
function readVisibleGallery(platform, doc, isVisible, visualOnly=false, isRendered=isVisible) {
  const mercado = platform === 'mercado-libre-mx';
  const containers = mercado ? '.ui-pdp-gallery' : SHEIN_MAIN_GALLERY;
  const galleryVisible = visualOnly && !mercado ? isRendered : isVisible;
  const roots = [...doc.querySelectorAll(containers)].filter(galleryVisible);
  const galleries = roots.filter(node => !roots.some(other => other !== node && other.contains(node)));
  const viewers = [...doc.querySelectorAll(mercado ? '.pswp.pswp--open, .pswp[aria-hidden="false"]' : '.big-picture')].filter(isVisible);
  if (galleries.length > 1 || viewers.length > 1) galleryError('gallery_ambiguous', '当前页面存在多个可见主图库');
  const viewer = viewers[0], gallery = galleries[0];
  if (!gallery && !viewer) galleryError('gallery_not_visible', '请在当前商品详情中显示主图库');
  let slidePosition = null, slideTotal = null;
  let images;
  if (viewer && mercado) {
    // PhotoSwipe renders its current and neighboring slides outside .ui-pdp-gallery.
    // Select the slide at the center of the actual viewer, never a preloaded neighbor.
    const box = viewer.getBoundingClientRect();
    const stack = doc.elementsFromPoint(box.left + box.width / 2, box.top + box.height / 2);
    const item = stack.map(node => node.closest('.pswp__item')).find(node => node && viewer.contains(node));
    if (!item) galleryError('gallery_viewer_unsettled', '放大层当前项未稳定，请等图片显示后重试');
    const video = [...item.querySelectorAll('video, iframe, [class*="video-player"]')].some(isVisible);
    if (video) galleryError('gallery_viewer_video', '当前项为视频，请切换到下一张商品图');
    images = [...item.querySelectorAll('img.pswp__img:not(.pswp__img--placeholder)')];
    if (!images.length) galleryError('gallery_viewer_image_missing', '当前放大项未显示已加载的商品原图。如为视频，请切换到下一张');
    const counter = [...viewer.querySelectorAll('.pswp__counter')].find(isVisible);
    const match = /^(\d+)\s*\/\s*(\d+)$/.exec(counter?.textContent.trim() || '');
    if (match) [slidePosition, slideTotal] = match.slice(1).map(Number);
  } else if (viewer) {
    images = [...viewer.querySelectorAll('img')].filter(img => !img.closest('[class*="thumbnail" i], [class*="__thumb" i]'));
  } else {
    images = [...gallery.querySelectorAll('img')].filter(img => !img.closest('button[aria-label^="Imagen"], [class*="thumbnail" i], [class*="__thumb" i]'));
  }
  const rows = [];
  const excluded = {hidden:0, unloaded:0, video:0, offCenter:0, displaySmall:0, naturalSmall:0};
  let large = false;
  const permitted = mercado ? /(^|\.)mlstatic\.com$/ : /(^|\.)(ltwebstatic|sheincdn)\.com$/;
  for (const img of images) {
    if (!isVisible(img)) { excluded.hidden++; continue; }
    if (!img.complete || !img.naturalWidth || !img.naturalHeight) { excluded.unloaded++; continue; }
    const box = img.getBoundingClientRect();
    if (!mercado) {
      // SHEIN keeps neighboring slides (and video posters) laid out inside the
      // swiper even when they are clipped. Only the slide under its center is current.
      // SHEIN overlays large transparent promotional labels on the current slide.
      if (img.closest('.locate-labels, .locate-labels__img, .detailpromotionbelt-shaped, .detailpromotionbelt-bg')) continue;
      if (img.closest('[class*="video-player"], video')) { excluded.video++; continue; }
      if (!sheinSlideCentered(img, box)) { excluded.offCenter++; continue; }
    }
    if (box.width < 150 || box.height < 150) { excluded.displaySmall++; continue; }
    if (!viewer && (img.naturalWidth < 500 || img.naturalHeight < 500)) { excluded.naturalSmall++; continue; }
    large = true;
    let url;
    try { url = new URL(img.currentSrc || img.src); } catch (_) { continue; }
    if (url.protocol !== 'https:' || !permitted.test(url.hostname) || url.hash || !url.pathname.slice(1) ||
        url.href.length > 2048 || url.username || url.password || url.port) continue;
    if (!rows.some(row => row.url === url.href)) rows.push({url:url.href,width:img.naturalWidth,height:img.naturalHeight});
  }
  if (!rows.length && !visualOnly) {
    const detail = '（' + (viewer ? '放大层' : '主图库') + '，排除缩略图后 ' + images.length +
      ' 张，不可见 ' + excluded.hidden + '，未加载 ' + excluded.unloaded + '，视频封面 ' + excluded.video +
      '，偏离轮播中心 ' + excluded.offCenter + '，显示边长不足 150px ' + excluded.displaySmall +
      (viewer ? '' : '，原图边长不足 500px ' + excluded.naturalSmall) + '）';
    if (images.length === excluded.hidden + excluded.unloaded)
      galleryError('gallery_image_not_loaded', '尚未观察到已加载的可见原图，请打开当前商品的放大图库' + detail);
    if (!large) galleryError('gallery_thumbnail_only', '未找到符合要求的主图，请显示放大图库中的原图' + detail);
    galleryError('gallery_source_untrusted', '当前可见图片没有可核验的平台 HTTPS 原图地址');
  }
  const selected=mercado ? null : sheinSelectedVariant(doc,isRendered);
  const variation=selected ? selected.variation : [...doc.querySelectorAll(
    '.ui-pdp-variations [aria-checked="true"], .ui-pdp-variations [aria-pressed="true"], .ui-pdp-variations__selected'
  )].filter(isVisible).map(el=>[el.getAttribute('aria-label'),el.getAttribute('title'),el.innerText].filter(Boolean).join(' ').trim());
  const result={rows, variation, sourceArea:viewer ? 'viewer' : 'gallery', slidePosition, slideTotal,
    photoTotal:mercado ? galleryPhotoCount(gallery,isVisible) : null};
  if(selected?.unresolved)result.variantUnverified=true;
  if (!mercado) {
    let strip=sheinPhotoStrip(doc,isRendered);
    if (!strip) {
      const first=sheinPhotoStrip(doc,isRendered,1);
      if (first) {
        result.firstThumbnail=first.urls[0];
        if (visualOnly) strip=sheinPhotoStrip(doc,isRendered,2) || first;
      }
    }
    if (strip) {
      result.photoOrder=strip.urls;
      if (strip.active>=0) result.activePhotoIndex=strip.active;
    }
  }
  if (!mercado && !selected.unresolved && !variation.length) {
    const group=sheinProductGroup(doc);
    const color=singleGalleryColor(group,result.photoOrder);
    if(color)result.variation=['Color: '+color];
    else if(group && Array.isArray(group.hasVariant) && !group.hasVariant.length &&
        !doc.querySelectorAll('.product-intro__color,.product-intro__size,[data-testid="color-selector"],[data-testid="size-selector"]').length)
      result.productLevel=true;
  }
  return result;
}
if (typeof module !== 'undefined') module.exports = {readVisibleGallery,sheinSelectedVariant,singleGalleryColor};
