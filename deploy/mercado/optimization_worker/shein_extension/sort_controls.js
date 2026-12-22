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
  const mode='native-sort-v5';
  // The browser owns all input. An event only requests verification, never capture.
  let generation=0;
  function clear(){
    generation++;
    clearTimeout(pending?.wake);
    pending?.observer?.disconnect();
    pending=null;
  }
  document.addEventListener('visibilitychange',()=>{if(document.hidden)clear();});
  for(const name of ['pagehide','hashchange','popstate','resize']){
    globalThis.addEventListener?.(name,clear);
  }
  // Wait for the second stable sample even if the last DOM change was the final one.
  function wake(p){
    if(!p.stable||p.wake||p.native||p!==pending)return;
    p.wake=setTimeout(()=>{
      p.wake=null;
      if(p===pending&&!p.native&&!document.hidden)p.stable();
    },220);
  }
  function watch(p){
    if(typeof MutationObserver==='undefined')return;
    const observer=p.observer=new MutationObserver(records=>{
      if(p!==pending)return;
      if(document.hidden||SheinTerm.homeQuery(location.href)!==norm(p.expected.query)){clear();return;}
      if(p.native){diagnostics();return;}
      // Include a busy pulse that started and finished between status reads.
      if(guard.busy()||records.some(r=>r.attributeName==='aria-busy'&&r.oldValue==='true'&&
        r.target.matches('.product-list-v2__section, .product-list-v2__section .product-list'))){
        p.loading=true;p.last=null;
      }
      if(p.scheduled||p.proof)return;
      p.scheduled=true;
      requestAnimationFrame(()=>{
        p.scheduled=false;
        if(p!==pending||p.native||p.proof)return;
        try{p.proof=guard.sample(p.expected,p);}catch(e){p.error=e.message;}
        wake(p);
      });
    });
    observer.observe(document,{attributes:true,attributeOldValue:true,
      attributeFilter:['aria-expanded','aria-busy','aria-selected'],childList:true,subtree:true});
  }
  function diagnostics(){
    const p=pending;
    if(!p)return {};
    try{if(menuFor(p.combo))p.menuSeen=true;}catch{p.menuSeen=true;}
    return {sort_attempt:p.attempt,selected_at:p.selectedAt,menu_seen:!!p.menuSeen,expand_input:p.expandInput||'unknown'};
  }
  function captureNative(event){
    const p=pending;
    if(!p?.native || !event.isTrusted)return;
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
      // Capture the list at trusted input even if the expanded menu hides
      // its old value. Earlier redraws are never evidence of this selection.
      p.before=guard.snapshot(code);
      p.selectedAt=Date.now();
      p.native=false;
      p.last=null;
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
      if(m.mode!==mode||!attempt||m.document_id!==env.documentId || !['popular','rated'].includes(code) ||
        !(/^[a-f0-9]{64}$/).test(id)||!Number.isSafeInteger(offset)||offset<0||
        SheinTerm.homeQuery(location.href)!==norm(query)||
        document.hidden || norm(env.visibleQuery())!==norm(query))throw Error('sort_wrong_page');
      const headings=[...document.querySelectorAll('h1')].filter(guard.visible)
        .map(n=>n.textContent.trim().match(/^search results for\s*["“]([^"”]+)["”]/i)).filter(Boolean);
      if(headings.some(h=>norm(h[1])!==norm(query)))throw Error('sort_wrong_page');
    }
    const expected={id,code,query,validate,blocked:env.blocked,empty:env.empty};
    const checking=['SHEIN_SORT_CHECK','SHEIN_SORT_RECHECK'].includes(m.type);
    if(m.type==='SHEIN_SORT_CANCEL'){
      if(m.mode===mode&&m.document_id===env.documentId&&pending?.key===key)clear();
      return result('cancelled');
    }
    try{
      guard.validate(expected);
      if(m.type==='SHEIN_SORT_VALIDATE')return result('valid');
      if(checking){
        const p=pending;
        if(p?.key!==key||p.native)throw Error('sort_action_unconfirmed');
        if(p.error)throw Error(p.error);
        if(m.type==='SHEIN_SORT_RECHECK'&&!p.proof)throw Error('sort_action_unconfirmed');
        const proof=p.proof?await guard.confirm(expected):guard.sample(expected,p);
        if(!proof){
          if(p.last && Date.now()-p.last.at<200)wake(p);
          return result('pending');
        }
        if(p!==pending||p.proof&&proof!==p.proof)throw Error('sort_changed');
        if(m.type==='SHEIN_SORT_RECHECK'){
          const now=guard.snapshot(code);
          if(!p.last||now.signature!==p.last.key||p.last.nodes.some((n,i)=>n!==now.nodes[i]))
            throw Error('sort_changed');
          clearTimeout(p.wake);
          p.observer?.disconnect();
        }
        p.proof=proof;
        return result('verified','',proof);
      }
      // A verified page may be reused for the next bound sort or a committed pause.
      if(pending?.proof&&pending.key!==key)clear();
      const combo=guard.control(document),before=guard.snapshot(code);
      if(m.type!=='SHEIN_SORT_ARM'||pending||!combo||!enabled(combo)||!before.code||
        guard.busy()||document.readyState!=='complete'||(!before.nodes.length&&!env.empty()))
        throw Error('sort_ambiguous');
      const initialGeneration=generation;
      await new Promise(resolve=>setTimeout(resolve,200));
      guard.validate(expected);
      const current=guard.snapshot(code);
      if(generation!==initialGeneration||pending||guard.control(document)!==combo||!enabled(combo)||guard.busy()||
         current.code!==before.code||current.signature!==before.signature||
         before.nodes.some((n,i)=>n!==current.nodes[i]))throw Error('sort_changed');
      const native=current.code!==code;
      if(native&&(combo.tagName==='SELECT'||combo.getAttribute('aria-expanded')==='true'||menuFor(combo))&&
        !item(combo,guard.labels[code]))throw Error('sort_ambiguous');
      pending={key,attempt,combo,code,before:native?before:null,native,expected,notify:env.notify,stable:env.stable};
      diagnostics();
      watch(pending);
      return result(native?'armed':'already_selected');
    }catch(e){
      return result(checking?'unknown':'blocked',e.message);
    }
  }
  return {run,mode,diagnostics,nativePending:()=>pending?.native===true&&guard.control(document)===pending.combo};
})();
