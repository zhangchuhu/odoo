'use strict';
(async () => {
  const [tab] = await chrome.tabs.query({active:true,currentWindow:true});
  const term=globalThis.MercadoTerm?.binding(tab?.url);
  if(term){
    const panel=document.createElement('main');
    const status=document.createElement('p');
    panel.append(status);document.body.replaceChildren(panel);
    const labels=term.ack?{ack:'确认 Worker 回执',status:'刷新状态'}:
      {start:term.fullPage?'采集当前首页':term.viewport!=null?'读取本批卡片':'开始连续采集',export:'导出已保存批次',finishSaved:'原标签已关闭，结束并补交',status:'刷新状态'};
    const act=async action=>{
      try{
        const result=await chrome.runtime.sendMessage({type:'MERCADO_TERM_ACTION',action,id:term.id,tab:tab.id});
        if(action==='status'){
          const compatible=(term.ack ? ['homepage-continuous-v1','homepage-batch-v1','continuous-v1'].includes(result?.protocol) : result?.protocol===(term.fullPage?'homepage-continuous-v1':term.viewport!=null?'homepage-batch-v1':'continuous-v1'));
          for(const b of panel.querySelectorAll('button'))if(b.id!=='statusTerm')b.disabled=!compatible;
          if(!compatible){status.textContent='扩展后台版本不匹配，请重新加载 Mercado 采集扩展。';return;}
        }
        status.textContent=JSON.stringify(result);
      }catch(e){status.textContent=e.message;}
    };
    for(const [action,label] of Object.entries(labels)){
      const button=document.createElement('button');
      button.id=action+'Term';button.textContent=label;
      button.onclick=()=>act(action);panel.append(button);
    }
    await act('status');return;
  }
  location.replace(chrome.runtime.getURL('collector.html'));
})().catch(error=>{document.getElementById('error').textContent=String(error.message || error);});
