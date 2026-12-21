'use strict';
globalThis.SheinSort = (() => {
  const labels={popular:'Most Popular',rated:'Top Rated',recommend:'Recommend'};
  const normalize=s=>String(s||'').trim().replace(/\s+/g,' ').toLowerCase();
  const code=text=>Object.keys(labels).find(k=>normalize(text)===normalize(labels[k]));
  const visible=node=>node.getClientRects().length && getComputedStyle(node).visibility!=='hidden' &&
    getComputedStyle(node).opacity!=='0' && !node.closest?.('[hidden],[aria-hidden=true],[inert]');
  const prefix=/^sort by(?:\s*:\s*|\s+|$)/;
  function control(doc){
    const nodes=[...doc.querySelectorAll('select,[role="combobox"],input[aria-label],button[aria-haspopup]')]
      .filter(n=>visible(n) && [n.getAttribute?.('aria-label'),n.innerText,
        ...Array.from(n.labels||[],l=>l.textContent),
        ...(n.getAttribute?.('aria-labelledby')||'').split(/\s+/).filter(Boolean).map(id=>doc.getElementById(id)?.textContent)]
        .some(v=>prefix.test(normalize(v))));
    const roots=nodes.filter(n=>!nodes.some(other=>other!==n && other.contains(n)));
    return roots.length===1?roots[0]:null;
  }
  function readSort(doc){
    const node=control(doc);
    if(!node)return null;
    if(node.tagName==='SELECT')return code(node.selectedOptions?.[0]?.textContent);
    const expanded=node.getAttribute?.('aria-expanded')==='true';
    const menu=node.querySelector?.('[role=listbox],[role=menu],[role=option]');
    const values=[node.getAttribute?.('aria-label'),node.getAttribute?.('aria-valuetext'),
      node.value,node.querySelector?.('input')?.value];
    if(!expanded && !menu)values.push(node.innerText);
    const found=new Set(values.map(v=>code(normalize(v).replace(prefix,''))).filter(Boolean));
    return found.size===1?[...found][0]:null;
  }
  function validate(expected){
    const url=new URL(location.href);
    const path=/^\/pdsearch\/([^/]+)\/?$/i.exec(url.pathname);
    if(url.origin!=='https://us.shein.com'||!path||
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
      if(url.origin==='https://us.shein.com')return url.pathname.match(/-p-(\d+)\.html$/i)?.[1];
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
  let observed=null;
  function observe(){
    const active=readSort(document);
    if(!active)return;
    const nodes=cards();
    if(observed && observed.code!==active){
      prior={...observed,selected:active};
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
      new MutationObserver(()=>{
        if(!scheduled){
          scheduled=true;
          requestAnimationFrame(()=>{scheduled=false;observe();});
        }
      }).observe(document,{subtree:true,childList:true,characterData:true,attributes:true,
                           attributeFilter:['aria-selected','aria-checked']});
    }
  }
  async function waitForSortedPage(expected,before,timeoutMs=20000){
    if(before===undefined){
      observe();
      before=prior;
    }
    const deadline=Date.now()+Math.min(20000,timeoutMs);
    let last=null,loading=false;
    do {
      validate(expected);
      const nodes=cards(),key=signature(nodes),pending=busy();
      loading ||= pending;
      const active=readSort(document);
      if(!before && observed && active && observed.code!==active){
        before=prior={...observed,selected:active};
      }
      const proof=verify(expected,before,{
        query:expected.query,code:active,page:1,
        ready:!pending && document.readyState==='complete',stable:last===key && active===expected.code,
        loaded:!!nodes.length || expected.empty(),
        replaced:before?.nodes.length && before.nodes.every(n=>!n.isConnected),
        changed:before?.signature && before.signature!==key,finished:(loading||before?.navigated)&&!pending,
      });
      if(proof && (!before||before.selected===active)){
        confirmedUrl=location.href;
        confirmation={...proof,round_id:expected.id};
        observed={code:active,nodes,signature:key};
        prior=null;
        return confirmation;
      }
      last=!pending && active===expected.code?key:null;
      await new Promise(resolve=>setTimeout(resolve,200));
    }while(Date.now()<deadline);
    throw Error('sort_timeout');
  }
  let confirmedUrl;
  async function confirm(expected){
    validate(expected);
    if(confirmation?.round_id===expected.id){
      if(confirmedUrl!==location.href || confirmation.sort_code!==expected.code || busy() || readSort(document)!==expected.code)throw Error('sort_changed');
      return confirmation;
    }
    return waitForSortedPage(expected);
  }
  return {control,visible,snapshot,busy,validate,labels,readSort,verify,waitForSortedPage,confirm};
})();
