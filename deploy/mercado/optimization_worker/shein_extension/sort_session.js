'use strict';
// All transitions run under the term lock. The page interaction itself never holds it.
globalThis.SheinSortSession=(()=>{
  const capability='controls-v1';
  const failures=new Set(['visual_uncalibrated','visual_ambiguous','visual_menu_unopened']);
  const outcomes=new Set(['hover_unavailable','hover_opened','hover_no_menu','expand_opened','menu_lost',
    'visual_arrow','visual_option','visual_both']);
  function remaining(s){
    if(!s)return null;
    const elapsed=Date.now()-s.since;
    return Number.isFinite(elapsed)&&elapsed>=0?Math.max(0,60000-elapsed):0;
  }
  const canTakeOver=(s,cap)=>s?.state==='needs_native'&&s.owner==='extension'&&
    s.document_id===cap.document_id&&s.selection_state==='none'&&cap.native_pending!==false&&
    !!cap.selected&&s.selected===cap.selected&&cap.selected!==s.target&&remaining(s)>0;
  function visualCapabilities(cap){
    const visual_capability='visual-native-v1';
    return {visual_capability,page_visual_capability:cap?.sort_capability===capability&&
      cap.visual_capability===visual_capability?visual_capability:null};
  }
  const keyOf=b=>'sort:'+b.id+':'+b.offset+':'+b.sort;
  const active=new Set(['preparing','verifying','native_active','needs_native']);
  function create(api,sessionId,lock,begin){
    const {session,local}=api.storage;
    const get=async(store,key)=>(await store.get(key))[key];
    const save=async(key,s)=>session.set({[key]:s});
    async function persist(key,s){
      const {term_id,offset,target,attempt,owner,since,selection_state,document_id}=s;
      await local.set({[key]:{term_id,offset,target,attempt,owner,since,selection_state,document_id}});
      await save(key,s);
    }
    async function inspect(tab,b){
      const [now]=await api.tabs.query({active:true,lastFocusedWindow:true});
      if(!tab.active||now?.id!==tab.id||now.windowId!==tab.windowId||now.url!==tab.url||
         keyOf(SheinTerm.binding(tab.url)||{})!==keyOf(b))throw Error('window_unavailable');
      const cap=await api.tabs.sendMessage(tab.id,{type:'SHEIN_SORT_CAPABILITIES'}).catch(()=>null);
      if(cap?.sort_capability!==capability||!cap.document_id)throw Error('sort_extension_upgrade_required');
      if(cap.blocked)throw Error('verification_required');
      return cap;
    }
    async function claimOwner(key,s,owner){
      const durableKeys=local.getKeys?await local.getKeys():Object.keys(await local.get(null));
      if(durableKeys.some(k=>k!==key&&k.startsWith('sort:'+s.term_id+':')))throw Error('sort_binding_conflict');
      const all=await session.get(null);
      if(Object.entries(all).some(([k,v])=>k.startsWith('sort:')&&k!==key &&
         (v.term_id===s.term_id && (v.target!==s.target||v.state!=='collecting') || (v.tab===s.tab && active.has(v.state)&&Date.now()-v.since<60000))))
        throw Error('sort_binding_conflict');
      s.attempt=crypto.randomUUID();
      s.owner=owner;
      s.phase=owner==='native'?'native_handoff':'extension_open';
      s.state=owner==='native'?'native_active':'preparing';
      s.selection_state=owner==='native'?'reserved':'none';
      await persist(key,s);
    }
    async function reserveSelection(m,sender){
      const tab=sender.tab,b=SheinTerm.binding(tab?.url);
      if(sender.frameId!==0||!b||b.id!==m.id||b.offset!==m.offset||b.sort!==m.code)return false;
      const key=keyOf(b),s=await get(session,key);
      if(!s||s.owner!=='extension'||s.state!=='preparing'||s.attempt!==m.attempt||
        s.tab!==tab.id || s.window!==tab.windowId || s.document_id!==m.document_id ||
        s.session!==await sessionId() || s.selection_state!=='none' || Date.now()-s.since>=60000)return false;
      if((await inspect(tab,b)).document_id!==s.document_id)return false;
      if(m.phase==='open'&&!s.opened)s.opened=true;
      else if(m.phase==='select')s.selection_state='reserved';
      else return false;
      await persist(key,s);
      return Date.now()-s.since<60000;
    }
    async function settleSelection(key,m,r){
      const s=await get(session,key);
      if(!s||s.attempt!==m.attempt||!['preparing','verifying'].includes(s.state))return;
      try{
        const tab=await api.tabs.get(s.tab),b=SheinTerm.binding(tab.url);
        if(!b||keyOf(b)!==key||b.query!==m.query||tab.windowId!==s.window||
          s.session!==await sessionId()||s.marker!==new URL(tab.url).hash||
          r?.attempt!==s.attempt||r.document_id!==s.document_id)throw Error();
        const cap=await inspect(tab,b);
        if(cap.document_id!==s.document_id||!remaining(s))throw Error();
        s.selected=cap.selected;
        if(r.state==='needs_native'&&s.state==='preparing'&&s.selection_state==='none'&&cap.selected!==b.sort){
          s.state='needs_native';s.reason=r.reason==='focus_only'?'focus_only':'sort_menu_unopened';await save(key,s);return;
        }
        if(r.state==='blocked'&&s.selection_state==='none'){
          s.state='blocked';
          s.reason=['verification_required','sort_wrong_page','sort_ambiguous','sort_changed'].includes(r.reason)?
            r.reason:'sort_action_unconfirmed';await save(key,s);return;
        }
        const p=r.proof;
        if(r.state!=='verified'||cap.selected!==b.sort||p?.sort_code!==b.sort||p.round_id!==b.id||
          p.query!==b.query||p.page!==1||!['initial','replaced','changed','loaded'].includes(p.refresh)||
          (s.selection_state!=='none'&&p.refresh==='initial'))throw Error();
        s.phase='capture';s.state='collecting';s.selection_state='observed';s.reason='';s.refresh=p.refresh;
        s.elapsed_ms=Date.now()-s.since;
        await persist(key,s);
        if(!remaining(s))throw Error('sort_action_unconfirmed');
        await begin(tab,b,s.document_id,s.since+60000);
        await local.remove(key);
      }catch{
        s.state='unknown';s.selection_state='unknown';
        s.reason=r?.reason==='sort_timeout'?'sort_refresh_unconfirmed':'sort_action_unconfirmed';
        await persist(key,s);
      }
    }
    function dispatch(key,s,b,check=false,newDocument=false){
      const m={type:check?'SHEIN_SORT_CHECK':'SHEIN_SORT_PREPARE',id:b.id,code:b.sort,query:b.query,
        offset:b.offset,attempt:s.attempt,document_id:s.document_id,new_document:newDocument};
      void api.tabs.sendMessage(s.tab,m).catch(()=>null)
        .then(r=>lock(()=>settleSelection(key,m,r))).catch(()=>{}); // durable reservation survives a lost response
    }
    async function action(m,tab,b,resume=false){
      const cap=await inspect(tab,b),key=keyOf(b),sessionKey=await sessionId();
      let s=await get(session,key);
      const disk=await get(local,key);
      if(disk && s && (disk.attempt!==s.attempt||disk.selection_state!==s.selection_state))s=null;
      if(resume && s?.state==='collecting' && s.selection_state==='observed' && !disk){
        // A committed zero-batch pause can be retried without replaying a selection.
        if(cap.selected!==b.sort)throw Error('sort_action_unconfirmed');
        s=null;
      }
      if(!s && disk)s={...disk,state:'unknown',selection_state:'unknown',reason:'sort_action_unconfirmed'};
      if(s && (s.session!==sessionKey||s.tab!==tab.id||s.window!==tab.windowId||
        s.marker!==new URL(tab.url).hash)){
        if(!['status','start'].includes(m.action))throw Error('sort_action_unconfirmed');
        return {sort_capability:capability,sort_state:{term_id:b.id,target:b.sort,offset:b.offset,state:'unknown',
          reason:'sort_action_unconfirmed',can_take_over:false,remaining_ms:0}};
      }
      const expired=s&&!remaining(s);
      if(s&&active.has(s.state)&&expired){
        s.state='unknown';s.reason='sort_action_unconfirmed';await save(key,s);
      }
      if(m.action==='start'&&!s){
        s={term_id:b.id,offset:b.offset,target:b.sort,marker:new URL(tab.url).hash,tab:tab.id,window:tab.windowId,
          session:sessionKey,document_id:cap.document_id,since:Date.now(),selected:cap.selected};
        await claimOwner(key,s,'extension');
        dispatch(key,s,b);
      }else if(m.action==='takeOver'){
        if(!canTakeOver(s,cap)||s.attempt!==m.attempt)throw Error('sort_action_unconfirmed');
        await claimOwner(key,s,'native');
      }else if(m.action==='reportNativeBlocked'){
        // Only a still-armed page can attest that no matching selection was observed.
        if(s?.state!=='native_active'||s.owner!=='native'||s.selection_state!=='reserved'||
           s.attempt!==m.attempt||s.document_id!==cap.document_id||cap.native_pending!==true||
           !cap.selected||cap.selected!==s.selected||cap.selected===s.target||expired||
           !failures.has(m.native_result))throw Error('sort_action_unconfirmed');
        s.state='blocked';s.native_result=m.native_result;
        s.reason=m.native_result==='visual_menu_unopened'?'sort_native_menu_unopened':'sort_native_unavailable';
        await save(key,s);
      }else if(m.action==='verifyAndStart'){
        if(!s||expired||!['native_active','unknown'].includes(s.state)||s.attempt!==m.attempt||
          s.selection_state==='none')throw Error('sort_action_unconfirmed');
        s.phase='verify';
        if(s.owner==='native')s.native_result=outcomes.has(m.native_result)?m.native_result:'unknown';
        const changed=s.document_id!==cap.document_id;
        s.document_id=cap.document_id;s.state='verifying';s.checked=Date.now();s.attempt=crypto.randomUUID();
        await persist(key,s);dispatch(key,s,b,true,changed);
      }
      const view=s||{state:'ready',term_id:b.id,offset:b.offset,target:b.sort};
      const {marker,session:ignored,...safe}=view;
      return {sort_capability:capability,
        ...visualCapabilities(!s||s.document_id===cap.document_id?cap:null),
        sort_state:{...safe,selected:cap.selected,
        remaining_ms:remaining(s),can_take_over:canTakeOver(s,cap)}};
    }
    return {action,reserve:reserveSelection};
  }
  return {create,visualCapabilities};
})();
