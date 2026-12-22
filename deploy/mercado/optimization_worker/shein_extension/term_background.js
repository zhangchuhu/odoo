'use strict';
(() => {
  const {binding,knownSales,shards,normalize,limits}=SheinTerm;
  const active=new Set();
  const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const errors=new Map();
  const watched=new Map();
  const pauseErrors=new Set(['sort_context_unavailable','window_unavailable','verification_required','capture_permission_required']);
  let dbPromise;
  function database(){
    if(!dbPromise)dbPromise=new Promise((resolve,reject)=>{
      const req=indexedDB.open('shein-search-term-v1',1);
      req.onupgradeneeded=()=>{req.result.createObjectStore('terms');req.result.createObjectStore('batches');};
      req.onsuccess=()=>resolve(req.result);
      req.onerror=()=>reject(req.error);
    }).catch(e=>{dbPromise=null;throw e;});
    return dbPromise;
  }
  async function read(store,key){
    const db=await database();
    return new Promise((resolve,reject)=>{
      const req=db.transaction(store).objectStore(store).get(key);
      req.onsuccess=()=>resolve(req.result);req.onerror=()=>reject(req.error);
    });
  }
  async function save(state,batch,clear=false){
    const db=await database();
    return new Promise((resolve,reject)=>{
      const tx=db.transaction(['terms','batches'],'readwrite');
      tx.oncomplete=resolve;tx.onabort=()=>reject(tx.error);
      tx.objectStore('terms').put(state,state.id);
      const rows=tx.objectStore('batches');
      if(batch)rows.add(batch,[state.id,state.count-1]);
      if(clear)rows.delete(IDBKeyRange.bound([state.id,0],[state.id,Number.MAX_SAFE_INTEGER]));
    });
  }
  async function exportSaved(s, prefix=false){
    for await(const packet of shards(prefix?{...s,reason:"more"}:s,async index=>{
      const row=await read('batches',[s.id,index]);
      if(!row || await digest(row.batch)!==row.digest)throw Error('batch_digest_conflict');
      return row.batch;
    })){
      const blob=new Blob([JSON.stringify(packet)],{type:'application/json'});
      const data=await new Promise((resolve,reject)=>{
        const reader=new FileReader();reader.onload=()=>resolve(reader.result);
        reader.onerror=()=>reject(reader.error);reader.readAsDataURL(blob);
      });
      if(s.sortDocument&&watched.has(s.id))await confirmBatch(s);
      await chrome.downloads.download({url:data,filename:'shein-term-'+s.id+'-'+packet.data.first_batch+'.json',saveAs:false,conflictAction:'overwrite'});
    }
    delete s.last_error;
    errors.delete(s.id);
    if(prefix)s.prefix_exported=s.count;
    else s.exported=true;
    await save(s);
    if(!prefix&&s.sortDocument&&s.reason)void confirmExport(s.id,s.count).catch(()=>{});
  }
  // Only an exact Worker terminal receipt can release a sorted batch cache.
  // A lost reply or an interrupted service worker leaves the export recoverable.
  async function confirmExport(id,count){
    for(const ms of [1500,3000,6000,12000,24000,24000]){
      await delay(ms);
      const reply=await chrome.runtime.sendNativeMessage('local.odoo.collector_binding',{
        operation:'shein_sort_context',phase:'receipt',term_id:id,confirmed:count});
      if(!reply?.ok||reply.protocol!==SheinSortSession.mode)return;
      if(reply.acknowledged!==true)continue;
      await lock(async()=>{
        const saved=await read('terms',id);
        if(saved?.sortDocument&&saved.reason&&saved.exported&&!saved.acknowledged&&
           saved.count===count&&!active.has(id)){
          saved.acknowledged=true;
          await save(saved,null,true);
        }
      });
      return;
    }
  }
  async function digest(batch){
    const raw=new TextEncoder().encode(JSON.stringify(batch));
    return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',raw)),b=>b.toString(16).padStart(2,'0')).join('');
  }
  chrome.tabs.onActivated.addListener(info=>{
    for(const watch of watched.values())if(watch.window===info.windowId)watch.epoch++;
  });
  chrome.windows?.onFocusChanged?.addListener(id=>{
    for(const watch of watched.values())if(watch.window!==id)watch.focusLost=true;
  });
  chrome.tabs.onUpdated.addListener((id,change,tab)=>{
    if(change.status==='loading'||change.url){
      for(const watch of watched.values())if(watch.tab===id)watch.epoch++;
    }
  });
  async function bound(s){
    if(s.sortDocument){
      if(watched.get(s.id)?.focusLost)throw Error('window_unavailable');
      await SheinSortSession.ensureFocused(chrome,{windowId:s.window});
    }
    const [tab]=await chrome.tabs.query({active:true,windowId:s.window});
    if(tab?.id!==s.tab||tab.url!==s.url)throw Error('window_unavailable');
  }
  const diagnosticCodes=new Set(['sort_timeout','sort_wrong_page','sort_changed','sort_extension_upgrade_required',
    'query_mismatch','document_changed','message_unavailable','unreadable','empty_viewport','viewport_changed',
    'capture_failed','document_changed','scroll_failed','scroll_clamped','anchor_mismatch','duplicate_viewport']);
  async function readViewport(s){
    let page;
    try {
      page=await chrome.tabs.sendMessage(s.tab,{type:'SHEIN_TERM_VIEWPORT',query:s.query,
        viewport:s.fullPage || s.viewport!=null,fullPage:s.fullPage});
    }catch{throw Error('message_unavailable');}
    if(page?.blocked)throw Error('verification_required');
    if(!page?.document_id || page.error)throw Error('unreadable');
    if(page.page_url!==s.url)throw Error('document_changed');
    if(normalize(page.search_query||'')!==normalize(s.query))throw Error('query_mismatch');
    if(s.sort){
      if(s.sortDocument && s.sortDocument!==page.document_id)throw Error('document_changed');
      const proof=await chrome.tabs.sendMessage(s.tab,{type:'SHEIN_SORT_CONFIRM',code:s.sort,id:s.id,query:s.query});
      if(proof?.blocked)throw Error('verification_required');
      if(proof?.error && diagnosticCodes.has(proof.error))throw Error(proof.error);
      if(proof?.sort_code!==s.sort||proof.round_id!==s.id)throw Error('sort_extension_upgrade_required');
      page.sortProof=proof;
    }
    if(s.fullPage && !page.checkpoint)throw Error('unreadable');
    if(s.fullPage)s.viewportState={batch_index:s.count,scroll_y:page.checkpoint.scroll_y,
      card_count:page.observations?.length || 0,pagination_visible:page.checkpoint.pagination_visible,
      last_card_visible:page.checkpoint.last_card_visible};
    return page;
  }
  async function move(s,documentId,viewport){
    await bound(s);
    let result;
    try{result=await chrome.tabs.sendMessage(s.tab,{type:'SHEIN_TERM_SCROLL',document_id:documentId,url:s.url,viewport});}
    catch{throw Error('message_unavailable');}
    if(result?.blocked)throw Error('verification_required');
    if(result?.error==='document_changed')throw Error('document_changed');
    if(!result?.ok)throw Error('scroll_failed');
    await delay(limits.delay);
  }
  function lastRow(observations) {
    const lastY=Math.max(...observations.map(card=>card.bbox?.[1] ?? 0));
    return observations.filter(card=>lastY-(card.bbox?.[1] ?? 0)<=8).slice(-8).map(card=>card.product_id);
  }
  async function restore(s) {
    await bound(s);
    let page=await readViewport(s);
    const y=s.nextY ?? s.viewport;
    if(y==null){
      await move(s,page.document_id,0);
      return capture(s);
    }
    const anchor=s.lastAnchor || s.anchor;
    const anchorY=s.lastScroll ?? s.anchorY ?? Math.max(0,y-page.checkpoint.step);
    for(let i=0;i<8 && Math.abs(page.checkpoint.scroll_y-anchorY)>1;i++){
      await move(s,page.document_id,anchorY);
      const next=await readViewport(s);
      if(next.document_id!==page.document_id)throw Error('document_changed');
      if(next.checkpoint.scroll_y===page.checkpoint.scroll_y)throw Error('scroll_clamped');
      page=next;
    }
    if(Math.abs(page.checkpoint.scroll_y-anchorY)>1)throw Error('scroll_clamped');
    const ids=lastRow(page.observations || []);
    if(!anchor?.length || !anchor.every((id,i)=>id===ids[ids.length-anchor.length+i]))throw Error('anchor_mismatch');
    if(page.at_end){
      await delay(limits.delay);
      const terminal=await capture(s,page);
      terminal.batch.observation.observations=[];
      return terminal;
    }
    await move(s,page.document_id,y);
    const continued=await capture(s);
    if(continued.document_id!==page.document_id)throw Error('document_changed');
    if(continued.batch.observation.checkpoint.scroll_y<y-1)throw Error('scroll_clamped');
    return continued;
  }
  async function capture(s, expected){
    const watch=watched.get(s.id),epoch=watch.epoch;
    await bound(s);
    const page=await readViewport(s);
    if(expected && JSON.stringify(page)!==JSON.stringify(expected))throw Error('viewport_changed');
    if(!(page.observations?.length||page.no_results||(!s.fullPage && s.viewport!=null && s.offset>0 && page.at_end)) ||
       (page.no_results && s.count))throw Error('empty_viewport');
    let image;
    try{image=await chrome.tabs.captureVisibleTab(s.window,{format:'jpeg',quality:65});}
    catch(e){
      if(/permission|activeTab|<all_urls>|not allowed|access.*denied/i.test(e.message))throw Error('capture_permission_required');
      throw Error('capture_failed');
    }
    await bound(s);
    if(JSON.stringify(await readViewport(s))!==JSON.stringify(page)||epoch!==watch.epoch)throw Error('viewport_changed');
    const {document_id,at_end,sortProof,...observation}=page;
    const screenshot=image.split(',')[1];
    if(!image.startsWith('data:image/jpeg;base64,') || !screenshot || screenshot.length>4*Math.ceil(8*1024*1024/3))throw Error('capture_failed');
    const proof={};
    if(sortProof){
      const bytes=Uint8Array.from(atob(screenshot),c=>c.charCodeAt(0));
      const hash=await crypto.subtle.digest('SHA-256',bytes);
      proof.sort_proof={...sortProof,screenshot_sha:Array.from(new Uint8Array(hash),x=>x.toString(16).padStart(2,'0')).join('')};
    }
    return {batch:{observation:{...observation,operation_id:s.id},screenshot,...proof},at_end,document_id};
  }
  async function retry(fn){
    for(let i=0;;i++)try{return await fn();}catch(e){
      if(i || pauseErrors.has(e.message))throw e;
      await delay(limits.delay);
    }
  }
  async function confirmBatch(s){
    if(!s.sortDocument)return;
    const tab={id:s.tab,windowId:s.window,url:s.url};
    const b=s;
    try{
      await SheinSortSession.uniqueTab(chrome,tab,b);
      await SheinSortSession.context(chrome,'resume',tab,b,s.sortDocument);
    }catch{throw Error('sort_context_unavailable');}
    await bound(s);
  }
  async function collect(s){
    try {
      let needsRestore=true;
      while(!s.reason){
        let view;
        try {
          if(s.fullPage){
            view=await retry(async()=>{
              let result=needsRestore ? await restore(s) : await capture(s);
              if(result.at_end && result.batch.observation.observations.length){
                await delay(limits.delay);
                result=await capture(s);
              }
              const ids=result.batch.observation.observations.map(card=>card.product_id);
              if(ids.length && result.batch.observation.next_y<=(s.nextY ?? s.viewport ?? 0))
                throw Error('duplicate_viewport');
              return result;
            });
            needsRestore=false;
          }else if(s.viewport==null)view=await retry(()=>capture(s));
          else view=await retry(async()=>{
            await bound(s);
            const page=await chrome.tabs.sendMessage(s.tab,{type:'SHEIN_TERM_VIEWPORT',query:s.query});
            if(page?.blocked)throw Error('verification_required');
            if(!page?.document_id)throw Error('unreadable');
            const moved=await chrome.tabs.sendMessage(s.tab,{type:'SHEIN_TERM_SCROLL',document_id:page.document_id,url:s.url,viewport:s.viewport});
            if(moved?.blocked)throw Error('verification_required');
            if(!moved?.ok)throw Error('scroll_failed');
            await delay(limits.delay);
            let result=await capture(s);
            if(result.at_end && !result.batch.observation.no_results){
              await delay(limits.delay);
              result=await capture(s);
            }
            // A reloaded lazy list may clamp scrollTo to a temporary bottom.
            if(!Number.isSafeInteger(result.batch.observation.next_y) || result.batch.observation.next_y<=s.viewport)
              throw Error('scroll_failed');
            return result;
          });
          await confirmBatch(s);
        } catch(e){
          if(pauseErrors.has(e.message)){s.paused=e.message;await save(s);return;}
          if(s.fullPage)s.diagnostic={code:diagnosticCodes.has(e.message)?e.message:'unreadable',...s.viewportState};
          s.reason='read_failure';await save(s);break;
        }
        const {batch,at_end,document_id}=view;
        let added=0;
        for(const card of batch.observation.observations){
          if(!/^\d+$/.test(card.product_id))continue;
          const known=knownSales(card.sales_text)&&card.is_ad===false;
          if(!(card.product_id in s.products)||(!s.products[card.product_id]&&known))added++;
          s.products[card.product_id]=known||!!s.products[card.product_id];
        }
        if(added)s.last_added=Date.now();
        s.stalls=added?0:s.stalls+1;
        s.bottom=at_end&&!added?s.bottom+1:0;
        if(batch.observation.no_results)s.reason='no_results';
        else if(s.fullPage){
          if(at_end){s.reason='end';batch.observation.end=true;}
          else if(Date.now()-s.last_added>=limits.idle){
            s.diagnostic={code:'idle_timeout',...s.viewportState};
            s.reason='timeout';
          }
        }else if(s.viewport!=null){
          s.reason=at_end?'end':'batch_ready';
          if(at_end)batch.observation.end=true;
        }
        else if(Object.keys(s.products).filter(id=>s.products[id] && !s.excluded?.[id]).length>=(s.remaining || limits.target))s.reason='target';
        else if(s.bottom>=limits.stalls){s.reason='end';batch.observation.end=true;}
        else if(!at_end && s.stalls>=limits.stalls)s.reason='no_progress';
        else if(Date.now()-s.last_added>=limits.idle)s.reason='timeout';
        if(s.fullPage && batch.observation.observations.length){
          s.nextY=batch.observation.next_y;
          s.lastScroll=batch.observation.checkpoint.scroll_y;
          s.lastAnchor=lastRow(batch.observation.observations);
        }
        s.count++;
        await save(s,{batch,digest:await digest(batch),added});
        if(!s.reason){
          try{await retry(async()=>{
            if(s.fullPage){await move(s,document_id,s.nextY);return;}
            await bound(s);
            const result=await chrome.tabs.sendMessage(s.tab,{type:'SHEIN_TERM_SCROLL',document_id,url:s.url});
            if(result?.blocked)throw Error('verification_required');
            if(!result||result.error)throw Error('scroll_failed');
          });}catch(e){
            if(pauseErrors.has(e.message)){s.paused=e.message;await save(s);return;}
            if(s.fullPage)s.diagnostic={code:diagnosticCodes.has(e.message)?e.message:'unreadable',...s.viewportState};
            s.reason='read_failure';await save(s);break;
          }
          if(!s.fullPage)await delay(limits.delay);
        }
      }
      await exportSaved(s);
    }catch(e){
      // Read the last committed record because a failed write can leave s.count
      // one ahead of IndexedDB. Keep the writer lock until diagnostics settle.
      const detail=e.name==='QuotaExceededError'?'storage_full':s.reason?'export_failed':'collection_interrupted';
      errors.set(s.id,detail);
      try{const stored=await read('terms',s.id);stored.last_error=detail;await save(stored);}catch{}
    }finally{active.delete(s.id);watched.delete(s.id);}
  }
  const status=s=>({count:s.count,diagnostic:s.diagnostic,error:errors.get(s.id)||s.last_error||null,prefix_exported:s.prefix_exported,reason:s.reason,paused:s.paused,exported:!!s.exported,acknowledged:!!s.acknowledged,running:active.has(s.id)});
  const lock=fn=>navigator.locks.request('shein-term-action',fn);
  const resumable=(s,b)=>s && !s.reason && !s.acknowledged && b.offset===s.count &&
    s.query===b.query && s.sort===b.sort && !active.has(b.id) &&
    (s.offset===b.offset || (s.paused && s.prefix_exported===s.count && s.offset<b.offset));
  const sorting=SheinSortSession.create(chrome,sessionId,lock,async(tab,b,doc)=>{
    const old=await read('terms',b.id);
    if(active.has(b.id)||(old&&!resumable(old,b)))throw Error('term_binding_conflict');
    await begin(tab,b,null,doc);
  });
  // A single port owns the first attach. Disconnect can only request a fresh
  // foreground check, and only after that popup displayed this exact attempt.
  chrome.runtime.onConnect?.addListener(port=>{
    if(port.name!=='shein-sort-popup'||port.sender?.id!==chrome.runtime.id||
       port.sender.url!==chrome.runtime.getURL('popup_entry.html'))return;
    let started=false,closed=false,shown=false,first;
    port.onDisconnect.addListener(()=>{
      closed=true;
      void lock(()=>sorting.popupClosed(first,shown)).catch(()=>{});
    });
    port.onMessage.addListener(m=>{
      if(closed)return;
      if(started){
        if(first&&m?.type==='displayed'&&m.attempt===first.attempt)shown=true;
        return;
      }
      if(m?.type!=='SHEIN_TERM_ACTION'||m.action!=='attach'||!m.document_id)return;
      started=true;
      void lock(async()=>{
        if(closed)return;
        const result=await action(m);
        if(result.next==='close_popup')first=result.sort_state;
        if(!closed)port.postMessage(result);
      }).catch(e=>{if(!closed)port.postMessage({error:e.message});});
    });
  });
  async function action(m){
    const tab=await chrome.tabs.get(m.tab);
    const linkKey='worker-search:'+tab.id;
    if(m.action==='discover'){
      if(m.mode!==SheinSortSession.mode||m.window!==tab.windowId)throw Error('sort_extension_upgrade_required');
      const link=await SheinSortSession.discover(chrome,tab);
      await chrome.storage.session.set({[linkKey]:{...link,window:tab.windowId}});
      return link;
    }
    let b=binding(tab.url);
    // URL terms are only for standalone, unsorted legacy collectors.
    if(b?.sort)throw Error('sort_extension_upgrade_required');
    if(!b&&m.document_id&&SheinTerm.homeQuery(tab.url)){
      const link=(await chrome.storage.session.get(linkKey))[linkKey];
      if(!link||m.mode!==SheinSortSession.mode||link.document_id!==m.document_id||
         link.window!==tab.windowId||m.window!==tab.windowId||m.offset!==link.binding.offset||
         m.target!==link.binding.sort||m.query!==link.binding.query||
         SheinTerm.homeQuery(tab.url)!==normalize(link.binding.query))throw Error('sort_binding_conflict');
      b=link.binding;
    }
    if(!b||!tab.active||b.id!==m.id)throw Error('term_binding_mismatch');
    let s=await read('terms',b.id);
    if(!b.ack && ((b.sort&&!['popular','rated'].includes(b.sort)) || (s&&s.sort!==b.sort)))throw Error('term_binding_conflict');
    const sorted=b.fullPage && b.sort && !b.ack;
    // Keep the old prefix intact until the continuation is verified and begin() commits.
    const resume=sorted&&resumable(s,b)?(s.offset===b.offset?'same':'prefix'):false;
    const saved=s;
    if(resume)s=null;
    if(s && (s.query!==b.query || (!b.ack && s.offset!==b.offset)))throw Error('term_binding_conflict');
    if(sorted && !['export','finishSaved'].includes(m.action)){
      if(!SheinSortSession.actions.includes(m.action)||m.mode!==SheinSortSession.mode)
        throw Error('sort_extension_upgrade_required');
      const result={protocol:'homepage-continuous-v1',...(s?status(s):{state:'ready'})};
      // A committed batch or running collection is only ever inspected.
      const action=s?{...m,action:'status'}:m;
      const continueSaved=async attempt=>{
        if(!saved||saved.sortDocument!==attempt.document_id||saved.tab!==tab.id||saved.window!==tab.windowId||
           saved.url!==tab.url||saved.count!==saved.offset||!resumable(saved,b)||
           await read('batches',[saved.id,saved.offset]))throw Error('term_binding_conflict');
        await bound(saved);
        await begin(tab,b,saved,saved.sortDocument);
      };
      return {...result,...await sorting.action(action,tab,b,resume,continueSaved)};
    }
    if(m.action==='status')return {protocol:b.fullPage||s?.fullPage?'homepage-continuous-v1':(b.viewport!=null||s?.viewport!=null)?'homepage-batch-v1':'continuous-v1',...(s?status(s):{state:'ready'})};
    if(active.has(b.id))return status(s);
    if(b.ack){
      if(s?.sortDocument)throw Error('receipt_mismatch');
      if(m.action!=='ack'||!s?.reason||!s.exported||s.count!==b.offset)throw Error('receipt_mismatch');
      s.acknowledged=true;await save(s,null,true);return status(s);
    }
    if(s?.acknowledged)return status(s);
    if(m.action==='finishSaved'){
      if(!s || s.reason || s.paused==='verification_required')throw Error('term_not_recoverable_as_partial');
      const originalPresent=(await chrome.tabs.query({})).some(t=>t.id===s.tab && t.windowId===s.window);
      if(originalPresent && s.session===await sessionId())throw Error('original_task_tab_available');
      s.reason='read_failure';s.paused=null;await save(s);
      active.add(b.id);
      try{await exportSaved(s);}finally{active.delete(b.id);}
      return status(s);
    }
    if(m.action==='export'){
      if(!s)throw Error('no_durable_record');
      if(sorted && !s.reason && s.count===s.offset)return status(s);
      if(s.paused && s.count===s.offset)return status(s);
      if(!s.paused && !s.reason){s.reason='read_failure';await save(s);}
      active.add(b.id);
      try{await exportSaved(s,!!s.paused);errors.delete(s.id);}finally{active.delete(b.id);}
      return status(s);
    }
    if(m.action!=='start')throw Error('unknown_term_action');
    if(s?.reason)return status(s);
    if(s && (s.tab!==tab.id || s.window!==tab.windowId || s.url!==tab.url))throw Error('window_unavailable');
    return begin(tab,b,s);
  }
  async function begin(tab,b,s,sortDocument){
    if(!s)s={sort:b.sort,fullPage:b.fullPage,viewport:b.viewport,anchor:b.anchor,anchorY:b.anchorY,id:b.id,query:b.query,offset:b.offset,count:b.offset,tab:tab.id,window:tab.windowId,url:tab.url,
      products:{},excluded:Object.fromEntries(b.seen.map(id=>[id,true])),remaining:b.remaining,stalls:0,bottom:0,last_added:Date.now(),reason:null};
    const session=await sessionId();
    if(s.session && s.session!==session)throw Error('browser_session_changed_export_saved');
    if(sortDocument)s.sortDocument=sortDocument;
    s.session=session;s.paused=null;delete s.last_error;delete s.diagnostic;errors.delete(s.id);await save(s);active.add(s.id);
    watched.set(s.id,{tab:s.tab,window:s.window,epoch:0});
    void collect(s);return status(s);
  }
  chrome.runtime.onMessage.addListener((m,sender,respond)=>{
    if(m?.type==='SHEIN_SORT_RESERVE'){respond({ok:false});return false;}
    if(['SHEIN_SORT_OBSERVED','SHEIN_SORT_STABLE'].includes(m?.type) && sender.id===chrome.runtime.id && sender.tab){
      lock(()=>m.type==='SHEIN_SORT_STABLE'?sorting.stable(m,sender):sorting.observed(m,sender)).then(ok=>respond({ok}),()=>respond({ok:false}));
      return true;
    }
    if(m?.type==='SHEIN_SORT_PROBE' && sender.id===chrome.runtime.id &&
       sender.url?.startsWith(chrome.runtime.getURL('collector.html')+'?')){
      // The dedicated collector is its own window. Its active tab is not the storefront.
      const params=new URL(sender.url).searchParams;
      const target=Number(params.get('tab'));
      (async()=>{
        if(!Number.isSafeInteger(target)||target<=0||params.get('popup_session')!==await sessionId())return null;
        const tab=await chrome.tabs.get(target);
        if(tab.id!==target||!tab.active||!tab.url?.startsWith('https://us.shein.com/'))return null;
        const page=await chrome.tabs.sendMessage(target,{type:'SHEIN_SORT_CAPABILITIES'});
        if(!page?.document_id||(await chrome.tabs.get(target)).url!==tab.url)return null;
        return {sort_capability:'controls-v1',version:chrome.runtime.getManifest().version,page:page.sort_capability,
          ...SheinSortSession.visualCapabilities(page)};
      })().then(respond,()=>respond(null));
      return true;
    }
    if(m?.type!=='SHEIN_TERM_ACTION'||sender.id!==chrome.runtime.id||sender.url!==chrome.runtime.getURL('popup_entry.html'))return false;
    if(m.action==='attach'){respond({error:'sort_extension_upgrade_required'});return false;}
    lock(()=>action(m)).then(respond,e=>respond({error:e.message}));
    return true;
  });
})();
