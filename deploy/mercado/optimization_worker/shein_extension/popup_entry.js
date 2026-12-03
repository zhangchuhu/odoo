'use strict';
(async () => {
  const [tab] = await chrome.tabs.query({active:true,currentWindow:true});
  const url = tab?.url && new URL(tab.url);
  const match = url?.origin === 'https://us.shein.com' && /^#codex-search=([a-f0-9]{64})~(.+)$/.exec(url.hash);
  if (match) {
    const panel=document.createElement('main');
    document.body.replaceChildren(panel);
    const query=decodeURIComponent(match[2]);
    const status=document.createElement('p');
    const addButton=(label,end) => {
      const button=document.createElement('button');
      button.textContent=label;
      panel.append(button);
      button.onclick=async () => {
        button.disabled=true;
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
            await chrome.downloads.download({url:objectUrl,filename:'shein-search-'+match[1]+'.json',saveAs:true});
            status.textContent='已导出本次批次';
          } finally { setTimeout(()=>URL.revokeObjectURL(objectUrl),30000); }
        } catch(error){status.textContent=String(error.message || error);}
        finally {button.disabled=false;}
      };
    };
    addButton('读取当前搜索卡片',false);
    addButton('读取并结束当前搜索词',true);
    panel.append(status);
    return;
  }
  location.replace(chrome.runtime.getURL('collector.html'));
})().catch(error=>{document.getElementById('error').textContent=String(error.message || error);});
