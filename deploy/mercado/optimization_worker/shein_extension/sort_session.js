'use strict';
// All checks are local to the marked tab. No sort socket or popup lifetime.
globalThis.SheinSortSession=(()=>{
  const mode='marker-sort-v1';
  async function targetWindow(api,tab){
    const win=await api.windows.get(tab.windowId).catch(()=>null);
    if(!win||win.id!==tab.windowId||win.type!=='normal'||win.incognito)
      throw Error('sort_window_invalid');
    return win;
  }
  async function ensureFocused(api,tab){
    if(!(await targetWindow(api,tab)).focused)throw Error('window_unavailable');
  }
  async function checkTab(api,tab){
    const current=await api.tabs.query({active:true,windowId:tab.windowId});
    const now=current[0];
    if(current.length!==1||!now.active||now.windowId!==tab.windowId||
       now.id!==tab.id||now.url!==tab.url)throw Error('sort_target_changed');
    if(now.pendingUrl)throw Error('sort_navigation_pending');
  }
  // The toolbar popup can own focus. Only an explicit start may wait for
  // the original window to regain it. Never focus a window or activate a tab.
  async function awaitForeground(api,tab){
    const interval=150, attempts=20;
    const deadline=Date.now()+interval*attempts;
    for(let sample=0;sample<=attempts;sample++){
      await checkTab(api,tab);
      const win=await targetWindow(api,tab);
      if(Date.now()>deadline)break;
      if(win.focused)return;
      if(sample<attempts)await new Promise(resolve=>setTimeout(resolve,interval));
    }
    throw Error('sort_focus_timeout');
  }
  function visualCapabilities(cap){
    return {mode,page_mode:cap?.mode===mode?mode:null,visual_capability:'visual-native-v1',
      page_visual_capability:cap?.mode===mode&&cap.sort_capability==='controls-v1'&&
        cap.visual_capability==='visual-native-v1'?'visual-native-v1':null};
  }
  async function inspect(api,tab,b,{readOnly=false}={}){
    if(readOnly)await targetWindow(api,tab);
    else await ensureFocused(api,tab);
    await checkTab(api,tab);
    let cap;
    try{cap=await api.tabs.sendMessage(tab.id,{type:'SHEIN_SORT_CAPABILITIES',id:b.id,code:b.sort,query:b.query,offset:b.offset});}
    catch(e){
      throw Error(e.message?.includes('Receiving end does not exist')?'sort_receiver_missing':'message_unavailable');
    }
    if(cap?.error)throw Error(cap.error);
    if(cap?.mode!==mode||!cap.document_id)throw Error('sort_extension_upgrade_required');
    if(cap.blocked)throw Error('verification_required');
    if(cap.selected!==b.sort)throw Error('sort_unconfirmed');
    await checkTab(api,tab);
    return cap.document_id;
  }
  async function proof(api,tab,b,documentId,resume=false){
    const p=await api.tabs.sendMessage(tab.id,{type:'SHEIN_SORT_CONFIRM',code:b.sort,
      id:b.id,query:b.query,offset:b.offset,document_id:documentId,resume});
    if(p?.blocked)throw Error('verification_required');
    if(p?.error)throw Error(p.error);
    if(p?.sort_code!==b.sort||p.round_id!==b.id||p.query!==b.query||p.page!==1||
       p.sort_label!==({popular:'Most Popular',rated:'Top Rated'})[b.sort]||
       !['initial','loaded','changed','replaced'].includes(p.refresh))throw Error('sort_unconfirmed');
    return p;
  }
  return {mode,visualCapabilities,ensureFocused,awaitForeground,inspect,proof};
})();
