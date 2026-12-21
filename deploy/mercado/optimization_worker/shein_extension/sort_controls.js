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
  function activate(combo,option){
    if(combo.tagName!=='SELECT'){option.click();return;}
    option.selected=true;
    for(const name of ['input','change'])combo.dispatchEvent(new Event(name,{bubbles:true}));
  }
  // Native handoff may happen long after the menu attempt. Never use an intervening redraw.
  function captureNative(event){
    if(!pending?.native || !event.isTrusted)return;
    const {combo,code}=pending;
    const option=item(combo,guard.labels[code]);
    if(!option || (event.target!==option&&!option.contains(event.target)))return;
    if(event.type==='keydown'&&!['Enter',' '].includes(event.key))return;
    pending.native=false;
    const current=guard.readSort(document);
    if(current&&current!==code&&guard.control(document)===combo&&!guard.busy())pending.before=guard.snapshot(code);
  }
  for(const name of ['pointerdown','click','keydown'])document.addEventListener(name,captureNative,true);
  async function run(m,env){
    const {id,code,attempt,offset,query}=m;
    const key=[id,code,offset].join('/');
    const result=(state,reason='',proof)=>({state,reason,attempt,document_id:env.documentId,
      selected:guard.readSort(document),...(proof?{proof}:{})});
    function validate(){
      const b=SheinTerm.binding(location.href);
      if(!attempt||m.document_id!==env.documentId || !['popular','rated'].includes(code) ||
        b?.id!==id || b.offset!==offset || b.sort!==code || b.query!==query ||
        document.hidden || norm(env.visibleQuery())!==norm(query))throw Error('sort_wrong_page');
      const headings=[...document.querySelectorAll('h1')].filter(guard.visible)
        .map(n=>n.textContent.trim().match(/^search results for\s*["“]([^"”]+)["”]/i)).filter(Boolean);
      if(headings.some(h=>norm(h[1])!==norm(query)))throw Error('sort_wrong_page');
    }
    const expected={id,code,query,validate,blocked:env.blocked,empty:env.empty};
    let uncertain=m.type==='SHEIN_SORT_CHECK';
    try{
      guard.validate(expected);
      let before;
      if(uncertain){
        if(pending?.key===key&&pending.proof){
          const cached=await guard.confirm(expected);
          if(cached!==pending.proof)throw Error('sort_action_unconfirmed');
          return result('verified','',cached);
        }
        if(pending?.key===key && pending.before)before=pending.before;
        else if(m.new_document)before={nodes:[],signature:'',selected:code,navigated:true};
        else throw Error('sort_action_unconfirmed');
      }else{
        const combo=guard.control(document),current=guard.readSort(document);
        if(m.type!=='SHEIN_SORT_PREPARE'||!combo||!enabled(combo)||!current||guard.busy())
          throw Error('sort_ambiguous');
        if(pending?.key===key && (!pending.proof || current!==code))throw Error('sort_action_unconfirmed');
        if(current!==code){
          const check=()=>{
            guard.validate(expected);
            if(guard.control(document)!==combo||!enabled(combo)||guard.readSort(document)!==current||guard.busy())
              throw Error('sort_changed');
          };
          const label=guard.labels[code],native=combo.tagName==='SELECT';
          pending={key,combo,code};
          if(!native){
            const closed=()=>combo.getAttribute('aria-expanded')==='false'&&!menuFor(combo);
            if(closed()){
              const buttons=[...combo.querySelectorAll('button,[role=button]')].filter(visible);
              if(buttons.length>1)throw Error('sort_ambiguous');
              const trigger=buttons[0]||combo;
              if(!await env.reserve('open'))throw Error('sort_changed');
              check();
              if(closed() && visible(trigger) && (trigger===combo||combo.contains(trigger)))trigger.click();
            }
            const end=Date.now()+(env.menuMs??2000);
            while(!item(combo,label) && Date.now()<end){
              await new Promise(resolve=>setTimeout(resolve,80));
              check();
            }
            if(!item(combo,label)){
              if(!closed())throw Error('sort_ambiguous');
              pending.native=true;
              return result('needs_native',combo.contains(document.activeElement)?'focus_only':'sort_menu_unopened');
            }
          }
          if(!item(combo,label))throw Error('sort_ambiguous');
          if(!await env.reserve('select'))throw Error('sort_changed');
          uncertain=true;
          check();
          const option=item(combo,label);
          if(!option)throw Error('sort_changed');
          before=pending.before=guard.snapshot(code);
          activate(combo,option);
        }
      }
      const proof=await guard.waitForSortedPage(expected,before,env.timeoutMs);
      pending={key,proof};
      return result('verified','',proof);
    }catch(e){
      return result(uncertain?'unknown':'blocked',e.message);
    }
  }
  return {run,nativePending:()=>pending?.native===true&&!pending.before&&guard.control(document)===pending.combo};
})();
