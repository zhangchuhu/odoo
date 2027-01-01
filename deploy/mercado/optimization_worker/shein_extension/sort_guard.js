'use strict';
globalThis.SheinSort = (() => {
  const labels={popular:'Most Popular',rated:'Top Rated',recommend:'Recommend'};
  const normalize=s=>String(s||'').trim().replace(/\s+/g,' ').toLowerCase();
  const origin = globalThis.location?.href ? new URL(location.href).origin : '';
  const mexico = origin === 'https://www.shein.com.mx';
  const spanish = {
    popular:['más populares','los más populares','más popular','popularidad'],
    rated:['mejor valorados','los mejor valorados','mejor calificados','los mejor calificados','mejor puntuados','mejor valorado','mejor calificación','mejor valoración','más valorados'],
    recommend:['recomendado','recomendados','recomendar'],
  };
  const code=text=>Object.keys(labels).find(k=>normalize(text)===normalize(labels[k]) ||
    (mexico && spanish[k].includes(normalize(text))));
  const visible=node=>node.getClientRects().length && getComputedStyle(node).visibility!=='hidden' &&
    getComputedStyle(node).opacity!=='0' && !node.closest?.('[hidden],[aria-hidden=true],[inert]');
  const prefix=/^(?:sort by|ordenar por|ordenado por|clasificar por)(?:\s*:\s*|\s+|$)/;
  function control(doc){
    const nodes=[...doc.querySelectorAll('select,[role="combobox"],input[aria-label],button[aria-haspopup]')]
      .filter(n=>visible(n) && [n.getAttribute?.('aria-label'),n.innerText,
        ...Array.from(n.labels||[],l=>l.textContent),
        ...(n.getAttribute?.('aria-labelledby')||'').split(/\s+/).filter(Boolean).map(id=>doc.getElementById(id)?.textContent)]
        .some(v=>prefix.test(normalize(v))));
    const roots=nodes.filter(n=>!nodes.some(other=>other!==n && other.contains(n)));
    return roots.length===1?roots[0]:null;
  }
  function readSort(doc,baseline=false){
    const node=control(doc);
    if(!node)return null;
    if(node.tagName==='SELECT'){
      const value=node.selectedOptions?.[0]?.textContent;
      return code(value)||(baseline&&normalize(value)?'other':null);
    }
    const expanded=node.getAttribute?.('aria-expanded')==='true';
    const menu=node.querySelector?.('[role=listbox],[role=menu],[role=option]');
    const values=[node.getAttribute?.('aria-label'),node.getAttribute?.('aria-valuetext'),
      node.value,node.querySelector?.('input')?.value];
    if(!expanded && !menu)values.push(node.innerText);
    const found=new Set(values.map(v=>code(normalize(v).replace(prefix,''))).filter(Boolean));
    // Unknown prior choices (e.g. New Arrivals) establish a baseline only.
    if(!found.size&&baseline&&!expanded&&values.some(v=>normalize(v).replace(prefix,'')))return 'other';
    return found.size===1?[...found][0]:null;
  }
  function validate(expected){
    const url=new URL(location.href);
    const path=/^\/pdsearch\/([^/]+)\/?$/i.exec(url.pathname);
    if(!['https://us.shein.com','https://www.shein.com.mx'].includes(origin)||url.origin!==origin||!path||
      normalize(decodeURIComponent(path[1]))!==normalize(expected.query) ||
      [document.querySelector('[aria-current=page]')?.innerText,...url.searchParams.getAll('page'),
        ...url.searchParams.getAll('page_num')].some(v=>v!==undefined && Number(v)!==1))
      throw Error('sort_wrong_page');
    if(expected.blocked())throw Error('verification_required');
    expected.validate?.();
  }
  function verify(expected,before,page){
    if(!page)throw Error('sort_extension_upgrade_required');
    if(page.blocked)throw Error('verification_required');
    if(normalize(page.query)!==normalize(expected.query)||page.page!==1)throw Error('sort_wrong_page');
    if(!page.ready||!page.stable||!page.loaded||page.code!==expected.code)return null;
    const refresh=!before?'initial':page.replaced?'replaced':page.changed?'changed':page.finished?'loaded':null;
    return refresh?{sort_code:expected.code,sort_label:labels[expected.code],page:1,query:expected.query,refresh}:null;
  }
  let prior=null, confirmation=null;
  const list='.product-list-v2__section .product-list';
  function product(link){
    try{
      const url=new URL(link.href);
      if(url.origin===origin)return url.pathname.match(/-p-(\d+)\.html$/i)?.[1];
    }catch{}
  }
  const cards=()=>Array.from(document.querySelectorAll(list+' > .bs-product-card.product-list__item a[href*="-p-"]'))
    .filter(link=>visible(link)&&product(link)).slice(0,8);
  const signature=nodes=>nodes.map(product).join('|');
  const busy=()=>!!document.querySelector(list+'[aria-busy=true], .product-list-v2__section[aria-busy=true]');
  function snapshot(selected){
    const nodes=cards();
    return {nodes,signature:signature(nodes),code:readSort(document),selected};
  }
  let observed=null, refreshFinished=false;
  function observe(){
    const active=readSort(document,true);
    if(!active)return;
    const nodes=cards();
    if(observed && observed.code!==active){
      prior={...observed,selected:active};
      refreshFinished=false;
      confirmation=null;
    }
    observed={code:active,nodes,signature:signature(nodes)};
  }
  if(typeof document!=='undefined'){
    // Capture the prior list before native select, keyboard and nested icon changes.
    observe();
    for(const name of ['pointerdown','keydown','change','click','DOMContentLoaded']){
      document.addEventListener(name,observe,true);
    }
    if(typeof MutationObserver!=='undefined'){
      let scheduled=false;
      new MutationObserver(records=>{
        const completed=records.some(r=>r.attributeName==='aria-busy'&&r.oldValue==='true'&&
          r.target.matches('.product-list-v2__section, '+list));
        if(completed){
          observe();
          if(prior&&!busy())refreshFinished=true;
        }
        if(!scheduled){
          scheduled=true;
          requestAnimationFrame(()=>{scheduled=false;observe();});
        }
      }).observe(document,{subtree:true,childList:true,characterData:true,attributes:true,
                           attributeOldValue:true,attributeFilter:['aria-selected','aria-checked','aria-busy','aria-label','aria-valuetext']});
    }
  }
  // One observation per call. Time separates samples, never expires a sort.
  function sample(expected,track){
    validate(expected);
    const before=track.before===undefined?prior:track.before;
    const {nodes,signature:key,code:active}=snapshot(expected.code);
    const ready=!busy()&&document.readyState==='complete';
    track.loading ||= busy();
    if(!ready||!active){track.last=null;return null;}
    const last=track.last;
    if(!last||last.key!==key||last.active!==active||last.nodes.some((n,i)=>n!==nodes[i])){
      track.last={key,active,nodes,at:Date.now()};
      return null;
    }
    if(Date.now()-last.at<200)return null;
    if(active!==expected.code){
      if(track.loading||before&&before.code&&active!==before.code)throw Error('sort_unconfirmed');
      return null;
    }
    const proof=verify(expected,before,{
      query:expected.query,code:active,page:1,ready,stable:true,
      loaded:!!nodes.length||expected.empty(),
      replaced:before?.nodes.length&&before.nodes.every(n=>!n.isConnected),
      changed:before?.signature&&before.signature!==key,finished:track.loading||refreshFinished,
    });
    if(!proof||before&&before.selected!==active)return null;
    confirmedOffset=expected.offset;
    confirmedUrl=location.href;
    confirmation={...proof,round_id:expected.id};
    observed={code:active,nodes,signature:key};
    prior=null;
    return confirmation;
  }
  let confirmedUrl,confirmedOffset;
  async function waitForSortedPage(expected){
    const track={},deadline=Date.now()+15000,href=location.href;
    do{
      if(href!==location.href)throw Error('document_changed');
      observe();
      const proof=sample(expected,track);
      if(proof)return proof;
      await new Promise(resolve=>setTimeout(resolve,200));
    }while(Date.now()<deadline);
    throw Error(prior?'sort_refresh_unconfirmed':'sort_timeout');
  }
  async function confirm(expected){
    validate(expected);
    if(confirmation?.round_id===expected.id){
      if(confirmation.sort_code!==expected.code || busy() || readSort(document)!==expected.code)
        throw Error('sort_changed');
      if(confirmedUrl===location.href)return confirmation;
      // Only a persisted, exported prefix can authorize a new checkpoint on this document.
      if(!expected.resume || !(expected.offset>confirmedOffset) ||
         confirmedUrl.split('#')[0]!==location.href.split('#')[0])throw Error('sort_changed');
    }
    return waitForSortedPage(expected);
  }
  return {control,visible,snapshot,busy,validate,labels,readSort,verify,sample,waitForSortedPage,confirm};
})();
