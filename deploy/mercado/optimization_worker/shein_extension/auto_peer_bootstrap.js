'use strict';
(() => {
  const requestPattern=/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
  const validId=value=>Number.isSafeInteger(value) && value>0;
  async function accept(api,host,data,sender,open,sessionId=async()=>null) {
    if (!data || !requestPattern.test(data.request_id || '') || !validId(data.tab_id) || !validId(data.window_id) || !/^[a-p]{32}$/.test(sender?.id || '')) return false;
    const tab=await api.tabs.get(data.tab_id);
    if (tab?.id!==data.tab_id || tab.windowId!==data.window_id) return false;
    const session=await sessionId();
    const state=await api.runtime.sendNativeMessage(host,{operation:'binding_status',tab_id:data.tab_id,window_id:data.window_id,session_id:session});
    if (state?.request_id!==data.request_id || state.platform!=='shein-us' || state.anchor_extension_id!==sender.id ||
        state.peer_extension_id!==api.runtime.id || state.anchor_active!==true) return false;
    await api.storage.session.set({['auto-connect:'+data.tab_id]:data.request_id});
    await open(data.tab_id,{quiet:true});
    return true;
  }
  globalThis.AutoPeerBootstrap={accept};
  if(typeof module!=='undefined')module.exports={accept};
})();
