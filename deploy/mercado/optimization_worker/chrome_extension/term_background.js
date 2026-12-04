'use strict';
(() => {
  const {binding,knownSales,shards,normalize,limits}=MercadoTerm;
  const active=new Set();
  const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const errors=new Map();
  const watched=new Map();
  const pauseErrors=new Set(['window_unavailable','verification_required','capture_permission_required']);
  let dbPromise;
  function database(){
    if(!dbPromise)dbPromise=new Promise((resolve,reject)=>{
      const req=indexedDB.open('mercado-search-term-v1',1);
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
      await chrome.downloads.download({url:data,filename:'mercado-term-'+s.id+'-'+packet.data.first_batch+'.json',saveAs:false,conflictAction:'overwrite'});
    }
    delete s.last_error;
    errors.delete(s.id);
    if(prefix)s.prefix_exported=s.count;
    else s.exported=true;
    await save(s);
  }
  async function digest(batch){
    const raw=new TextEncoder().encode(JSON.stringify(batch));
    return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',raw)),b=>b.toString(16).padStart(2,'0')).join('');
  }
  chrome.tabs.onActivated.addListener(info=>{
    for(const watch of watched.values())if(watch.window===info.windowId)watch.epoch++;
  });
  chrome.tabs.onUpdated.addListener((id,change)=>{
    if(change.status==='loading'||change.url){
      for(const watch of watched.values())if(watch.tab===id)watch.epoch++;
    }
  });
  async function bound(s){
    const [tab]=await chrome.tabs.query({active:true,windowId:s.window});
    if(tab?.id!==s.tab||tab.url!==s.url)throw Error('window_unavailable');
  }
  async function capture(s){
    const watch=watched.get(s.id),epoch=watch.epoch;
    await bound(s);
    const readPage=()=>chrome.tabs.sendMessage(s.tab,{type:'MERCADO_TERM_VIEWPORT',query:s.query});
    const page=await readPage();
    if(page?.blocked)throw Error('verification_required');
    if(!page?.document_id || page.error || page.page_url!==s.url || normalize(page.search_query||'')!==normalize(s.query) ||
       !(page.observations?.length||page.no_results) || (page.no_results && s.count))throw Error('unreadable');
    let image;
    try{image=await chrome.tabs.captureVisibleTab(s.window,{format:'jpeg',quality:65});}
    catch(e){
      if(/permission|activeTab|<all_urls>|not allowed|access.*denied/i.test(e.message))throw Error('capture_permission_required');
      throw e;
    }
    await bound(s);
    if(JSON.stringify(await readPage())!==JSON.stringify(page)||epoch!==watch.epoch)throw Error('viewport_changed');
    const {document_id,at_end,...observation}=page;
    const screenshot=image.split(',')[1];
    if(!image.startsWith('data:image/jpeg;base64,') || !screenshot || screenshot.length>4*Math.ceil(8*1024*1024/3))throw Error('capture_failed');
    return {batch:{observation:{...observation,operation_id:s.id},screenshot},at_end,document_id};
  }
  async function retry(fn){
    for(let i=0;;i++)try{return await fn();}catch(e){
      if(i || pauseErrors.has(e.message))throw e;
      await delay(limits.delay);
    }
  }
  async function collect(s){
    try {
      while(!s.reason){
        let view;
        try {
          view=await retry(()=>capture(s));
        } catch(e){
          if(pauseErrors.has(e.message)){s.paused=e.message;await save(s);return;}
          s.reason='read_failure';await save(s);break;
        }
        const {batch,at_end,document_id}=view;
        let added=0;
        for(const card of batch.observation.observations){
          if(!/^MLMU?\d+$/.test(card.product_id))continue;
          const known=knownSales(card.sales_text)&&card.is_ad===false;
          if(!(card.product_id in s.products)||(!s.products[card.product_id]&&known))added++;
          s.products[card.product_id]=known||!!s.products[card.product_id];
        }
        if(added)s.last_added=Date.now();
        s.stalls=added?0:s.stalls+1;
        s.bottom=at_end&&!added?s.bottom+1:0;
        if(batch.observation.no_results)s.reason='no_results';
        else if(Object.keys(s.products).filter(id=>s.products[id] && !s.excluded?.[id]).length>=(s.remaining || limits.target))s.reason='target';
        else if(s.bottom>=limits.stalls){s.reason='end';batch.observation.end=true;}
        else if(!at_end && s.stalls>=limits.stalls)s.reason='no_progress';
        else if(Date.now()-s.last_added>=limits.idle)s.reason='timeout';
        s.count++;
        await save(s,{batch,digest:await digest(batch),added});
        if(!s.reason){
          try{await retry(async()=>{
            await bound(s);
            const result=await chrome.tabs.sendMessage(s.tab,{type:'MERCADO_TERM_SCROLL',document_id,url:s.url});
            if(result?.blocked)throw Error('verification_required');
            if(!result||result.error)throw Error('scroll_failed');
          });}catch(e){
            if(pauseErrors.has(e.message)){s.paused=e.message;await save(s);return;}
            s.reason='read_failure';await save(s);break;
          }
          await delay(limits.delay);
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
  const status=s=>({count:s.count,error:errors.get(s.id)||s.last_error||null,prefix_exported:s.prefix_exported,reason:s.reason,paused:s.paused,exported:!!s.exported,acknowledged:!!s.acknowledged,running:active.has(s.id)});
  async function action(m){
    const tab=await chrome.tabs.get(m.tab);
    const b=binding(tab.url);
    if(!b||!tab.active||b.id!==m.id)throw Error('term_binding_mismatch');
    let s=await read('terms',b.id);
    if(s && (s.query!==b.query || (!b.ack && s.offset!==b.offset)))throw Error('term_binding_conflict');
    if(m.action==='status')return {protocol:'continuous-v1',...(s?status(s):{state:'ready'})};
    if(active.has(b.id))return status(s);
    if(b.ack){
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
      if(s.paused && s.count===s.offset)return status(s);
      if(!s.paused && !s.reason){s.reason='read_failure';await save(s);}
      active.add(b.id);
      try{await exportSaved(s,!!s.paused);errors.delete(s.id);}finally{active.delete(b.id);}
      return status(s);
    }
    if(m.action!=='start')throw Error('unknown_term_action');
    if(s?.reason)return status(s);
    if(s && (s.tab!==tab.id || s.window!==tab.windowId || s.url!==tab.url))throw Error('window_unavailable');
    if(!s)s={id:b.id,query:b.query,offset:b.offset,count:b.offset,tab:tab.id,window:tab.windowId,url:tab.url,
      products:{},excluded:Object.fromEntries(b.seen.map(id=>[id,true])),remaining:b.remaining,stalls:0,bottom:0,last_added:Date.now(),reason:null};
    const session=await sessionId();
    if(s.session && s.session!==session)throw Error('browser_session_changed_export_saved');
    s.session=session;s.paused=null;delete s.last_error;errors.delete(s.id);await save(s);active.add(s.id);
    watched.set(s.id,{tab:s.tab,window:s.window,epoch:0});
    void collect(s);return status(s);
  }
  chrome.runtime.onMessage.addListener((m,sender,respond)=>{
    if(m?.type!=='MERCADO_TERM_ACTION'||sender.id!==chrome.runtime.id||sender.url!==chrome.runtime.getURL('popup_entry.html'))return false;
    navigator.locks.request('mercado-term-action',()=>action(m)).then(respond,e=>respond({error:e.message}));
    return true;
  });
})();
