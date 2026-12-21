'use strict';

const HOME_VERIFY_PREFIX='home-verification:';
async function note(api,host,watch,code) {
  try {const {request_id,tab_id,window_id,session_id,event_id}=watch;await api.runtime.sendNativeMessage(host,{operation:'home_verification_diagnostic',request_id,tab_id,window_id,session_id,event_id,code});} catch (_) {}
}

async function startWatch(api,host,binding,rearm=false) {
  const {request_id,tab_id,window_id,session_id}=binding || {};
  if(typeof request_id!=='string'||!request_id||!Number.isSafeInteger(tab_id)||tab_id<1||!Number.isSafeInteger(window_id)||window_id<1||!/^[a-f0-9]{32}$/.test(session_id||''))return false;
  const info=await api.runtime.sendNativeMessage(host,{operation:rearm?'home_verification_rearm_gallery':'home_verification_info',request_id,tab_id,window_id,session_id});
  if(info?.ok!==true||!Number.isSafeInteger(info.event_id)||info.event_id<1||!['search','detail','gallery'].includes(info.stage)||!info.expected||typeof info.expected!=='object')return false;
  const key=HOME_VERIFY_PREFIX+request_id;
  const watch={request_id,tab_id,window_id,session_id,event_id:info.event_id,stage:info.stage,expected:info.expected,expires:Date.now()+86400000};
  await api.storage.session.set({[key]:watch});
  await api.alarms.create(key,{periodInMinutes:0.5});
  await note(api,host,watch,'watch_started');
  return true;
}

async function checkWatch(api,host,request) {
  const key=HOME_VERIFY_PREFIX+request;
  try {
    const watch=(await api.storage.session.get(key))[key];
    if(!watch||watch.request_id!==request||Date.now()>=watch.expires){if(watch)await note(api,host,watch,'watch_expired');await api.alarms.clear(key);await api.storage.session.remove(key);return false;}
    let tab;
    try { tab=await api.tabs.get(watch.tab_id); }
    catch (_) { await note(api,host,watch,'tab_unavailable');return false; }
    if(tab?.id!==watch.tab_id||tab.windowId!==watch.window_id){await note(api,host,watch,'window_changed');return false;}
    let status;try {status=await api.tabs.sendMessage(watch.tab_id,{type:'MERCADO_COLLECTOR_STATUS'});} catch (_) {await note(api,host,watch,'receiver_unavailable');return false;}
    if(!status){await note(api,host,watch,'receiver_unavailable');return false;}
    if(status.error){await note(api,host,watch,'page_blocked');return false;}
    let page;
    if(watch.stage==='search') {
      const observed=await api.tabs.sendMessage(watch.tab_id,{type:'MERCADO_COLLECTOR_EXTRACT_SEARCH',query:watch.expected.query,prior:[],limit:30,strict_scope:true,with_sales:true});
      if(observed?.error||!Array.isArray(observed?.observations)||typeof observed.search_query!=='string'){await note(api,host,watch,'page_unreadable');return false;}
      if(observed?.verified_scope!==true||typeof watch.expected.query!=='string'||observed.search_query.normalize('NFC').toLowerCase()!==watch.expected.query.normalize('NFC').toLowerCase()||observed.page_url!==status.page_url){await note(api,host,watch,'page_changed');return false;}
      page={url:observed.page_url,query:observed.search_query,blocked:false};
    } else if(watch.stage==='detail' || watch.stage==='gallery') {
      const observed=await api.tabs.sendMessage(watch.tab_id,{type:'MERCADO_COLLECTOR_EXTRACT_DETAIL',identity:'mercado-libre-mx:'+watch.expected.product_id});
      if(observed?.blocked){await note(api,host,watch,'page_blocked');return false;}
      if(typeof observed?.product_id==='string' && observed.product_id!==watch.expected.product_id){await note(api,host,watch,'page_changed');return false;}
      if(observed?.identity_matches!==true||!observed?.title||observed.page_url!==status.page_url){await note(api,host,watch,'page_unreadable');return false;}
      page={url:observed.page_url,product_id:observed.product_id,blocked:false};
    } else return false;
    await note(api,host,watch,'page_cleared');
    const {request_id,tab_id,window_id,session_id}=watch;
    const result=await api.runtime.sendNativeMessage(host,{operation:'home_verification_observed',request_id,tab_id,window_id,session_id,event_id:watch.event_id,page});
    if(result?.ok!==true)return false;
    await api.alarms.clear(key);await api.storage.session.remove(key);return true;
  } catch (_) {return false;}
}

globalThis.HomeVerificationWatcher={startWatch,checkWatch,note,HOME_VERIFY_PREFIX};
if(typeof module!=='undefined')module.exports={startWatch,checkWatch,note,HOME_VERIFY_PREFIX};
