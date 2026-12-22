'use strict';
(async () => {
  const [tab] = await chrome.tabs.query({active:true,currentWindow:true});
  const url = tab?.url && new URL(tab.url);
  const term=globalThis.SheinTerm?.binding(tab?.url);
  if(term){
    const {windowId}=tab;
    const mode='marker-sort-v1',panel=document.createElement('main'),status=document.createElement('p');
    panel.append(status);
    document.body.replaceChildren(panel);
    status.setAttribute('role','status');
    const labels=term.ack?{ack:'确认 Worker 回执',status:'刷新状态'}:
      {start:term.fullPage?'采集当前首页':term.viewport!=null?'读取本批卡片':'开始连续采集',
       export:'导出已保存批次',finishSaved:'原标签已关闭，结束并补交',status:'刷新状态'};
    const buttons={};
    let busy=false,documentId;
    const sorted=!!term.sort;
    const target=({popular:'Most Popular',rated:'Top Rated'})[term.sort];
    if(sorted){
      const info=document.createElement('p');
      info.textContent=term.query+' · '+target+' · 起始批次 '+term.offset+' · '+chrome.runtime.getManifest().version;
      panel.append(info);
    }
    async function act(action){
      if(busy || (action!=='status' && buttons[action].disabled))return;
      busy=true;
      for(const button of Object.values(buttons))button.disabled=true;
      try{
        const start=sorted&&action==='start';
        const release=start&&!(await chrome.windows.get(windowId)).focused;
        const receipt=chrome.runtime.sendMessage({type:'SHEIN_TERM_ACTION',action,
          mode,id:term.id,tab:tab.id,windowId,url:tab.url,documentId});
        // Dispatch once before returning focus. The background owns the request.
        if(release)window.close();
        const result=await receipt;
        if(!result||result.error&&result.count==null)throw Error(result?.error||'message_unavailable');
        if(action==='status'){
          const compatible=term.ack?['homepage-continuous-v1','homepage-batch-v1','continuous-v1'].includes(result.protocol):
            result.protocol===(term.fullPage?'homepage-continuous-v1':term.viewport!=null?'homepage-batch-v1':'continuous-v1');
          if(!compatible||sorted&&(result.mode!==mode||result.id!==term.id||result.query!==term.query||
            result.sort!==term.sort||result.offset!==term.offset))throw Error('sort_extension_upgrade_required');
        }
        const ready=result.state==='ready';
        if(sorted&&ready){
          if(!result.documentId)throw Error('document_changed');
          documentId=result.documentId;
        }
        // A progress check must not hold the original window out of focus
        // while the writer is waiting to capture the next viewport.
        if(sorted&&action==='status'&&result.running&&!(await chrome.windows.get(windowId)).focused){
          window.close();
          return;
        }
        const idle=!result.running&&!result.acknowledged;
        if(buttons.start)buttons.start.disabled=sorted?!ready:!idle;
        if(buttons.ack)buttons.ack.disabled=!idle||!result.exported||result.count!==term.offset;
        for(const name of ['export','finishSaved'])if(buttons[name])
          buttons[name].disabled=!idle||ready||(name==='finishSaved'&&!!result.reason);
        status.textContent=(sorted?(ready?'准备就绪':result.running?'正在采集':'采集状态')+' · ':'')+JSON.stringify(result);
      }catch(error){status.textContent=error.message;}
      finally{busy=false;buttons.status.disabled=false;}
    }
    for(const [action,label] of Object.entries(labels)){
      const button=document.createElement('button');
      buttons[action]=button;button.id=action+'Term';button.textContent=label;
      button.disabled=true;button.onclick=()=>act(action);panel.append(button);
    }
    await act('status');return;
  }
  if(url?.origin==='https://us.shein.com'&&url.pathname.startsWith('/pdsearch/')&&
     !url.hash.startsWith('#codex-search=')){
    document.getElementById('error').textContent='未设置任务标记或标记无效';
    return;
  }
  const match = url?.origin === 'https://us.shein.com' && /^#codex-search=([a-f0-9]{64})~(.+?)(~end)?$/.exec(url.hash);
  if (match) {
    const panel=document.createElement('main');
    document.body.replaceChildren(panel);
    const query=decodeURIComponent(match[2]);
    const status=document.createElement('p');
    const end = Boolean(match[3]);
    panel.append(status);
    try {
      const read=()=>chrome.tabs.sendMessage(tab.id,{type:'SHEIN_COLLECTOR_EXTRACT_HOME_SEARCH',query,limit:100});
      const observation=await read();
      if (observation.error || observation.search_query?.trim().toLowerCase()!==query.trim().toLowerCase()
          || observation.page_url!==tab.url) throw Error('当前页与任务搜索词不一致');
      const same=async () => (await chrome.tabs.query({active:true,windowId:tab.windowId}))[0]?.id===tab.id;
      if(!await same()) throw Error('当前标签已切换');
      const shot=await chrome.tabs.captureVisibleTab(tab.windowId,{format:'jpeg',quality:65});
      if(!await same() || JSON.stringify(await read())!==JSON.stringify(observation))
        throw Error('采集期间页面已变化，请重新读取');
      const packet={operation:'search_save',data:{operation_id:match[1],
        observation:{...observation,operation_id:match[1],end},screenshot:shot.split(',')[1]}};
      const objectUrl=URL.createObjectURL(new Blob([JSON.stringify(packet)],{type:'application/json'}));
      try {
        await chrome.downloads.download({url:objectUrl,filename:'shein-search-'+match[1]+'.json',saveAs:false,conflictAction:'overwrite'});
        status.textContent='已导出本次批次';
      } finally { setTimeout(()=>URL.revokeObjectURL(objectUrl),30000); }
    } catch(error) {
      status.textContent = String(error.message || error);
    }
    return;
  }
  location.replace(chrome.runtime.getURL('collector.html'));
})().catch(error=>{document.getElementById('error').textContent=String(error.message || error);});
