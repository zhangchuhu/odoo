'use strict';
(() => {
  async function consume(api,tabId,expected=null) {
    if (!Number.isSafeInteger(tabId) || tabId<=0) return null;
    const key='auto-connect:'+tabId, saved=await api.storage.session.get(key), request=saved[key];
    if (typeof request!=='string' || !/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(request) || (expected && request!==expected)) return null;
    await api.storage.session.remove(key);return request;
  }
  globalThis.AutoCollectorConnect={consume};
  if(typeof module!=='undefined')module.exports={consume};
})();
