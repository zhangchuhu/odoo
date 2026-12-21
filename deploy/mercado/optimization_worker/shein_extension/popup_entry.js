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
    let attempt;
    const outcome=document.createElement('select');
    if(sorted){
      outcome.setAttribute('aria-label','原生操作结果');
      outcome.hidden=true;
      for(const value of ['unknown','hover_unavailable','hover_opened','hover_no_menu','expand_opened','menu_lost',
        'visual_arrow','visual_option','visual_both','visual_uncalibrated','visual_ambiguous','visual_menu_unopened'])
        outcome.add(new Option(value,value));
      panel.append(outcome);
    }
    const labels=term.ack?{ack:'确认 Worker 回执',status:'刷新状态'}:
      {...(sorted?{start:'切换排序并采集首页',takeOver:'交给原生控件',reportNativeBlocked:'未选择，记录阻塞',verifyAndStart:'复核排序并继续'}:
        {start:term.fullPage?'采集当前首页':term.viewport!=null?'读取本批卡片':'开始连续采集'}),export:'导出已保存批次',finishSaved:'原标签已关闭，结束并补交',status:'刷新状态'};
    let busy=false;
    const act=async action=>{
      if(busy)return;
      busy=true;
      try{
        const result=await chrome.runtime.sendMessage({type:'SHEIN_TERM_ACTION',action,attempt,native_result:outcome.value,id:term.id,tab:tab.id});
        // Only the direct reply to this popup's click grants a fresh handoff.
        const receipt=result?.sort_state;
        const fresh=action==='takeOver'&&!!attempt&&receipt?.state==='native_active'&&
          receipt.owner==='native'&&receipt.selection_state==='reserved'&&receipt.remaining_ms>0&&
          !!receipt.attempt&&receipt.attempt!==attempt&&receipt.tab===tab.id&&receipt.window===tab.windowId&&
          receipt.term_id===term.id&&receipt.offset===term.offset&&receipt.target===term.sort&&
          result.protocol==='homepage-continuous-v1';
        if(sorted&&!result?.error&&action!=='status'&&!fresh){
          busy=false;
          return await act('status');
        }
        if(result?.error){status.textContent=result.error;return;}
        if(action==='status'){
          const compatible=(term.ack ? ['homepage-continuous-v1','homepage-batch-v1','continuous-v1'].includes(result?.protocol) : result?.protocol===(term.fullPage?'homepage-continuous-v1':term.viewport!=null?'homepage-batch-v1':'continuous-v1'));
          for(const b of panel.querySelectorAll('button'))if(b.id!=='statusTerm')b.disabled=!compatible;
          if(!compatible){status.textContent='扩展后台版本不匹配，请重新加载 SHEIN 采集扩展。';return;}
        }
        if(sorted){
          const s=result.sort_state;
          attempt=s?.attempt;
          outcome.hidden=s?.state!=='native_active';
          const label=code=>({popular:'Most Popular',rated:'Top Rated',recommend:'Recommend'})[code]||'未知';
          const allowed={start:s?.state==='ready'&&result.count===undefined,takeOver:s?.can_take_over,
            reportNativeBlocked:!!attempt&&s.state==='native_active'&&s.remaining_ms>0,
            verifyAndStart:attempt&&s.remaining_ms>0&&['native_active','unknown'].includes(s?.state),status:true,
            export:result.count>term.offset&&!result.running,finishSaved:result.count>term.offset&&!result.running&&!result.reason};
          for(const [name,allow] of Object.entries(allowed)){
            const button=document.getElementById(name+'Term');
            button.hidden=!allow;button.disabled=!allow;
          }
          const report=document.getElementById('reportNativeBlockedTerm');
          const verify=document.getElementById('verifyAndStartTerm');
          outcome.onchange=()=>{
            const failed=['visual_uncalibrated','visual_ambiguous','visual_menu_unopened'].includes(outcome.value);
            report.disabled=report.hidden||!failed;
            verify.disabled=verify.hidden||(!outcome.hidden&&failed);
          };
          outcome.onchange();
          const time=s?.remaining_ms==null?'':' · 剩余 '+Math.floor(s.remaining_ms/1000)+' 秒（刷新时）';
          const visual=result.visual_capability==='visual-native-v1'&&
            result.page_visual_capability==='visual-native-v1'&&result.sort_capability==='controls-v1';
          for(const option of outcome.options)if(option.value.startsWith('visual_'))option.disabled=!visual;
          const readiness=visual?'后台及当前页 controls-v1 visual-native-v1':'视觉定位不可用';
          const handoff=fresh?' · 本次接管成功':
            ['native_active','unknown'].includes(s?.state)?' · 仅复核，勿重新点击页面':'';
          status.textContent=readiness+handoff+' · 目标 '+label(term.sort)+' · 当前 '+label(s?.selected)+' · 阶段 '+(s?.state||'未核实')+time+
            ' · 已存批数 '+(result.count??term.offset)+' · '+JSON.stringify(result);
        }else status.textContent=JSON.stringify(result);
      }catch(e){status.textContent=e.message;}
      finally{busy=false;}
    };
    for(const [action,label] of Object.entries(labels)){
      const button=document.createElement('button');
      button.id=action+'Term';button.textContent=label;
      if(sorted&&action!=='status')button.hidden=true;
      button.onclick=()=>act(action);panel.append(button);
    }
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
