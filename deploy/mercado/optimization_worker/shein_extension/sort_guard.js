'use strict';
globalThis.SheinSort = (() => {
  const labels={popular:'Most Popular',rated:'Top Rated',recommend:'Recommend'};
  const normalize=s=>String(s||'').trim().replace(/\s+/g,' ').toLowerCase();
  const code=text=>Object.keys(labels).find(k=>normalize(text)===normalize(labels[k]));
  const visible=node=>node.getClientRects().length && getComputedStyle(node).visibility!=='hidden';
  function readSort(doc){
    const found=new Set();
    // The current sort is a combobox with a nested input on the US desktop page.
    // Its input value is absent from innerText, and the open menu lists every sort.
    for(const node of doc.querySelectorAll('[role="combobox"],input[aria-label]')){
      if(!visible(node))continue;
      const label=normalize(node.getAttribute?.('aria-label'));
      const text=normalize(node.innerText);
      const prefix=/^sort by(?:\s*:\s*|\s+|$)/;
      if(!prefix.test(label) && !prefix.test(text))continue;
      const input=node.querySelector?.('input');
      for(const value of [label.replace(prefix,''),text.replace(prefix,''),node.value,input?.value]){
        const current=code(value);
        if(current)found.add(current);
      }
    }
    if(found.size)return found.size===1?[...found][0]:null;
    for(const node of doc.querySelectorAll('select,[aria-selected=true],[aria-checked=true],button,span,div')){
      if(node.childElementCount>6 || !visible(node))continue;
      const text=node.selectedOptions?.[0]?.textContent||node.innerText;
      const current=code(text?.replace(/^sort by\s*/i,''));
      if(current && (/^sort by\s/i.test(text)||node.selectedOptions||
          node.matches('[aria-selected=true],[aria-checked=true]')))found.add(current);
    }
    return found.size===1?[...found][0]:null;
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
  const cards=()=>Array.from(document.querySelectorAll('a[href*="-p-"]')).filter(visible).slice(0,8);
  const signature=nodes=>nodes.map(n=>n.href).join('|');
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
      const url=new URL(location.href);
      const path=/^\/pdsearch\/([^/]+)\/?$/i.exec(url.pathname);
      if(url.origin!=='https://us.shein.com'||!path)throw Error('sort_wrong_page');
      const nodes=cards(),key=signature(nodes);
      const busy=!!document.querySelector('main [aria-busy=true], [role=progressbar][aria-label*=load i]');
      loading ||= busy;
      const page=document.querySelector('[aria-current=page]')?.innerText;
      const active=readSort(document);
      if(!before && observed && active && observed.code!==active){
        before=prior={...observed,selected:active};
      }
      const proof=verify(expected,before,{
        query:decodeURIComponent(path[1]),code:active,blocked:expected.blocked(),
        page:Number(page||url.searchParams.get('page')||url.searchParams.get('page_num')||1),
        ready:!busy && document.readyState==='complete',stable:last===key,
        loaded:!!nodes.length || expected.empty(),
        replaced:before?.nodes.length && before.nodes.every(n=>!n.isConnected),
        changed:before?.signature && before.signature!==key,finished:loading&&!busy,
      });
      if(proof && (!before||before.selected===active)){
        confirmation={...proof,round_id:expected.id};
        observed={code:active,nodes,signature:key};
        prior=null;
        return confirmation;
      }
      last=key;
      await new Promise(resolve=>setTimeout(resolve,200));
    }while(Date.now()<deadline);
    throw Error('sort_timeout');
  }
  async function confirm(expected){
    if(confirmation?.round_id===expected.id){
      if(readSort(document)!==expected.code || expected.blocked())throw Error('sort_changed');
      return confirmation;
    }
    return waitForSortedPage(expected);
  }
  return {readSort,verify,waitForSortedPage,confirm};
})();
