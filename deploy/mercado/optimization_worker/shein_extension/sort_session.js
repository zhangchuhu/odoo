'use strict';
// All writes run under shein-term-action. ARM only reads the page; CHECK
// completes asynchronously, even if Chrome closes the original popup.
globalThis.SheinSortSession=(()=>{
  const mode='native-sort-v5',capability='controls-v1';
  const waiting=new Set(['bound_wait','waiting_focus']);
  const open=new Set([...waiting,'arming','starting','native_active','verifying','verified']);
  const actions=['status','attach'];
  async function ensureFocused(api,tab){
    const focused=await api.windows.getLastFocused();
    if(!focused.focused||focused.id!==tab.windowId||focused.type!=='normal')
      throw Error('window_unavailable');
  }
  async function context(api,phase,tab,b,doc){
    const result=await bounded(api.runtime.sendNativeMessage('local.odoo.collector_binding',{
      operation:'shein_sort_context',phase:phase==='confirm'?'attach':phase,tab_id:tab.id,window_id:tab.windowId,
      query:b.query,document_id:doc,term_id:b.id,offset:b.offset,sort_code:b.sort
    }));
    if(!result?.ok||result.protocol!==mode||
       result.next!==({attach:'armed',confirm:'status',before_begin:'begin',resume:'resume'})[phase])
      throw Error('sort_binding_conflict');
  }
  const keyOf=b=>'sort:v5:'+b.id+':'+b.offset+':'+b.sort;
  function visualCapabilities(cap){
    const visual_capability='visual-native-v1';
    return {mode,page_mode:cap?.mode===mode?mode:null,visual_capability,
      page_visual_capability:cap?.sort_capability===capability&&
        cap.visual_capability===visual_capability?visual_capability:null};
  }
  async function uniqueTab(api,tab,b){
    const matches=(await api.tabs.query({url:'https://us.shein.com/*'}))
      .filter(t=>SheinTerm.homeQuery(t.url)===SheinTerm.normalize(b.query));
    if(matches.length!==1||matches[0].id!==tab.id||matches[0].windowId!==tab.windowId||
       !matches[0].active||matches[0].url!==tab.url)throw Error('sort_binding_conflict');
  }
  // A toolbar popup may own focus. Identify the original tab in its own window.
  async function inspectTarget(api,tab,b,documentId){
    const win=await api.windows.get(tab.windowId);
    const tabs=await api.tabs.query({active:true,windowId:tab.windowId});
    const now=tabs[0];
    if(win.id!==tab.windowId||win.type!=='normal'||win.incognito||tabs.length!==1||
       !tab.active||!now?.active||now.id!==tab.id||now.windowId!==tab.windowId||
       now.url!==tab.url||SheinTerm.homeQuery(now.url)!==SheinTerm.normalize(b.query))
      throw Error('sort_target_changed');
    let cap;
    try{
      cap=await bounded(api.tabs.sendMessage(tab.id,{type:'SHEIN_SORT_CAPABILITIES'}));
    }catch(error){
      // Only initial discovery can diagnose an orphaned content script.
      // Never suggest a reload after a document has participated in binding.
      if(error?.message!=='Could not establish connection. Receiving end does not exist.')
        throw Error('message_unavailable');
      if(documentId||b.id)throw Error('sort_target_changed');
      if(now.status!=='complete'||now.pendingUrl)throw Error('message_unavailable');
      await uniqueTab(api,tab,b);
      throw Error('sort_receiver_missing');
    }
    if(!cap)throw Error('message_unavailable');
    if(cap.mode!==mode||cap.sort_capability!==capability||cap.visual_capability!=='visual-native-v1'||!cap.document_id)
      throw Error('sort_extension_upgrade_required');
    if(documentId&&cap.document_id!==documentId)throw Error('document_changed');
    if(cap.blocked)throw Error('verification_required');
    if(b.id){
      const r=await bounded(api.tabs.sendMessage(tab.id,{type:'SHEIN_SORT_VALIDATE',mode,
        id:b.id,query:b.query,code:b.sort,offset:b.offset,document_id:cap.document_id,attempt:'validate'}));
      if(r?.state!=='valid'||r.document_id!==cap.document_id)throw Error(r?.reason||'sort_wrong_page');
    }
    return cap;
  }
  async function discover(api,tab){
    const query=SheinTerm.homeQuery(tab.url);
    if(!query||!tab.active)throw Error('sort_wrong_page');
    const cap=await inspectTarget(api,tab,{query});
    const documentId=cap.document_id;
    const result=await bounded(api.runtime.sendNativeMessage('local.odoo.collector_binding',{
      operation:'shein_sort_context',phase:'discover',tab_id:tab.id,window_id:tab.windowId,
      document_id:documentId,query
    }));
    if(!result?.ok)throw Error(result?.reason||'sort_context_unavailable');
    const b=result.binding;
    if(result.protocol!==mode||b?.fullPage!==true||typeof b.id!=='string'||typeof b.query!=='string'||SheinTerm.normalize(b.query)!==query||
       !/^[a-f0-9]{64}$/.test(b.id)||!['popular','rated'].includes(b.sort)||
       !Number.isSafeInteger(b.offset)||b.offset<0||!Array.isArray(b.anchor)||
       (b.offset===0 ? b.viewport!==null||b.anchor.length||b.anchorY!==null :
         !Number.isSafeInteger(b.viewport)||b.viewport<=0||!b.anchor.length||b.anchor.length>8||
         b.anchor.some(id=>typeof id!=='string'||!/^\d{1,24}$/.test(id))||
         (b.anchorY!==null&&(!Number.isSafeInteger(b.anchorY)||b.anchorY<0||b.anchorY>=b.viewport))))
      throw Error('sort_binding_conflict');
    await uniqueTab(api,tab,b);
    await inspectTarget(api,tab,b,documentId);
    return {binding:{...b,seen:[],remaining:SheinTerm.limits.target},document_id:documentId};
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
  function create(api,sessionId,lock,begin,clock={now:()=>performance.now(),schedule:(fn,ms)=>setTimeout(fn,ms)}){
    // Events may arrive while the action lock is held across Chrome calls.
    const live=new Map();
    function assertCurrent(s){
      const token=live.get(s.attempt);
      if(!token||token.lost)throw Error('sort_target_changed');
    }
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
          query:s.binding.query,term_id:s.term_id,sort_code:s.target,offset:s.offset
        });
      }catch{} // Events have no authority and are never retried.
    }
    async function handoff(s,state,reason){
      const reply=await bounded(api.runtime.sendNativeMessage('local.odoo.collector_binding',{
        operation:'shein_sort_context',phase:'handoff',tab_id:s.tab,window_id:s.window,
        term_id:s.term_id,query:s.binding.query,offset:s.offset,document_id:s.document_id,
        sort_code:s.target,attempt:s.attempt,state,...(reason?{reason}:{})
      }));
      if(!reply?.ok||reply.protocol!==mode||reply.next!==state)throw Error('sort_binding_conflict');
    }
    async function stop(key,s,reason,state='unknown'){
      const token=live.get(s.attempt);
      live.delete(s.attempt);
      if(token?.focus)await trace(s,['focus',token.focus,token.match,token.kind].join('_'));
      transition(s,state);s.reason=reason;s.elapsed_ms=Date.now()-s.since;
      await persist(key,s);
      await handoff(s,'blocked',reason).catch(()=>{});
      await trace(s,reason);
      if(!s.begin_count){
        void api.tabs.sendMessage(s.tab,{type:'SHEIN_SORT_CANCEL',mode,attempt:s.attempt,
          document_id:s.document_id,id:s.term_id,code:s.target,offset:s.offset}).catch(()=>{});
      }
    }
    async function inspect(tab,b){
      await ensureFocused(api,tab);
      const [now]=await api.tabs.query({active:true,lastFocusedWindow:true});
      if(!tab.active||now?.id!==tab.id||now.windowId!==tab.windowId||now.url!==tab.url||
        !b.fullPage||SheinTerm.homeQuery(tab.url)!==SheinTerm.normalize(b.query))throw Error('window_unavailable');
      const cap=await bounded(api.tabs.sendMessage(tab.id,{type:'SHEIN_SORT_CAPABILITIES'})).catch(()=>null);
      if(cap?.mode!==mode||cap.sort_capability!==capability||cap.visual_capability!=='visual-native-v1'||!cap.document_id)throw Error('sort_extension_upgrade_required');
      if(cap.blocked)throw Error('verification_required');
      return cap;
    }
    async function matches(s,tab,cap){
      return s.mode===mode&&s.owner==='native'&&s.tab===tab.id&&s.window===tab.windowId&&
        s.binding&&SheinTerm.homeQuery(tab.url)===SheinTerm.normalize(s.binding.query)&&s.document_id===cap.document_id&&s.session===await sessionId();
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
      try{
        await handoff(s,'verifying');
      }catch{return stop(key,s,'sort_action_unconfirmed');}
      await trace(s,s.selection_state);
      check(key,s,b);
    }
    async function capture(key,s,b){
      try{
        const source=await api.tabs.get(s.tab);
        await uniqueTab(api,source,b);
        const prior=await inspect(source,b);
        if(!await matches(s,source,prior)||prior.sort_attempt!==s.attempt||prior.selected!==b.sort)throw Error();
        assertCurrent(s);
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
        assertCurrent(s);
        await begin(tab,b,s.document_id);
        live.delete(s.attempt);
        transition(s,'collecting');
        await session.set({[key]:s});
        await local.remove(key);
        // Start is already committed. A lost notification cannot undo it.
        await handoff(s,'collecting').catch(()=>{});
        await trace(s,'collecting');
      }catch{await stop(key,s,'sort_action_unconfirmed');}
    }
    async function observed(m,sender,stable=false){
      const tab=sender.tab;
      if(m.mode!==mode||sender.frameId!==0||!tab||typeof m.query!=='string'||
         SheinTerm.homeQuery(tab.url)!==SheinTerm.normalize(m.query)||
         SheinTerm.homeQuery(sender.url)!==SheinTerm.normalize(m.query))return false;
      const key=keyOf({id:m.id,offset:m.offset,sort:m.code}),s=await load(key),b=s?.binding;
      if(!b||b.query!==m.query||b.id!==m.id||b.sort!==m.code||b.offset!==m.offset||
         s.attempt!==m.attempt||s.document_id!==m.document_id||s.tab!==tab.id||s.window!==tab.windowId)return false;
      // A restarted MV3 worker may only continue the recorded attempt. Restore
      // synchronous event tracking before any asynchronous proof or receipt work.
      if(!live.has(s.attempt)&&['native_active','verifying'].includes(s.state))
        live.set(s.attempt,{tab:s.tab,window:s.window,stage:s.state,epoch:0,query:b.query});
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
      if(keys.some(k=>k.startsWith('sort:v5:'+b.id+':')))throw Error('sort_binding_conflict');
      const all=await session.get(null);
      if(Object.entries(all).some(([k,v])=>k.startsWith('sort:v5:')&&k!==key&&
        ((v.term_id===b.id&&(v.target!==b.sort||v.state!=='collecting'))||
         (v.tab===tab.id&&open.has(v.state)&&v.document_id===cap.document_id))))throw Error('sort_binding_conflict');
      const s={mode,term_id:b.id,offset:b.offset,target:b.sort,binding:b,
        tab:tab.id,window:tab.windowId,session:await sessionId(),document_id:cap.document_id,
        since,selected:cap.selected,attempt:crypto.randomUUID(),owner:'native',selection_state:'none',
        state:'bound_wait',phase:'bound_wait',begin_count:0};
      live.set(s.attempt,{tab:s.tab,window:s.window,url:tab.url,query:b.query,stage:'bound_wait',epoch:0});
      await persist(key,s);
      try{await handoff(s,'bound_wait');}
      catch{await stop(key,s,'sort_binding_conflict','blocked');}
      return s;
    }
    async function popupClosed(first,shown){
      if(!first)return;
      const key=keyOf({id:first.term_id,offset:first.offset,sort:first.target});
      const s=await load(key);
      if(s?.state!=='bound_wait'||s.attempt!==first.attempt||s.revision!==first.revision)return;
      const token=live.get(s.attempt);
      if(!shown||!token||token.lost)return stop(key,s,'sort_target_changed','blocked');
      token.stage='waiting_focus';
      transition(s,'waiting_focus');
      await persist(key,s);
      try{await handoff(s,'waiting_focus');}
      catch{return stop(key,s,'sort_binding_conflict','blocked');}
      const start=clock.now(),deadline=start+3000,revision=s.revision;
      let stable=null;
      // Sleep outside the action lock. Each sample re-enters with the original revision.
      const sample=()=>lock(async()=>{
        const current=await load(key);
        if(current?.state!=='waiting_focus'||current.attempt!==s.attempt||current.revision!==revision)return;
        try{
          assertCurrent(current);
          const win=await api.windows.getLastFocused();
          token.focus=win.focused?'focused':'unfocused';
          token.match=win.id===s.window?'same':'other';
          token.kind=win.type==='normal'?'normal':'other';
          if(win.focused&&(win.id!==s.window||win.type!=='normal'))throw Error('sort_target_changed');
          if(win.focused){
            const tab=await api.tabs.get(s.tab);
            if(tab.url!==token.url||tab.windowId!==s.window)throw Error('sort_target_changed');
            const epoch=token.epoch;
            await inspectTarget(api,tab,s.binding,s.document_id);
            assertCurrent(current);
            const at=clock.now();
            if(epoch===token.epoch&&stable?.epoch===epoch&&at-stable.at>=150&&at<=deadline){
              const elapsed=at-start;
              const b=current.binding;
              await uniqueTab(api,tab,b);
              await context(api,'confirm',tab,b,current.document_id);
              const cap=await inspectTarget(api,tab,b,current.document_id);
              if(!await matches(current,tab,cap)||current.selected!==cap.selected)throw Error('sort_target_changed');
              assertCurrent(current);
              // Focus can bounce during the native round trip. Discard both samples.
              if(epoch===token.epoch)return await armAfterFocus(key,current,tab,token,elapsed);
            }
            stable=epoch===token.epoch?{epoch,at}:null;
          }else stable=null;
          const left=deadline-clock.now();
          if(left<=0)return await stop(key,current,'sort_focus_timeout','blocked');
          clock.schedule(sample,Math.min(150,left));
        }catch(e){
          const reason=['verification_required','sort_binding_conflict','sort_wrong_page'].includes(e.message)?
            e.message:'sort_target_changed';
          await stop(key,current,reason,'blocked');
        }
      }).catch(()=>{});
      clock.schedule(sample,0);
    }
    async function armAfterFocus(key,s,tab,token,elapsed){
      const b=s.binding;
      token.stage='arming';
      transition(s,'arming');
      await persist(key,s);
      await trace(s,elapsed<500?'focus_fast':elapsed<1500?'focus_recovered':'focus_slow');
      await uniqueTab(api,tab,b);
      await ensureFocused(api,tab);
      assertCurrent(s);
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
        assertCurrent(s);
        diagnostics(s,current);
        if(r.state==='already_selected'&&s.selected===b.sort)await verify(key,s,b,true);
        else if(r.state==='armed'&&s.selected!==b.sort&&current.native_pending===true){
          transition(s,'native_active');s.selection_state='reserved';
          await persist(key,s);
          await uniqueTab(api,tab,b);
          await ensureFocused(api,tab);
          assertCurrent(s);
          token.switchSent=true;
          await handoff(s,'switch');
          assertCurrent(s);
          await trace(s,'switch');
        }else throw Error();
      }catch(e){
        await stop(key,s,e.message==='sort_binding_conflict'&&s.state==='native_active'&&!token.switchSent?
          'sort_binding_conflict':'sort_action_unconfirmed');
      }
      return s;
    }
    async function action(m,tab,b,resume=false,continueSaved){
      const since=Date.now();
      if(!actions.includes(m.action)||m.mode!==mode)throw Error('sort_extension_upgrade_required');
      const cap=await inspectTarget(api,tab,b,m.document_id),key=keyOf(b);
      if(m.action!=='status'&&(m.document_id!==cap.document_id||m.offset!==b.offset||
         m.target!==b.sort||m.window!==tab.windowId||m.query!==b.query))throw Error('sort_binding_conflict');
      let s=await load(key),next='waiting';
      if(resume==='same'){
        if(s?.state!=='collecting'||s.begin_count!==1||cap.selected!==b.sort||
           !await matches(s,tab,cap)||s.attempt!==cap.sort_attempt)
          s={state:'unknown',reason:'sort_action_unconfirmed'};
        else if(m.action==='attach'){
          await uniqueTab(api,tab,b);
          await ensureFocused(api,tab);
          await context(api,'resume',tab,b,cap.document_id);
          await continueSaved?.(s);
        }
      }
      if(s&&(!await matches(s,tab,cap))){
        s={state:'unknown',reason:'sort_action_unconfirmed'};
      }else if(s&&['arming','starting'].includes(s.state)){
        await stop(key,s,'sort_action_unconfirmed');
      }else if(s&&waiting.has(s.state)){
        if(!live.has(s.attempt))await stop(key,s,'sort_target_changed','blocked');
      }else if(s&&open.has(s.state)){
        diagnostics(s,cap);
        if(cap.sort_attempt!==s.attempt)await stop(key,s,'sort_action_unconfirmed');
      }
      if(m.action==='attach'&&!s){
        await uniqueTab(api,tab,b);
        await context(api,'attach',tab,b,cap.document_id);
        s=await start(tab,b,cap,key,since);
        if(s.state==='bound_wait')next='close_popup';
      }
      if(s?.state==='collecting')next='collecting';
      if(['unknown','blocked'].includes(s?.state))next='blocked';
      const {binding,session:ignored,...safe}=s||{state:'ready',document_id:cap.document_id};
      return {sort_capability:capability,...visualCapabilities(cap),next,
        sort_state:{...safe,term_id:b.id,offset:b.offset,target:b.sort,selected:cap.selected,
          elapsed_ms:s?.elapsed_ms??(s?.since?Math.max(0,Date.now()-s.since):0)}};
    }
    function invalidateWhere(invalid){
      const unaffected=new Set();
      for(const [attempt,token] of live){
        if(invalid(token,token.stage))token.lost=true;
        else unaffected.add(attempt);
      }
      void lock(async()=>{
        for(const [key,s] of Object.entries(await session.get(null))){
          if(!key.startsWith('sort:v5:')||s.mode!==mode||!open.has(s.state)||unaffected.has(s.attempt)||!invalid(s,s.state))continue;
          if((await load(key))?.attempt===s.attempt)await stop(key,s,waiting.has(s.state)?'sort_target_changed':'window_unavailable');
        }
      }).catch(()=>{});
    }
    api.windows?.onFocusChanged?.addListener(id=>{
      for(const token of live.values())token.epoch++;
      invalidateWhere((s,stage)=>s.window!==id&&!(waiting.has(stage)&&id===-1));
    });
    function tabChanged(id,url){
      const query=url&&SheinTerm.homeQuery(url);
      invalidateWhere(s=>s.tab===id||(query&&query===SheinTerm.normalize(s.query||s.binding?.query||'')));
    }
    api.tabs.onCreated?.addListener(tab=>{
      if(tab.url||tab.pendingUrl)tabChanged(tab.id,tab.pendingUrl||tab.url);
    });
    api.tabs.onUpdated?.addListener((id,change)=>{
      if(change.status==='loading'||change.url)tabChanged(id,change.url);
    });
    api.tabs.onDetached?.addListener(id=>invalidateWhere(s=>s.tab===id));
    api.tabs.onActivated?.addListener(({windowId,tabId})=>
      invalidateWhere(s=>s.window===windowId&&s.tab!==tabId));
    api.tabs.onRemoved?.addListener(id=>invalidateWhere(s=>s.tab===id));
    return {action,popupClosed,observed,stable:(m,sender)=>observed(m,sender,true)};
  }
  return {create,discover,context,ensureFocused,uniqueTab,keyOf,visualCapabilities,mode,actions};
})();
