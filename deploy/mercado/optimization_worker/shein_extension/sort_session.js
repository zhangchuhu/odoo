'use strict';
// All writes run under shein-term-action. ARM only reads the page; CHECK
// completes asynchronously, even if Chrome closes the original popup.
globalThis.SheinSortSession=(()=>{
  const mode='native-sort-v3',capability='controls-v1';
  const open=new Set(['arming','native_active','verifying','verified']);
  const failures=new Set(['visual_uncalibrated','visual_ambiguous','visual_menu_unopened',
    'control_unavailable','menu_unopened','menu_lost']);
  const actions=['status','startNative','beginVerified','cancelNative','verifyOnly','reportNativeBlocked'];
  const keyOf=b=>'sort:'+b.id+':'+b.offset+':'+b.sort;
  function visualCapabilities(cap){
    const visual_capability='visual-native-v1';
    return {mode,page_mode:cap?.mode===mode?mode:null,visual_capability,
      page_visual_capability:cap?.sort_capability===capability&&
        cap.visual_capability===visual_capability?visual_capability:null};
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
    async function stop(key,s,reason,state='unknown'){
      transition(s,state);s.reason=reason;s.elapsed_ms=Date.now()-s.since;
      await persist(key,s);
      if(!s.begin_count){
        void api.tabs.sendMessage(s.tab,{type:'SHEIN_SORT_CANCEL',mode,attempt:s.attempt,
          document_id:s.document_id,id:s.term_id,code:s.target,offset:s.offset}).catch(()=>{});
      }
    }
    async function inspect(tab,b){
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
        if(r.state==='pending')return;
        if(r.reason==='sort_unconfirmed')reason=r.reason;
        if(cap.selected!==b.sort)throw Error();
        if(r.reason==='sort_refresh_unconfirmed')reason=r.reason;
        s.refresh=proofOf(r,s,b).refresh;
        transition(s,'verified');
        await persist(key,s);
      }catch{await stop(key,s,reason);}
    }
    const checks=new Set();
    function check(key,s,b){
      if(checks.has(s.attempt))return;
      checks.add(s.attempt);
      void bounded(api.tabs.sendMessage(s.tab,request(s,b,'SHEIN_SORT_CHECK')))
        .catch(()=>null).then(r=>lock(()=>settle(key,b,s.attempt,r)))
        .catch(()=>{}).finally(()=>checks.delete(s.attempt));
    }
    async function verify(key,s,b,initial=false,selectedAt){
      if(!initial&&(!Number.isSafeInteger(selectedAt)||selectedAt<s.since))throw Error('sort_action_unconfirmed');
      s.initial=initial;
      s.selection_state=initial?'initial':'observed';
      transition(s,'verifying');
      await persist(key,s);
      check(key,s,b);
    }
    async function capture(key,s,b){
      try{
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
      }catch{await stop(key,s,'sort_action_unconfirmed');}
    }
    async function observed(m,sender){
      const tab=sender.tab,b=SheinTerm.binding(tab?.url);
      if(m.mode!==mode||sender.frameId!==0||!b?.fullPage||b.id!==m.id||b.offset!==m.offset||
         b.sort!==m.code||b.query!==m.query||new URL(sender.url).origin!=='https://us.shein.com')return false;
      const key=keyOf(b),s=await load(key);
      if(s?.state!=='native_active'||s.attempt!==m.attempt||s.document_id!==m.document_id)return false;
      const cap=await inspect(tab,b);
      if(cap.sort_attempt!==s.attempt||!await matches(s,tab,cap))return false;
      diagnostics(s,cap);
      await verify(key,s,b,false,cap.selected_at??null);
      return true;
    }
    async function start(tab,b,cap,key,since){
      const keys=local.getKeys?await local.getKeys():Object.keys(await local.get(null));
      if(keys.some(k=>k.startsWith('sort:'+b.id+':')))throw Error('sort_binding_conflict');
      const all=await session.get(null);
      if(Object.entries(all).some(([k,v])=>k.startsWith('sort:')&&k!==key&&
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
    async function action(m,tab,b,resume=false){
      const since=Date.now();
      if(!actions.includes(m.action)||m.mode!==mode)throw Error('sort_extension_upgrade_required');
      const cap=await inspect(tab,b),key=keyOf(b);
      if(m.action!=='status'&&(m.document_id!==cap.document_id||m.offset!==b.offset||
         m.target!==b.sort||m.window!==tab.windowId||m.query!==b.query))throw Error('sort_binding_conflict');
      let s=await load(key),grant=false;
      if(resume==='same'&&(!s||s.state==='collecting')){
        if(cap.selected!==b.sort)s={state:'unknown',reason:'sort_action_unconfirmed'};
        else s=null;
      }
      if(s&&(!await matches(s,tab,cap))){
        s={state:'unknown',reason:'sort_action_unconfirmed'};
      }else if(s&&['arming','starting'].includes(s.state)){
        await stop(key,s,'sort_action_unconfirmed');
      }else if(s&&open.has(s.state)){
        diagnostics(s,cap);
        if(cap.sort_attempt!==s.attempt)await stop(key,s,'sort_action_unconfirmed');
      }
      if(m.action==='startNative'&&!s){
        s=await start(tab,b,cap,key,since);
        grant=s.state==='native_active';
      }else if(['cancelNative','beginVerified'].includes(m.action)){
        if(!s?.attempt||s.attempt!==m.attempt)throw Error('sort_action_unconfirmed');
        if(m.action==='cancelNative'&&open.has(s.state)&&!s.begin_count)
          await stop(key,s,'sort_cancelled','blocked');
        if(m.action==='beginVerified'&&s.state==='verified')await capture(key,s,b);
      }else if(m.action==='status'&&s?.state==='verifying'){
        check(key,s,b);
      }else if(m.action==='verifyOnly'||m.action==='reportNativeBlocked'){
        if(s?.state!=='native_active'||s.attempt!==m.attempt)throw Error('sort_action_unconfirmed');
        if(m.action==='verifyOnly'){
          if(cap.selected!==b.sort||cap.native_pending!==false)throw Error('sort_action_unconfirmed');
          await verify(key,s,b,false,cap.selected_at??null);
        }else{
          diagnostics(s,cap);
          if(m.native_result?.endsWith('menu_unopened')&&s.menu_seen)throw Error('sort_action_unconfirmed');
          if(!failures.has(m.native_result)||cap.native_pending!==true||cap.selected!==s.selected)
            throw Error('sort_action_unconfirmed');
          s.native_result=m.native_result;
          await stop(key,s,m.native_result.endsWith('menu_unopened')?
            'sort_native_menu_unopened':'sort_native_unavailable','blocked');
        }
      }
      const {marker,session:ignored,...safe}=s||{state:'ready',document_id:cap.document_id};
      return {sort_capability:capability,...visualCapabilities(cap),grant,
        sort_state:{...safe,term_id:b.id,offset:b.offset,target:b.sort,selected:cap.selected,
          elapsed_ms:s?.elapsed_ms??(s?.since?Math.max(0,Date.now()-s.since):0)}};
    }
    // A toolbar popup keeps its parent window. Switching windows revokes
    // outstanding grants even when the original window later regains focus.
    function invalidateWhere(invalid){
      void lock(async()=>{
        for(const [key,s] of Object.entries(await session.get(null))){
          if(!key.startsWith('sort:')||s.mode!==mode||!open.has(s.state)||!invalid(s))continue;
          if((await load(key))?.attempt===s.attempt)await stop(key,s,'window_unavailable');
        }
      }).catch(()=>{});
    }
    api.windows?.onFocusChanged?.addListener(id=>invalidateWhere(s=>s.window!==id));
    api.tabs.onActivated?.addListener(({windowId,tabId})=>
      invalidateWhere(s=>s.window===windowId&&s.tab!==tabId));
    api.tabs.onRemoved?.addListener(id=>invalidateWhere(s=>s.tab===id));
    return {action,observed};
  }
  return {create,visualCapabilities,mode,actions};
})();
