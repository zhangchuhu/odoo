'use strict';
(async () => {
  const [tab] = await chrome.tabs.query({active:true,currentWindow:true});
  const url = tab?.url && new URL(tab.url);
  const term=globalThis.SheinTerm?.binding(tab?.url);
  if(term){
    const panel=document.createElement('main');
    const status=document.createElement('p');
    panel.append(status);document.body.replaceChildren(panel);
    status.setAttribute('role','status');
    const sorted=term.fullPage && ['popular','rated'].includes(term.sort);
    const mode='native-sort-v3';
    let attempt,documentId,licensed,timer,busy=false,closed=false;
    const outcome=document.createElement('select');
    const details=document.createElement('details'),payload=document.createElement('pre');
    if(sorted){
      status.style.whiteSpace='pre-line';
      panel.style.minWidth='340px';
      const summary=document.createElement('summary');
      summary.textContent='查看协议详情';
      payload.style.cssText='white-space:pre-wrap;overflow-wrap:anywhere';
      details.append(summary,payload);
      outcome.setAttribute('aria-label','未选择原因');
      outcome.hidden=true;
      for(const value of ['unknown','control_unavailable','menu_unopened','menu_lost',
        'visual_uncalibrated','visual_ambiguous','visual_menu_unopened'])outcome.add(new Option(value,value));
      panel.append(outcome);
    }
    const labels=term.ack?{ack:'确认 Worker 回执',status:'刷新状态'}:
      {...(sorted?{startNative:'开始原生排序',beginVerified:'开始已核验首页采集',cancelNative:'撤销本轮排序',reportNativeBlocked:'未选择，记录阻塞',verifyOnly:'仅复核排序'}:
        {start:term.fullPage?'采集当前首页':term.viewport!=null?'读取本批卡片':'开始连续采集'}),export:'导出已保存批次',finishSaved:'原标签已关闭，结束并补交',status:'刷新状态'};
    const buttons={};
    const label=code=>({popular:'Most Popular',rated:'Top Rated',recommend:'Recommend'})[code]||'未知';
    function render(result,action){
      const s=result.sort_state;
      if(result.mode!==mode||result.page_mode!==mode||result.sort_capability!=='controls-v1'||
        s?.target!==term.sort||s.term_id!==term.id||s.offset!==term.offset)throw Error('sort_extension_upgrade_required');
      const active=s.state==='native_active'&&s.owner==='native'&&s.selection_state==='reserved'&&
        s.tab===tab.id&&s.window===tab.windowId&&s.attempt;
      if(!active||licensed!==s.attempt)licensed=null;
      if(action==='startNative'&&active&&result.grant===true)licensed=s.attempt;
      attempt=s.attempt;documentId=s.document_id;
      const visual=result.visual_capability==='visual-native-v1'&&result.page_visual_capability==='visual-native-v1';
      outcome.hidden=!active;
      for(const option of outcome.options)if(option.value.startsWith('visual_'))option.disabled=!visual;
      const allowed={startNative:s.state==='ready'&&result.count===undefined,
        beginVerified:s.state==='verified'&&s.begin_count===0,
        cancelNative:['native_active','verifying','verified'].includes(s.state)&&!s.begin_count,
        reportNativeBlocked:active&&s.selected!==s.target,verifyOnly:active&&s.selected===s.target,
        export:result.count>term.offset&&!result.running,finishSaved:result.count>term.offset&&!result.running&&!result.reason,status:true};
      for(const [name,button] of Object.entries(buttons)){
        button.hidden=button.disabled=!allowed[name];
      }
      outcome.onchange=()=>{buttons.reportNativeBlocked.disabled=!allowed.reportNativeBlocked||outcome.value==='unknown';};
      outcome.onchange();
      const notice=licensed?'本次原生操作已授权 grant=true':
        ['native_active','unknown'].includes(s.state)?'仅复核，勿重新点击页面':'';
      const time=' · 已用 '+Math.floor(s.elapsed_ms/1000)+' 秒';
      status.textContent=[
        '后台及当前页 controls-v1 '+mode+(visual?' visual-native-v1':''),
        notice, '搜索词 '+term.query,
        '目标 '+label(term.sort)+' · 当前 '+label(s.selected),
        '执行主体 Codex · 阶段 '+s.state+time,
        '菜单 '+(s.menu_seen?'已见':'未知')+' · 展开输入 '+(s.expand_input||'unknown'),
        '选择 '+(s.selection_state||'unknown')+' · 刷新 '+(s.refresh||'unknown'),
        '启动次数 '+(s.begin_count??(s.state==='ready'?0:'unknown'))+' · 已存批数 '+(result.count??term.offset),
        result.exported?'已导出':'',s.reason||result.error||result.paused||result.reason
      ].filter(Boolean).join('\n');
      payload.textContent=JSON.stringify({...result,grant:undefined},null,2);
      if(!closed&&(['arming','native_active','verifying','collecting'].includes(s.state)&&result.count===undefined||result.running)){
        timer=setTimeout(()=>act('status'),1000);
      }
    }
    async function act(action){
      if(busy||closed)return;
      clearTimeout(timer);
      busy=true;
      try{
        const send=a=>chrome.runtime.sendMessage({type:'SHEIN_TERM_ACTION',mode,action:a,attempt,
          document_id:documentId,window:tab.windowId,query:term.query,offset:term.offset,target:term.sort,
          native_result:outcome.value,id:term.id,tab:tab.id});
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
        licensed=null;
        for(const [name,button] of Object.entries(buttons))button.disabled=name!=='status';
        status.textContent=e.message;
      }finally{busy=false;}
    }
    window.addEventListener('pagehide',()=>{closed=true;clearTimeout(timer);licensed=null;});
    for(const [action,label] of Object.entries(labels)){
      const button=document.createElement('button');
      buttons[action]=button;button.id=action+'Term';button.textContent=label;
      if(sorted&&action!=='status')button.hidden=true;
      button.onclick=()=>act(action);panel.append(button);
    }
    if(sorted)panel.append(details);
    await act('status');return;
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
