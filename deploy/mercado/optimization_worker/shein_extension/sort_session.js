'use strict';
// All checks are local to the marked tab. No sort socket or popup lifetime.
globalThis.SheinSortSession=(()=>{
  const mode='marker-sort-v1';
  async function ensureFocused(api,tab){
    const win=await api.windows.getLastFocused();
    if(!win.focused||win.id!==tab.windowId||win.type!=='normal'||win.incognito)
      throw Error('window_unavailable');
  }
  function visualCapabilities(cap){
    return {mode,page_mode:cap?.mode===mode?mode:null,visual_capability:'visual-native-v1',
      page_visual_capability:cap?.mode===mode&&cap.sort_capability==='controls-v1'&&
        cap.visual_capability==='visual-native-v1'?'visual-native-v1':null};
  }
  async function inspect(api,tab,b){
    await ensureFocused(api,tab);
    const current=await api.tabs.query({active:true,windowId:tab.windowId});
    if(current.length!==1||current[0].id!==tab.id||current[0].url!==tab.url||
       !current[0].active||current[0].pendingUrl)throw Error('window_unavailable');
    let cap;
    try{cap=await api.tabs.sendMessage(tab.id,{type:'SHEIN_SORT_CAPABILITIES',id:b.id,code:b.sort,query:b.query,offset:b.offset});}
    catch(e){
      throw Error(e.message?.includes('Receiving end does not exist')?'sort_receiver_missing':'message_unavailable');
    }
    if(cap?.error)throw Error(cap.error);
    if(cap?.mode!==mode||!cap.document_id)throw Error('sort_extension_upgrade_required');
    if(cap.blocked)throw Error('verification_required');
    if(cap.selected!==b.sort)throw Error('sort_unconfirmed');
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
  return {mode,visualCapabilities,ensureFocused,inspect,proof};
})();
