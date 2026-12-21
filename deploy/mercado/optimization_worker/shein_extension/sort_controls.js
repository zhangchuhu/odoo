'use strict';
globalThis.SheinSortControls=(()=>{
  const guard=SheinSort;
  const enabled=n=>!n.disabled && !n.closest?.('[aria-disabled=true],:disabled');
  const visible=n=>guard.visible(n) && enabled(n);
  const norm=s=>SheinTerm.normalize(s||'');
  let pending;
  function menuFor(combo){
    const linked=combo.getAttribute('aria-controls')||combo.getAttribute('aria-owns')||
      combo.querySelector?.('input')?.getAttribute?.('aria-controls');
    const menus=linked?linked.trim().split(/\s+/).map(id=>document.getElementById(id)).filter(Boolean):
      [...combo.querySelectorAll('[role=listbox],[role=menu]')];
    const shown=menus.filter(visible);
    if(shown.length>1)throw Error('sort_ambiguous');
    return shown[0];
  }
  function target(options,label){
    const matches=options.filter(n=>norm(n.innerText||n.textContent)===norm(label));
    if(matches.length>1)throw Error('sort_ambiguous');
    return matches[0];
  }
  function item(combo,label){
    if(combo.tagName==='SELECT')return target([...combo.options].filter(enabled),label);
    const menu=menuFor(combo);
    if(!menu || combo.getAttribute('aria-expanded')==='false'||menu.getAttribute('aria-busy')==='true')return;
    return target([...menu.querySelectorAll('[role=option],[role=menuitem],[role=menuitemradio],li')]
      .filter(visible),label);
  }
  const mode='native-sort-v2';
  // The browser owns all input. An event only requests verification, never capture.
  function diagnostics(){
    const p=pending;
    if(!p)return {};
    try{if(menuFor(p.combo))p.menuSeen=true;}catch{p.menuSeen=true;}
    return {menu_seen:!!p.menuSeen,expand_input:p.expandInput||'unknown'};
  }
  function captureNative(event){
    const p=pending;
    if(!p?.native || !event.isTrusted || Date.now()>=p.until)return;
    const {combo,code}=p;
    try{
      if(event.type==='pointerdown'&&(combo===event.target||combo.contains(event.target)))
        p.expandInput='observed';
      diagnostics();
      if(event.type==='keydown'&&!['Enter',' '].includes(event.key))return;
      if(combo.tagName==='SELECT'){
        if(event.type!=='change'||event.target!==combo||guard.readSort(document)!==code)return;
      }else{
        const option=item(combo,guard.labels[code]);
        if(!option || (event.target!==option&&!option.contains(event.target)))return;
      }
      guard.validate(p.expected);
      if(guard.control(document)!==combo||guard.busy())return;
      const latest=guard.snapshot(code);
      // Ignore intervening redraws while the menu was open. A select change
      // arrives after the selection, so use the stable ARM baseline for it.
      if(latest.code && latest.code!==code)p.before=latest;
      p.native=false;
      p.observer?.disconnect();
      p.notify();
    }catch{} // ambiguous or unrelated input leaves the attempt unconfirmed
  }
  for(const name of ['pointerdown','click','keydown','change'])document.addEventListener(name,captureNative,true);
  async function run(m,env){
    const {id,code,attempt,offset,query}=m;
    const key=[id,code,offset,attempt].join('/');
    const result=(state,reason='',proof)=>({state,reason,attempt,document_id:env.documentId,
      selected:guard.readSort(document),...(proof?{proof}:{})});
    function validate(){
      const b=SheinTerm.binding(location.href);
      if(m.mode!==mode||!attempt||m.document_id!==env.documentId || !['popular','rated'].includes(code) ||
        b?.id!==id || b.offset!==offset || b.sort!==code || b.query!==query ||
        document.hidden || norm(env.visibleQuery())!==norm(query))throw Error('sort_wrong_page');
      const headings=[...document.querySelectorAll('h1')].filter(guard.visible)
        .map(n=>n.textContent.trim().match(/^search results for\s*["“]([^"”]+)["”]/i)).filter(Boolean);
      if(headings.some(h=>norm(h[1])!==norm(query)))throw Error('sort_wrong_page');
    }
    const expected={id,code,query,validate,blocked:env.blocked,empty:env.empty};
    const checking=m.type==='SHEIN_SORT_CHECK';
    try{
      guard.validate(expected);
      if(checking){
        const p=pending;
        if(p?.key!==key||p.native)throw Error('sort_action_unconfirmed');
        const proof=p.proof?await guard.confirm(expected):
          await guard.waitForSortedPage(expected,p.before,env.timeoutMs);
        if(p!==pending||p.proof&&proof!==p.proof)throw Error('sort_changed');
        p.proof=proof;
        return result('verified','',proof);
      }
      // A verified page may be reused for the next bound sort or a committed pause.
      if(pending?.proof&&pending.key!==key)pending=null;
      const combo=guard.control(document),before=guard.snapshot(code);
      if(m.type!=='SHEIN_SORT_ARM'||pending||!combo||!enabled(combo)||!before.code||
        guard.busy()||document.readyState!=='complete'||(!before.nodes.length&&!env.empty()))
        throw Error('sort_ambiguous');
      await new Promise(resolve=>setTimeout(resolve,200));
      guard.validate(expected);
      const current=guard.snapshot(code);
      if(pending||guard.control(document)!==combo||!enabled(combo)||guard.busy()||
         current.code!==before.code||current.signature!==before.signature||
         before.nodes.some((n,i)=>n!==current.nodes[i]))throw Error('sort_changed');
      const native=current.code!==code;
      if(native&&(combo.tagName==='SELECT'||combo.getAttribute('aria-expanded')==='true'||menuFor(combo))&&
        !item(combo,guard.labels[code]))throw Error('sort_ambiguous');
      pending={key,combo,code,before:native?before:null,native,expected,notify:env.notify,until:Date.now()+90000};
      diagnostics();
      if(native&&typeof MutationObserver!=='undefined'){
        const observer=pending.observer=new MutationObserver(diagnostics);
        observer.observe(combo,{attributes:true,attributeFilter:['aria-expanded'],childList:true,subtree:true});
        setTimeout(()=>observer.disconnect(),90000);
      }
      return result(native?'armed':'already_selected');
    }catch(e){
      return result(checking?'unknown':'blocked',e.message);
    }
  }
  return {run,mode,diagnostics,nativePending:()=>pending?.native===true&&guard.control(document)===pending.combo};
})();
