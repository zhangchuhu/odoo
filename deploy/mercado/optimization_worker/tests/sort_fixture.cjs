const assert=require('node:assert/strict');
const id='a'.repeat(64);
// Exercise the service worker listener with a shared durable store and fresh
// globals for each simulated Chrome service-worker lifetime.
function databaseFixture(){
  const stores={};
  const db={
    createObjectStore(name){stores[name]=new Map();},
    transaction(){
      const tx={objectStore(name){
        const store=stores[name];
        const write=()=>queueMicrotask(()=>tx.oncomplete?.());
        return {
          get(key){
            const req={result:structuredClone(store.get(JSON.stringify(key)))};
            queueMicrotask(()=>req.onsuccess());return req;
          },
          put(value,key){store.set(JSON.stringify(key),structuredClone(value));write();},
          add(value,key){assert.ok(!store.has(JSON.stringify(key)));this.put(value,key);},
          delete(range){
            for(const key of store.keys())if(JSON.parse(key)[0]===range[0][0])store.delete(key);
            write();
          },
        };
      }};return tx;
    },
  };
  return {stores,open(){
    const req={result:db};queueMicrotask(()=>{
      if(!stores.terms)req.onupgradeneeded();
      req.onsuccess();
    });return req;
  }};
}
function worker(db,tab,respondToTab,files,platform="SHEIN"){
  const vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
  let listener,activeTab=tab,queue=Promise.resolve();
  const event={addListener(){}};
  const chrome={
    windows:{get:async id=>({id,type:'normal',focused:true}),getLastFocused:async()=>({id:tab.windowId,focused:true,type:'normal'}),
      WINDOW_ID_NONE:-1,onFocusChanged:{addListener(fn){this.fire=fn;}}},
    storage:{session:{get:async()=>({})},local:{get:async()=>({})}},
    tabs:{get:async()=>tab,query:async()=>[activeTab],onUpdated:event,onActivated:event,
      sendMessage:async(_id,msg)=>respondToTab(msg),captureVisibleTab:async()=>'data:image/jpeg;base64,YQ=='},
    downloads:{download:async({filename,url})=>{files.set(filename,JSON.parse(Buffer.from(url.split(',')[1],'base64')));}},
    runtime:{id:'extension',getManifest:()=>({version:'0.5.5'}),getURL:p=>'chrome-extension://extension/'+p,onMessage:{addListener(fn){listener=fn;}}},
  };
  const context=vm.createContext({chrome,Blob,atob,URL,TextEncoder,crypto:require('node:crypto').webcrypto,
    indexedDB:db,IDBKeyRange:{bound:(a,b)=>[a,b]},navigator:{locks:{request:(_key,fn)=>queue=queue.then(fn,fn)}},
    setTimeout:(fn)=>setTimeout(fn,0),sessionId:async()=>'browser-session',
    FileReader:class{async readAsDataURL(blob){this.result='data:application/json;base64,'+Buffer.from(await blob.arrayBuffer()).toString('base64');this.onload();}},
  });
  for(const file of ['term_collection',...(platform==='SHEIN'?['sort_session']:[]),'term_background']){
    vm.runInContext(fs.readFileSync(path.join(__dirname,(platform==='SHEIN'?'../shein_extension':'../chrome_extension'),file+'.js'),'utf8'),context);
  }
  return {chrome,probe(target,session){
    return new Promise(resolve=>{
      const sender={id:'extension',url:chrome.runtime.getURL('collector.html')+'?tab='+target+'&popup_session='+session};
      if(!listener({type:'SHEIN_SORT_PROBE'},sender,resolve))resolve(null);
    });
  },switchAway(){activeTab={id:99};},action(action,extra={}){
    return new Promise(resolve=>listener({type:platform+'_TERM_ACTION',action,id,tab:tab.id,mode:'marker-sort-v1',...extra},
      {id:'extension',url:chrome.runtime.getURL('popup_entry.html')},resolve));
  }};
}

function fixture(){
  const db=databaseFixture(),files=new Map(),nativeCalls=[];
  const tab={id:1,windowId:2,active:true,url:'https://us.shein.com/pdsearch/dress/#codex-term='+id+'~dress~0~homepage~sort=popular'};
  const cap={mode:'marker-sort-v1',document_id:'doc',selected:'popular'};
  let moves=0;
  const respond=m=>{
    if(m.type==='SHEIN_SORT_CAPABILITIES')return cap;
    if(m.type==='SHEIN_SORT_CONFIRM')return {sort_code:cap.selected,sort_label:'Most Popular',
      query:'dress',page:1,round_id:id,refresh:'initial'};
    if(m.type==='SHEIN_TERM_SCROLL'){moves++;return {ok:true};}
    return {document_id:cap.document_id,page_url:tab.url,search_query:'dress',next_y:800,
      checkpoint:{scroll_y:0,step:800},at_end:true,observations:[{product_id:'1',bbox:[0,0,10,10],is_ad:false,sales_text:'600 sold'}]};
  };
  const w=worker(db,tab,respond,files);
  w.chrome.runtime.sendNativeMessage=async(...args)=>{nativeCalls.push(args);throw Error('unexpected native call');};
  return {db,tab,cap,files,nativeCalls,...w,beginCount:()=>moves,restart:()=>worker(db,tab,respond,files),
    async finish(){
      for(let i=0;i<100;i++){
        const result=await w.action('status');
        if(!result.running&&result.exported)return result;
        await new Promise(resolve=>setTimeout(resolve,3));
      }
      throw Error('missing export');
    }};
}
module.exports={databaseFixture,worker,id,fixture};
