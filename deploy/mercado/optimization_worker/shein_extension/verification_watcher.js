'use strict';
const SHEIN_VERIFY_PREFIX='shein-verification:';
const checksInProgress = new Set();
// Alarm and session storage updates must move together across asynchronous callbacks.
const watchUpdates = new Map();
async function updateWatch(key, change) {
 const prior = watchUpdates.get(key) || Promise.resolve();
 const next = prior.catch(() => {}).then(change);
 watchUpdates.set(key, next);
 try { return await next; }
 finally { if (watchUpdates.get(key) === next) watchUpdates.delete(key); }
}
async function clearWatch(api,key,event) {
 return updateWatch(key,async()=>{
  const latest=(await api.storage.session.get(key))[key];
  if(latest?.event_id!==event)return;
  await api.alarms.clear(key);await api.storage.session.remove(key);
 });
}
async function note(api,host,watch,code){
 try{const {request_id,tab_id,window_id,session_id,event_id}=watch;await api.runtime.sendNativeMessage(host,{operation:'home_verification_diagnostic',request_id,tab_id,window_id,session_id,event_id,code});}catch(_){}
}
async function startWatch(api,host,binding,rearm=false,expectedEvent){
 const {request_id,tab_id,window_id,session_id}=binding||{};
 if(typeof request_id!=='string'||!request_id||!Number.isSafeInteger(tab_id)||tab_id<1||!Number.isSafeInteger(window_id)||window_id<1||!/^[a-f0-9]{32}$/.test(session_id||''))return false;
 const info=await api.runtime.sendNativeMessage(host,{operation:rearm?'home_verification_rearm_gallery':'home_verification_info',request_id,tab_id,window_id,session_id});
 if((expectedEvent!==undefined && info?.event_id!==expectedEvent)||info?.ok!==true||!Number.isSafeInteger(info.event_id)||info.event_id<1||!['search','detail','gallery'].includes(info.stage)||info.expected?.platform!=='shein-us'||typeof (info.stage==='search'?info.expected.query:info.expected.product_id)!=='string')return false;
 const key=SHEIN_VERIFY_PREFIX+request_id,watch={...binding,event_id:info.event_id,stage:info.stage,expected:info.expected,expires:Date.now()+86400000};return updateWatch(key,async()=>{
  const latest=(await api.storage.session.get(key))[key];
  if(latest && latest.event_id>watch.event_id)return false;
  await api.storage.session.set({[key]:watch});await api.alarms.create(key,{periodInMinutes:0.5});
  await note(api,host,watch,'watch_started');return true;
 });
}
async function checkWatch(api,host,request){
 const key=SHEIN_VERIFY_PREFIX+request;
 if(checksInProgress.has(key))return false;
 checksInProgress.add(key);
 try{
  const watch=(await api.storage.session.get(key))[key];
  if(!watch||watch.request_id!==request||Date.now()>=watch.expires){if(watch)await note(api,host,watch,'watch_expired');await clearWatch(api,key,watch?.event_id);return false;}
  let tab;try{tab=await api.tabs.get(watch.tab_id);}catch(_){await note(api,host,watch,'tab_unavailable');return false;}
  if(tab?.id!==watch.tab_id||tab.windowId!==watch.window_id){await note(api,host,watch,'window_changed');return false;}
  const statusProbe={type:'SHEIN_COLLECTOR_STATUS',gallery:watch.stage==='gallery'};
  let status;try{status=await api.tabs.sendMessage(watch.tab_id,statusProbe);}catch(_){await note(api,host,watch,'receiver_unavailable');return false;}
  if(!status){await note(api,host,watch,'receiver_unavailable');return false;}
  if(status.error){await note(api,host,watch,watch.stage==='gallery'?'gallery_still_blocked':'page_blocked');return false;}
  if(watch.stage==='gallery'){
   const {product_id,checkpoint}=watch.expected;
   if(!/^[a-f0-9]{64}$/.test(checkpoint || '')){await note(api,host,watch,'gallery_checkpoint_missing');return false;}
   const identity='shein-us:'+product_id;
   let gallery, currentStatus, currentTab;
   try {
    gallery=await api.tabs.sendMessage(watch.tab_id,{type:'COLLECTOR_VISIBLE_GALLERY',identity});
    currentStatus=await api.tabs.sendMessage(watch.tab_id,statusProbe);
    currentTab=await api.tabs.get(watch.tab_id);
   } catch (_) {await note(api,host,watch,'receiver_unavailable');return false;}
   if(currentStatus?.error){await note(api,host,watch,'gallery_still_blocked');return false;}
   if(!currentStatus || currentTab?.id!==watch.tab_id || currentTab.windowId!==watch.window_id ||
      !status.page_url || tab.url!==status.page_url || currentTab.url!==status.page_url ||
      [tab,currentTab].some(t=>t.pendingUrl && t.pendingUrl!==t.url) ||
      currentStatus.page_url!==status.page_url){await note(api,host,watch,'page_changed');return false;}
   const image=Array.isArray(gallery?.rows) && gallery.rows.find(row=>Number.isSafeInteger(row.width) &&
      Number.isSafeInteger(row.height) && row.width>0 && row.height>0);
   if(gallery?.error || gallery?.identity!==identity || gallery.page_url!==status.page_url ||
      gallery.sourceArea!=='viewer' || !image){await note(api,host,watch,'gallery_not_readable');return false;}
   const {request_id,tab_id,window_id,session_id}=watch;
   const result=await api.runtime.sendNativeMessage(host,{operation:'home_verification_observed',request_id,tab_id,window_id,
    session_id,event_id:watch.event_id,page:{url:gallery.page_url,product_id,blocked:false,
      gallery:{version:1,checkpoint,area:'viewer',width:image.width,height:image.height}}});
   if(result?.ok!==true)return false;
   await clearWatch(api,key,watch.event_id);
   return true;
  }
  async function sameUnblockedPage() {
    const latest = await api.tabs.get(watch.tab_id);
    if (!status.page_url || tab.url!==status.page_url || latest.id!==watch.tab_id ||
        latest.windowId!==watch.window_id || latest.url!==tab.url || latest.pendingUrl) return false;
    const current = await api.tabs.sendMessage(watch.tab_id,statusProbe);
    return current?.page_url===tab.url && !current.error;
  }
  if(watch.stage==='search'){
   let result;try{result=await api.tabs.sendMessage(watch.tab_id,{type:'SHEIN_COLLECTOR_EXTRACT_HOME_SEARCH',query:watch.expected.query,prior:[],limit:30});}catch(_){await note(api,host,watch,'receiver_unavailable');return false;}
   if(result?.error||!Array.isArray(result?.observations)||(!result.observations.length && result.no_results!==true)||typeof result.search_query!=='string'){await note(api,host,watch,'page_unreadable');return false;}
   if(result.search_query.trim().toLowerCase()!==watch.expected.query.trim().toLowerCase()||result.page_url!==status.page_url || !await sameUnblockedPage()){await note(api,host,watch,'page_changed');return false;}
   await note(api,host,watch,'page_cleared');
   const {request_id,tab_id,window_id,session_id}=watch;
   const receipt=await api.runtime.sendNativeMessage(host,{operation:'home_verification_observed',request_id,tab_id,window_id,session_id,event_id:watch.event_id,page:{url:result.page_url,query:result.search_query,blocked:false}});
   if(receipt?.ok!==true)return false;await clearWatch(api,key,watch.event_id);return true;
  }
  let observed;try{observed=await api.tabs.sendMessage(watch.tab_id,{type:'SHEIN_COLLECTOR_EXTRACT_DETAIL',identity:'shein-us:'+watch.expected.product_id});}catch(_){await note(api,host,watch,'receiver_unavailable');return false;}
  if(observed?.blocked){await note(api,host,watch,'page_blocked');return false;}
  if(typeof observed?.product_id==='string' && observed.product_id!==watch.expected.product_id){await note(api,host,watch,'page_changed');return false;}
  if(observed?.identity_matches!==true||observed.product_id!==watch.expected.product_id||!observed.title||!Array.isArray(observed.visual_bbox)||!(observed.visual_bbox[2]>0 && observed.visual_bbox[3]>0)||observed.page_url!==status.page_url||!await sameUnblockedPage()){await note(api,host,watch,'page_unreadable');return false;}
  await note(api,host,watch,'page_cleared');
  const {request_id,tab_id,window_id,session_id}=watch;
  const result=await api.runtime.sendNativeMessage(host,{operation:'home_verification_observed',request_id,tab_id,window_id,session_id,event_id:watch.event_id,page:{url:observed.page_url,product_id:observed.product_id,blocked:false}});
  if(result?.ok!==true)return false;await clearWatch(api,key,watch.event_id);return true;
 }catch(_){return false;}
 finally {checksInProgress.delete(key);}
}
globalThis.SheinVerificationWatcher={startWatch,checkWatch,note,SHEIN_VERIFY_PREFIX};
if(typeof module!=='undefined')module.exports={startWatch,checkWatch,note,SHEIN_VERIFY_PREFIX};
