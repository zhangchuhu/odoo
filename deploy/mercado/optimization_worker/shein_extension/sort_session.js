'use strict';
// All writes run under shein-term-action. ARM only reads the page; CHECK
// completes asynchronously, even if Chrome closes the original popup.
globalThis.SheinSortSession=(()=>{
  const mode='native-sort-v4',capability='controls-v1';
  const open=new Set(['arming','native_active','verifying','verified']);
  const actions=['status','attach'];
  async function ensureFocused(api,tab){
    const focused=await api.windows.getLastFocused();
    if(!focused.focused||focused.id!==tab.windowId||focused.type!=='normal')
      throw Error('window_unavailable');
  }
  async function context(api,phase,tab,b,doc){
    const result=await bounded(api.runtime.sendNativeMessage('local.odoo.collector_binding',{
      operation:'shein_sort_context',phase,tab_id:tab.id,window_id:tab.windowId,
      fragment:new URL(tab.url).hash,document_id:doc,term_id:b.id,offset:b.offset,sort_code:b.sort
    }));
    if(!result?.ok||result.protocol!==mode||
       result.next!==({attach:'armed',before_begin:'begin',resume:'resume'})[phase])
      throw Error('sort_binding_conflict');
  }
  const keyOf=b=>'sort:v4:'+b.id+':'+b.offset+':'+b.sort;
  function visualCapabilities(cap){
    const visual_capability='visual-native-v1';
    return {mode,page_mode:cap?.mode===mode?mode:null,visual_capability,
      page_visual_capability:cap?.sort_capability===capability&&
        cap.visual_capability===visual_capability?visual_capability:null};
  }
  async function uniqueTab(api,tab,b){
    const marked=(await api.tabs.query({url:'https://us.shein.com/*'})).filter(t=>{
      const parsed=SheinTerm.binding(t.url);
      return parsed?.id===b.id&&!parsed.ack&&parsed.offset===b.offset;
    });
    const saved=(await api.storage.session.get('source:'+keyOf(b)))['source:'+keyOf(b)];
    if(marked.length!==1||marked[0].id!==tab.id||
       (saved&&(saved.tab!==tab.id||saved.window!==tab.windowId)))throw Error('sort_binding_conflict');
  }
  function transition(s,state){s.phase=s.state=state;}
  // Transport protection only. Never resend an input or start command.
  async function bounded(promise,ms=15000){
    let timer;
    try{
      return await Promise.race([promise,new Promise((_,reject)=>{
        timer=setTimeout(()=>reject(Error('message_unavailable')),ms);
      })]);
    }finally{clearTimeout(timer);}
  }
  function create(api,sessionId,lock,begin){
    const {session,local}=api.storage;
    const get=async(store,key)=>(await store.get(key))[key];
    async function persist(key,s){
      // Leave a tombstone across extension reload. No URL or page data on disk.
      s.revision=(s.revision||0)+1;
      const fields=['mode','attempt','owner','term_id','offset','target','state','phase','since','revision',
        'selection_state','reason','elapsed_ms','begin_count','expand_input','menu_seen','refresh','native_result'];
      await local.set({[key]:Object.fromEntries(fields.filter(k=>k in s).map(k=>[k,s[k]]))});
      await session.set({[key]:s});
    }
    function diagnostics(s,cap){
      s.expand_input=cap.expand_input==='observed'?'observed':s.expand_input||'unknown';
      s.menu_seen=s.menu_seen===true||cap.menu_seen===true;
    }
    async function trace(s,phase){
      try{
        await api.runtime.sendNativeMessage('local.odoo.collector_binding',{
          operation:'shein_sort_event',phase,tab_id:s.tab,window_id:s.window,document_id:s.document_id,
          fragment:s.marker,term_id:s.term_id,sort_code:s.target,offset:s.offset
        });
      }catch{} // Events have no authority and are never retried.
    }
    async function stop(key,s,reason,state='unknown'){
      transition(s,state);s.reason=reason;s.elapsed_ms=Date.now()-s.since;
      await persist(key,s);
      await trace(s,reason);
      if(!s.begin_count){
        void api.tabs.sendMessage(s.tab,{type:'SHEIN_SORT_CANCEL',mode,attempt:s.attempt,
          document_id:s.document_id,id:s.term_id,code:s.target,offset:s.offset}).catch(()=>{});
      }
    }
    async function inspect(tab,b){
      await ensureFocused(api,tab);
      const [now]=await api.tabs.query({active:true,lastFocusedWindow:true});
      const binding=SheinTerm.binding(tab.url);
      if(!tab.active||now?.id!==tab.id||now.windowId!==tab.windowId||now.url!==tab.url||
        !binding?.fullPage||binding.query!==b.query||keyOf(binding)!==keyOf(b))throw Error('window_unavailable');
      const cap=await bounded(api.tabs.sendMessage(tab.id,{type:'SHEIN_SORT_CAPABILITIES'})).catch(()=>null);
      if(cap?.mode!==mode||cap.sort_capability!==capability||cap.visual_capability!=='visual-native-v1'||!cap.document_id)throw Error('sort_extension_upgrade_required');
      if(cap.blocked)throw Error('verification_required');
      return cap;
    }
    async function matches(s,tab,cap){
      return s.mode===mode&&s.owner==='native'&&s.tab===tab.id&&s.window===tab.windowId&&
        s.marker===new URL(tab.url).hash&&s.document_id===cap.document_id&&s.session===await sessionId();
    }
    async function load(key){
      const s=await get(session,key),disk=await get(local,key);
      if(!s&&!disk)return null;
      if(s?.mode===mode&&Number.isSafeInteger(s.revision)&&((!disk&&s.state==='collecting')||
        (disk?.mode===mode&&disk.attempt===s.attempt&&disk.state===s.state&&disk.revision===s.revision)))return s;
      return {state:'unknown',reason:'sort_action_unconfirmed'};
    }
    function request(s,b,type){
      return {type,mode,id:b.id,code:b.sort,query:b.query,offset:b.offset,attempt:s.attempt,document_id:s.document_id};
    }
    function proofOf(r,s,b){
      const p=r?.proof;
      if(r?.state!=='verified'||r.attempt!==s.attempt||r.document_id!==s.document_id||
        p?.sort_code!==b.sort||p.round_id!==b.id||p.query!==b.query||p.page!==1||
        !(s.initial?['initial']:['replaced','changed','loaded']).includes(p.refresh))throw Error();
      return p;
    }
    async function settle(key,b,attempt,r){
      const s=await load(key);
      if(s?.state!=='verifying'||s.attempt!==attempt)return;
      let reason='sort_action_unconfirmed';
      try{
        const tab=await api.tabs.get(s.tab),cap=await inspect(tab,b);
        diagnostics(s,cap);
        if(cap.sort_attempt!==s.attempt||!await matches(s,tab,cap)||r?.attempt!==s.attempt||r.document_id!==s.document_id)throw Error();
        if(r.state==='pending'){
          if(recheck.delete(attempt))check(key,s,b);
          return;
        }
        recheck.delete(attempt);
        if(r.reason==='sort_unconfirmed')reason=r.reason;
        if(cap.selected!==b.sort)throw Error();
        if(r.reason==='sort_refresh_unconfirmed')reason=r.reason;
        s.refresh=proofOf(r,s,b).refresh;
        transition(s,'verified');
        await persist(key,s);
        await trace(s,'verified');
        await capture(key,s,b);
      }catch{await stop(key,s,reason);}
    }
    const checks=new Set(),recheck=new Set();
    function check(key,s,b){
      if(checks.has(s.attempt)){recheck.add(s.attempt);return;}
      checks.add(s.attempt);
      void bounded(api.tabs.sendMessage(s.tab,request(s,b,'SHEIN_SORT_CHECK')))
        .catch(()=>null).then(r=>lock(async()=>{
          checks.delete(s.attempt);
          await settle(key,b,s.attempt,r);
        })).catch(()=>{});
    }
    async function verify(key,s,b,initial=false,selectedAt){
      if(!initial&&(!Number.isSafeInteger(selectedAt)||selectedAt<s.since))throw Error('sort_action_unconfirmed');
      s.initial=initial;
      s.selection_state=initial?'initial':'observed';
      transition(s,'verifying');
      await persist(key,s);
      await trace(s,s.selection_state);
      check(key,s,b);
    }
    async function capture(key,s,b){
      try{
        const source=await api.tabs.get(s.tab);
        await uniqueTab(api,source,b);
        await context(api,'before_begin',source,b,s.document_id);
        const current=await load(key);
        if(current?.revision!==s.revision||current.attempt!==s.attempt||current.state!=='verified')throw Error();
        const r=await bounded(api.tabs.sendMessage(s.tab,request(s,b,'SHEIN_SORT_RECHECK')));
        const tab=await api.tabs.get(s.tab),cap=await inspect(tab,b);
        if(cap.sort_attempt!==s.attempt||!await matches(s,tab,cap)||cap.selected!==b.sort||
           proofOf(r,s,b).refresh!==s.refresh||s.begin_count!==0)throw Error();
        s.begin_count=1;
        transition(s,'starting');
        await persist(key,s);
        const final=await inspect(tab,b);
        if(final.sort_attempt!==s.attempt||final.selected!==b.sort||!await matches(s,tab,final))throw Error();
        await begin(tab,b,s.document_id);
        transition(s,'collecting');
        await session.set({[key]:s});
        await local.remove(key);
        await trace(s,'collecting');
      }catch{await stop(key,s,'sort_action_unconfirmed');}
    }
    async function observed(m,sender,stable=false){
      const tab=sender.tab,b=SheinTerm.binding(tab?.url);
      if(m.mode!==mode||sender.frameId!==0||!b?.fullPage||b.id!==m.id||b.offset!==m.offset||
         b.sort!==m.code||b.query!==m.query||new URL(sender.url).origin!=='https://us.shein.com')return false;
      const key=keyOf(b),s=await load(key);
      if(!s||s.attempt!==m.attempt||s.document_id!==m.document_id)return false;
      if(stable&&s.state==='verifying'&&s.tab===tab.id&&s.window===tab.windowId){
        check(key,s,b);
        return true;
      }
      if(stable||s.state!=='native_active')return false;
      const cap=await inspect(tab,b);
      if(cap.sort_attempt!==s.attempt||!await matches(s,tab,cap))return false;
      diagnostics(s,cap);
      await verify(key,s,b,false,cap.selected_at??null);
      return true;
    }
    async function start(tab,b,cap,key,since){
      const keys=local.getKeys?await local.getKeys():Object.keys(await local.get(null));
      if(keys.some(k=>k.startsWith('sort:v4:'+b.id+':')))throw Error('sort_binding_conflict');
      const all=await session.get(null);
      if(Object.entries(all).some(([k,v])=>k.startsWith('sort:v4:')&&k!==key&&
        ((v.term_id===b.id&&(v.target!==b.sort||v.state!=='collecting'))||
         (v.tab===tab.id&&open.has(v.state)&&v.document_id===cap.document_id))))throw Error('sort_binding_conflict');
      const s={mode,term_id:b.id,offset:b.offset,target:b.sort,marker:new URL(tab.url).hash,
        tab:tab.id,window:tab.windowId,session:await sessionId(),document_id:cap.document_id,
        since,selected:cap.selected,attempt:crypto.randomUUID(),owner:'native',selection_state:'none',
        state:'arming',phase:'arming',begin_count:0};
      await persist(key,s);
      try{
        const r=await bounded(api.tabs.sendMessage(tab.id,request(s,b,'SHEIN_SORT_ARM')));
        if(r?.attempt!==s.attempt||r.document_id!==s.document_id)throw Error();
        if(r.state==='blocked'){
          const safe=['verification_required','sort_wrong_page','sort_changed','sort_ambiguous'];
          await stop(key,s,safe.includes(r.reason)?r.reason:'sort_action_unconfirmed','blocked');
          return s;
        }
        const current=await bounded(inspect(tab,b));
        if(current.sort_attempt!==s.attempt||!await matches(s,tab,current)||!s.selected||
           s.selected!==r.selected||s.selected!==current.selected)throw Error();
        diagnostics(s,current);
        if(r.state==='already_selected'&&s.selected===b.sort)await verify(key,s,b,true);
        else if(r.state==='armed'&&s.selected!==b.sort&&current.native_pending===true){
          transition(s,'native_active');s.selection_state='reserved';
          await persist(key,s);
        }else throw Error();
      }catch{await stop(key,s,'sort_action_unconfirmed');}
      return s;
    }
    async function action(m,tab,b,resume=false,continueSaved){
      const since=Date.now();
      if(!actions.includes(m.action)||m.mode!==mode)throw Error('sort_extension_upgrade_required');
      const cap=await inspect(tab,b),key=keyOf(b);
      if(m.action!=='status'&&(m.document_id!==cap.document_id||m.offset!==b.offset||
         m.target!==b.sort||m.window!==tab.windowId||m.query!==b.query))throw Error('sort_binding_conflict');
      let s=await load(key),next='waiting';
      if(resume==='same'){
        if(s?.state!=='collecting'||s.begin_count!==1||cap.selected!==b.sort||
           !await matches(s,tab,cap)||s.attempt!==cap.sort_attempt)
          s={state:'unknown',reason:'sort_action_unconfirmed'};
        else if(m.action==='attach'){
          await uniqueTab(api,tab,b);
          await context(api,'resume',tab,b,cap.document_id);
          await continueSaved?.(s);
        }
      }
      if(s&&(!await matches(s,tab,cap))){
        s={state:'unknown',reason:'sort_action_unconfirmed'};
      }else if(s&&['arming','starting'].includes(s.state)){
        await stop(key,s,'sort_action_unconfirmed');
      }else if(s&&open.has(s.state)){
        diagnostics(s,cap);
        if(cap.sort_attempt!==s.attempt)await stop(key,s,'sort_action_unconfirmed');
      }
      if(m.action==='attach'&&!s){
        await uniqueTab(api,tab,b);
        await context(api,'attach',tab,b,cap.document_id);
        s=await start(tab,b,cap,key,since);
        if(s.state==='native_active'){await trace(s,'switch');next='switch';}
      }
      if(s?.state==='collecting')next='collecting';
      if(['unknown','blocked'].includes(s?.state))next='blocked';
      const {marker,session:ignored,...safe}=s||{state:'ready',document_id:cap.document_id};
      return {sort_capability:capability,...visualCapabilities(cap),next,
        sort_state:{...safe,term_id:b.id,offset:b.offset,target:b.sort,selected:cap.selected,
          elapsed_ms:s?.elapsed_ms??(s?.since?Math.max(0,Date.now()-s.since):0)}};
    }
    // A toolbar popup keeps its parent window. Switching windows revokes
    // outstanding attempts even when the original window later regains focus.
    function invalidateWhere(invalid){
      void lock(async()=>{
        for(const [key,s] of Object.entries(await session.get(null))){
          if(!key.startsWith('sort:v4:')||s.mode!==mode||!open.has(s.state)||!invalid(s))continue;
          if((await load(key))?.attempt===s.attempt)await stop(key,s,'window_unavailable');
        }
      }).catch(()=>{});
    }
    api.windows?.onFocusChanged?.addListener(id=>invalidateWhere(s=>s.window!==id));
    api.tabs.onActivated?.addListener(({windowId,tabId})=>
      invalidateWhere(s=>s.window===windowId&&s.tab!==tabId));
    api.tabs.onRemoved?.addListener(id=>invalidateWhere(s=>s.tab===id));
    return {action,observed,stable:(m,sender)=>observed(m,sender,true)};
  }
  return {create,context,ensureFocused,uniqueTab,keyOf,visualCapabilities,mode,actions};
})();
