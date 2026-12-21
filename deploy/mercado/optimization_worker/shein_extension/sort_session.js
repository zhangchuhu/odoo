'use strict';
// All writes run under shein-term-action. ARM only reads the page; CHECK
// completes asynchronously, even if Chrome closes the original popup.
globalThis.SheinSortSession=(()=>{
  const mode='native-sort-v2',capability='controls-v1';
  const limits={arming:5000,native_active:90000,verifying:20000};
  const failures=new Set(['visual_uncalibrated','visual_ambiguous','visual_menu_unopened',
    'control_unavailable','menu_unopened','menu_lost']);
  const actions=['status','startNative','verifyOnly','reportNativeBlocked'];
  const keyOf=b=>'sort:'+b.id+':'+b.offset+':'+b.sort;
  function visualCapabilities(cap){
    const visual_capability='visual-native-v1';
    return {mode,page_mode:cap?.mode===mode?mode:null,visual_capability,
      page_visual_capability:cap?.sort_capability===capability&&
        cap.visual_capability===visual_capability?visual_capability:null};
  }
  function remaining(s){
    const left=s.deadline-Date.now();
    return left>0&&left<=limits[s.state]?left:0;
  }
  function transition(s,state){
    s.phase=s.state=state;
    s.deadline=Date.now()+limits[state];
  }
  async function bounded(promise,ms){
    let timer;
    try{
      return await Promise.race([promise,new Promise((_,reject)=>{
        timer=setTimeout(()=>reject(Error('sort_timeout')),ms);
      })]);
    }finally{clearTimeout(timer);}
  }
  function create(api,sessionId,lock,begin){
    const {session,local}=api.storage;
    const get=async(store,key)=>(await store.get(key))[key];
    async function persist(key,s){
      // Leave a tombstone across extension reload. No URL or page data on disk.
      const fields=['mode','attempt','owner','term_id','offset','target','state','phase','since','deadline',
        'selection_state','reason','elapsed_ms','begin_count','expand_input','menu_seen','refresh','native_result'];
      await local.set({[key]:Object.fromEntries(fields.filter(k=>k in s).map(k=>[k,s[k]]))});
      await session.set({[key]:s});
    }
    function diagnostics(s,cap){
      s.expand_input=cap.expand_input==='observed'?'observed':s.expand_input||'unknown';
      s.menu_seen=s.menu_seen===true||cap.menu_seen===true;
    }
    async function stop(key,s,reason,state='unknown'){
      s.state=state;s.reason=reason;s.elapsed_ms=Date.now()-s.since;
      await persist(key,s);
    }
    async function inspect(tab,b){
      const [now]=await api.tabs.query({active:true,lastFocusedWindow:true});
      const binding=SheinTerm.binding(tab.url);
      if(!tab.active||now?.id!==tab.id||now.windowId!==tab.windowId||now.url!==tab.url||
        !binding?.fullPage||binding.query!==b.query||keyOf(binding)!==keyOf(b))throw Error('window_unavailable');
      const cap=await bounded(api.tabs.sendMessage(tab.id,{type:'SHEIN_SORT_CAPABILITIES'}),5000).catch(()=>null);
      if(cap?.mode!==mode||cap.sort_capability!==capability||!cap.document_id)throw Error('sort_extension_upgrade_required');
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
      if(s?.mode===mode&&((!disk&&s.state==='collecting')||
        (disk?.attempt===s.attempt&&disk.state===s.state&&disk.deadline===s.deadline)))return s;
      return {state:'unknown',reason:'sort_action_unconfirmed'};
    }
    function request(s,b,type){
      return {type,mode,id:b.id,code:b.sort,query:b.query,offset:b.offset,attempt:s.attempt,document_id:s.document_id};
    }
    async function settle(key,b,attempt,r){
      const s=await load(key);
      if(s?.state!=='verifying'||s.attempt!==attempt)return;
      let refreshMissing=false;
      try{
        const tab=await api.tabs.get(s.tab),cap=await inspect(tab,b);
        diagnostics(s,cap);
        refreshMissing=cap.selected===b.sort&&r?.reason==='sort_timeout';
        if(!await matches(s,tab,cap)||!remaining(s)||r?.attempt!==s.attempt||
          r.document_id!==s.document_id||cap.selected!==b.sort)throw Error();
        const p=r.proof;
        if(r.state!=='verified'||p?.sort_code!==b.sort||p.round_id!==b.id||p.query!==b.query||
          p.page!==1||!['initial','replaced','changed','loaded'].includes(p.refresh)||
          (!s.initial&&p.refresh==='initial'))throw Error();
        s.phase='capture';s.refresh=p.refresh;s.elapsed_ms=Date.now()-s.since;
        s.begin_count=1;
        await persist(key,s);
        if(!remaining(s))throw Error();
        await begin(tab,b,s.document_id,s.deadline);
        s.state='collecting';
        await session.set({[key]:s});
        await local.remove(key);
      }catch{
        await stop(key,s,refreshMissing?'sort_refresh_unconfirmed':'sort_action_unconfirmed');
      }
    }
    async function verify(key,s,b,initial=false,selectedAt=Date.now()){
      if(!remaining(s))throw Error('sort_action_unconfirmed');
      if(!Number.isSafeInteger(selectedAt)||selectedAt>Date.now()||selectedAt<s.deadline-limits[s.state]||
        Date.now()-selectedAt>=limits.verifying)throw Error('sort_action_unconfirmed');
      s.initial=initial;
      s.selection_state=initial?'initial':'observed';
      transition(s,'verifying');
      s.deadline=selectedAt+limits.verifying;
      await persist(key,s);
      if(!remaining(s))return stop(key,s,'sort_action_unconfirmed');
      void bounded(api.tabs.sendMessage(s.tab,request(s,b,'SHEIN_SORT_CHECK')),remaining(s))
        .catch(e=>({reason:e.message})).then(r=>lock(()=>settle(key,b,s.attempt,r)))
        .catch(()=>{}); // reservation survives a lost response
    }
    async function observed(m,sender){
      const tab=sender.tab,b=SheinTerm.binding(tab?.url);
      if(m.mode!==mode||sender.frameId!==0||!b?.fullPage||b.id!==m.id||b.offset!==m.offset||
         b.sort!==m.code||b.query!==m.query||new URL(sender.url).origin!=='https://us.shein.com')return false;
      const key=keyOf(b),s=await load(key);
      if(s?.state!=='native_active'||s.attempt!==m.attempt||s.document_id!==m.document_id||!remaining(s))return false;
      const cap=await inspect(tab,b);
      if(!await matches(s,tab,cap)||!remaining(s))return false;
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
         (v.tab===tab.id&&remaining(v)))))throw Error('sort_binding_conflict');
      const s={mode,term_id:b.id,offset:b.offset,target:b.sort,marker:new URL(tab.url).hash,
        tab:tab.id,window:tab.windowId,session:await sessionId(),document_id:cap.document_id,
        since,selected:cap.selected,attempt:crypto.randomUUID(),owner:'native',selection_state:'none',
        state:'arming',phase:'arming',deadline:since+limits.arming,begin_count:0};
      await persist(key,s);
      try{
        if(!remaining(s))throw Error();
        const r=await bounded(api.tabs.sendMessage(tab.id,request(s,b,'SHEIN_SORT_ARM')),remaining(s));
        if(!remaining(s)||r?.attempt!==s.attempt||r.document_id!==s.document_id)throw Error();
        if(r.state==='blocked'){
          const safe=['verification_required','sort_wrong_page','sort_changed','sort_ambiguous'];
          await stop(key,s,safe.includes(r.reason)?r.reason:'sort_action_unconfirmed','blocked');
          return s;
        }
        const current=await bounded(inspect(tab,b),remaining(s));
        if(!await matches(s,tab,current)||!remaining(s)||!s.selected||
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
      }else if(s&&limits[s.state]&&!remaining(s)){
        diagnostics(s,cap);
        await stop(key,s,s.state==='verifying'&&cap.selected===b.sort?
          'sort_refresh_unconfirmed':'sort_action_unconfirmed');
      }
      if(s?.state==='native_active'&&cap.selected_at&&Date.now()-cap.selected_at>=limits.verifying){
        diagnostics(s,cap);
        s.selection_state='observed';
        await stop(key,s,cap.selected===b.sort?'sort_refresh_unconfirmed':'sort_action_unconfirmed');
      }
      if(m.action==='startNative'&&!s){
        s=await start(tab,b,cap,key,since);
        grant=s.state==='native_active'&&remaining(s)>0;
      }else if(m.action==='verifyOnly'||m.action==='reportNativeBlocked'){
        if(s?.state!=='native_active'||s.attempt!==m.attempt||!remaining(s))throw Error('sort_action_unconfirmed');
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
          remaining_ms:s?remaining(s):null}};
    }
    return {action,observed};
  }
  return {create,visualCapabilities,mode,actions};
})();
