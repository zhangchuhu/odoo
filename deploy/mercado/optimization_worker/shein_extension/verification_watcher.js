'use strict';
const SHEIN_VERIFY_PREFIX='shein-verification:';
async function startWatch(api,host,binding,rearm=false){
 const {request_id,tab_id,window_id,session_id}=binding||{};
 if(typeof request_id!=='string'||!request_id||!Number.isSafeInteger(tab_id)||tab_id<1||!Number.isSafeInteger(window_id)||window_id<1||!/^[a-f0-9]{32}$/.test(session_id||''))return false;
 const info=await api.runtime.sendNativeMessage(host,{operation:rearm?'home_verification_rearm_gallery':'home_verification_info',request_id,tab_id,window_id,session_id});
 if(info?.ok!==true||!Number.isSafeInteger(info.event_id)||info.event_id<1||!['detail','gallery'].includes(info.stage)||info.expected?.platform!=='shein-us'||typeof info.expected.product_id!=='string')return false;
 const key=SHEIN_VERIFY_PREFIX+request_id;await api.storage.session.set({[key]:{...binding,event_id:info.event_id,stage:info.stage,expected:info.expected,expires:Date.now()+86400000}});await api.alarms.create(key,{periodInMinutes:0.5});return true;
}
async function checkWatch(api,host,request){
 const key=SHEIN_VERIFY_PREFIX+request;
 try{
  const watch=(await api.storage.session.get(key))[key];
  if(!watch||watch.request_id!==request||Date.now()>=watch.expires){await api.alarms.clear(key);await api.storage.session.remove(key);return false;}
  const tab=await api.tabs.get(watch.tab_id);if(tab?.id!==watch.tab_id||tab.windowId!==watch.window_id)return false;
  const status=await api.tabs.sendMessage(watch.tab_id,{type:'SHEIN_COLLECTOR_STATUS'});if(!status||status.error)return false;
  const observed=await api.tabs.sendMessage(watch.tab_id,{type:'SHEIN_COLLECTOR_EXTRACT_DETAIL',identity:'shein-us:'+watch.expected.product_id});
  if(observed?.blocked||observed?.identity_matches!==true||observed.product_id!==watch.expected.product_id||!observed.title||observed.page_url!==status.page_url)return false;
  const {request_id,tab_id,window_id,session_id}=watch;
  const result=await api.runtime.sendNativeMessage(host,{operation:'home_verification_observed',request_id,tab_id,window_id,session_id,event_id:watch.event_id,page:{url:observed.page_url,product_id:observed.product_id,blocked:false}});
  if(result?.ok!==true)return false;await api.alarms.clear(key);await api.storage.session.remove(key);return true;
 }catch(_){return false;}
}
globalThis.SheinVerificationWatcher={startWatch,checkWatch,SHEIN_VERIFY_PREFIX};
if(typeof module!=='undefined')module.exports={startWatch,checkWatch,SHEIN_VERIFY_PREFIX};
