'use strict';
(() => {
  const requestPattern=/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
  const validId=value=>Number.isSafeInteger(value) && value>0;
  async function bootstrap({extensionId,discover,register,create,open}) {
    const state=await discover();
    if (!state || !requestPattern.test(state.request_id || '') || state.anchor_extension_id!==extensionId ||
        !['mercado-libre-mx','shein-us'].includes(state.platform) ||
        (state.platform==='shein-us' && !/^[a-p]{32}$/.test(state.peer_extension_id || ''))) return 'idle';
    const anchor=await register(state.request_id);
    if (!validId(anchor?.window_id) || anchor.error) throw Error('anchor_registration_failed');
    const tab=await create(state.request_id,anchor);
    if (!validId(tab?.tab_id) || tab.window_id!==anchor.window_id) throw Error('task_tab_window_changed');
    await open({request_id:state.request_id,platform:state.platform,peer_extension_id:state.peer_extension_id,
                tab_id:tab.tab_id,window_id:tab.window_id});
    return 'ready';
  }
  globalThis.AutoTaskBootstrap={bootstrap};
  if(typeof module!=='undefined')module.exports={bootstrap};
})();
