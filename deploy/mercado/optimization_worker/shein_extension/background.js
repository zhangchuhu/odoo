'use strict';
importScripts('gallery_capture.js', 'native_guard.js', 'collector_popup.js');
importScripts('auto_peer_bootstrap.js');
importScripts('verification_watcher.js');
chrome.runtime.onMessage.addListener(NativeGuard.onMessage);
// Observe native UI-created tabs. This cannot distinguish the user from CUA;
// the broker must reject ambiguous candidates and fence the original lease.
const HOST='local.odoo.collector_binding';
const openCollectorPopup = CollectorPopup.opener(chrome, HOST, sessionId);
let sessionPromise;
function sessionId(){
 if (!sessionPromise) sessionPromise=(async()=>{
  const data=await chrome.storage.session.get('collector_session_id');
  if (typeof data.collector_session_id==='string' && /^[a-f0-9]{32}$/.test(data.collector_session_id)) return data.collector_session_id;
  const value=[...crypto.getRandomValues(new Uint8Array(16))].map(x=>x.toString(16).padStart(2,'0')).join('');
  await chrome.storage.session.set({collector_session_id:value});return value;
 })().catch(error=>{sessionPromise=null;throw error;});
 return sessionPromise;
}
chrome.runtime.onMessageExternal.addListener((message,sender,respond)=>{
 if(message?.type!=='auto_task_collector')return false;
 AutoPeerBootstrap.accept(chrome,HOST,message,sender,openCollectorPopup,sessionId).then(ok=>respond({ok}),()=>respond({ok:false}));return true;
});
chrome.runtime.onMessage.addListener((message,sender,respond)=>{
 if (message?.type==='shein_verification_watch_start' && sender.id===chrome.runtime.id && sender.url?.startsWith(chrome.runtime.getURL('collector.html'))) {
  (async()=>{const session=await sessionId(),tab=await chrome.tabs.get(message.tab_id);
   if(session!==message.session_id || tab.id!==message.tab_id || tab.windowId!==message.window_id)return {ok:false};
   const binding={request_id:message.request_id,tab_id:tab.id,window_id:tab.windowId,session_id:session};
   let ok=await SheinVerificationWatcher.startWatch(chrome,HOST,binding,message.rearm===true,message.observer_event);
   if(!ok && message.rearm!==true && message.observer_event===undefined)ok=await SheinVerificationWatcher.startWatch(chrome,HOST,binding,true);
   if(ok)await SheinVerificationWatcher.checkWatch(chrome,HOST,message.request_id);
   return {ok};
  })().then(respond,()=>respond({ok:false}));return true;
 }
 if (message?.type === 'open_collector_popup' && sender.id === chrome.runtime.id
     && sender.url === chrome.runtime.getURL('collector.html')) {
  Promise.resolve().then(() => openCollectorPopup(message.tab_id))
    .then(() => respond({ok: true}), () => respond({ok: false}));
  return true;
 }
 if (message?.type!=='collector_session_id' || sender.id!==chrome.runtime.id) return false;
 sessionId().then(id=>respond({session_id:id}),()=>respond({error:'session_unavailable'}));return true;
});
if(chrome.alarms?.onAlarm)chrome.alarms.onAlarm.addListener(alarm=>{
 if(alarm.name.startsWith(SheinVerificationWatcher.SHEIN_VERIFY_PREFIX))
  SheinVerificationWatcher.checkWatch(chrome,HOST,alarm.name.slice(SheinVerificationWatcher.SHEIN_VERIFY_PREFIX.length));
});
if(chrome.tabs?.onRemoved)chrome.tabs.onRemoved.addListener(async tabId=>{
 try{
  const items=await chrome.storage.session.get(null);
  for(const [key,watch] of Object.entries(items))if(key.startsWith(SheinVerificationWatcher.SHEIN_VERIFY_PREFIX)&&watch?.tab_id===tabId)
   await SheinVerificationWatcher.note(chrome,HOST,watch,'tab_closed');
 }catch(_){}
});
chrome.tabs.onCreated.addListener(async tab=>{
 if (!Number.isSafeInteger(tab.id) || tab.id<=0 || !Number.isSafeInteger(tab.windowId) || tab.windowId<=0) return;
 try {
  const session=await sessionId(), observed_at=new Date().toISOString();
  const response=await chrome.runtime.sendNativeMessage(HOST,{operation:'watch',tab_id:tab.id,window_id:tab.windowId,session_id:session,observed_at});
  const c=response?.challenge;if (!c) return;
  await chrome.runtime.sendNativeMessage(HOST,{operation:'observe_tab',request_id:c.request_id,nonce:c.nonce,lease_epoch:c.lease_epoch,plan_digest:c.plan_digest,tab_id:tab.id,window_id:tab.windowId,session_id:session,observed_at});
 } catch (_) { /* No challenge or broker: never create a binding. */ }
});

importScripts('term_collection.js','sort_session.js','term_background.js');

importScripts('detail_link_background.js');
