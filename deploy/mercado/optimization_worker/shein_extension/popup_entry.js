'use strict';
(async () => {
  const [tab] = await chrome.tabs.query({active:true,currentWindow:true});
  const url = tab?.url && new URL(tab.url);
  const mode='native-sort-v5';
  let term=globalThis.SheinTerm?.binding(tab?.url),doc;
  if(term?.sort)throw Error('旧版排序标记不可用，请使用原始 SHEIN 搜索结果页。');
  if(globalThis.SheinTerm?.homeQuery(tab?.url)){
    const link=await chrome.runtime.sendMessage({type:'SHEIN_TERM_ACTION',mode,action:'discover',
      tab:tab.id,window:tab.windowId});
    if(!link?.binding||!link.document_id)throw Error('未能自动绑定当前任务 · '+(link?.error||'sort_context_unavailable'));
    term=link.binding;
    doc=link.document_id;
  }
  if(term){
    const panel=document.createElement('main');
    const status=document.createElement('p');
    panel.append(status);document.body.replaceChildren(panel);
    status.setAttribute('role','status');
    const sorted=term.fullPage && ['popular','rated'].includes(term.sort);
    let timer,busy=false,closed=false;
    const details=document.createElement('details'),payload=document.createElement('pre');
    if(sorted){
      status.style.whiteSpace='pre-line';
      panel.style.minWidth='340px';
      const summary=document.createElement('summary');
      summary.textContent='查看诊断';
      payload.style.cssText='white-space:pre-wrap;overflow-wrap:anywhere';
      details.append(summary,payload);
    }
    const labels=term.ack?{ack:'确认 Worker 回执',status:'刷新状态'}:
      {...(sorted?{}:
        {start:term.fullPage?'采集当前首页':term.viewport!=null?'读取本批卡片':'开始连续采集'}),export:'导出已保存批次',finishSaved:'原标签已关闭，结束并补交',status:'刷新状态'};
    const buttons={};
    const label=code=>({popular:'Most Popular',rated:'Top Rated',recommend:'Recommend'})[code]||'未知';
    let port;
    function attach(message){
      return new Promise((resolve,reject)=>{
        port=chrome.runtime.connect({name:'shein-sort-popup'});
        port.onMessage.addListener(resolve);
        port.onDisconnect.addListener(()=>reject(Error('message_unavailable')));
        port.postMessage(message);
      });
    }
    function render(result,action){
      const s=result.sort_state;
      if(result.mode!==mode||result.page_mode!==mode||result.sort_capability!=='controls-v1'||
        s?.target!==term.sort||s.term_id!==term.id||s.offset!==term.offset)throw Error('sort_extension_upgrade_required');
      const switching=action==='attach'&&result.next==='close_popup'&&s.state==='bound_wait';
      const notice=switching?'已绑定 · 目标 '+label(term.sort)+' · 请关闭弹窗等待核验':
        result.next==='blocked'?'已暂停':
        result.next==='collecting'?'正在采集，无需点击':
        s.state==='native_active'?'已建立监听，请勿重复点击':'正在核验，无需点击';
      const saved=!result.acknowledged&&result.count>term.offset&&!result.running;
      const allowed={export:saved,finishSaved:saved&&!result.reason,status:true};
      for(const [name,button] of Object.entries(buttons))button.hidden=button.disabled=!allowed[name];
      status.textContent=[notice,result.exported?'已导出':'',s.reason||result.error||result.paused||result.reason,
        '已存批数 '+(result.count??term.offset)].filter(Boolean).join('\n');
      payload.textContent=JSON.stringify(result,null,2);
      if(switching&&!closed)port.postMessage({type:'displayed',attempt:s.attempt});
      if(!closed&&!switching&&(['arming','verifying','starting'].includes(s.state)||result.running))
        timer=setTimeout(()=>act('status'),1000);
    }
    async function act(action){
      if(busy||closed)return;
      clearTimeout(timer);
      busy=true;
      try{
        const send=a=>(a==='attach'?attach:message=>chrome.runtime.sendMessage(message))({type:'SHEIN_TERM_ACTION',mode,action:a,
          document_id:doc,window:tab.windowId,query:term.query,offset:term.offset,target:term.sort,
          id:term.id,tab:tab.id});
        let result=await send(action);
        if(result?.error&&result.count==null)throw Error(result.error);
        if(sorted&&['export','finishSaved'].includes(action))result=await send('status');
        if(sorted||action==='status'){
          const compatible=term.ack?['homepage-continuous-v1','homepage-batch-v1','continuous-v1'].includes(result?.protocol):
            result?.protocol===(term.fullPage?'homepage-continuous-v1':term.viewport!=null?'homepage-batch-v1':'continuous-v1');
          if(!compatible)throw Error('扩展后台版本不匹配，请重新加载 SHEIN 采集扩展。');
        }
        if(sorted)render(result,action);
        else {
          if(action==='status')for(const button of Object.values(buttons))button.disabled=false;
          status.textContent=JSON.stringify(result);
        }
      }catch(e){

        for(const [name,button] of Object.entries(buttons))button.disabled=name!=='status';
        status.textContent=e.message;
      }finally{busy=false;}
    }
    window.addEventListener('pagehide',()=>{closed=true;clearTimeout(timer);});
    for(const [action,label] of Object.entries(labels)){
      const button=document.createElement('button');
      buttons[action]=button;button.id=action+'Term';button.textContent=label;
      if(sorted&&action!=='status')button.hidden=true;
      button.onclick=()=>act(action);panel.append(button);
    }
    if(sorted)panel.append(details);
    await act(sorted?'attach':'status');return;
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
