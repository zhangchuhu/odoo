const {test}=require('node:test');
const assert=require('node:assert/strict');
const {binding,knownSales,shards}=require('../shein_extension/term_collection.js');
const id='a'.repeat(64);
test('term fragment binds the operation, offset, site and decoded query',()=>{
  const url='https://us.shein.com/pdsearch/red%20dress/#codex-term='+id+'~red%20dress~4';
  assert.equal(binding(url).offset,4);
  assert.equal(binding(url).query,'red dress');
  const continuation=binding(url+'~remaining=6~seen=11,22');
  assert.deepEqual([continuation.remaining,continuation.seen],[6,['11','22']]);
  assert.equal(binding(url.replace('us.shein','evil.shein')),null);
  assert.equal(binding(url.replace('/red%20dress/','/red/')),null);
});
test('only worker-compatible sales displays count',()=>{
  for(const x of ['10 sold','1.25k+ sold','+ 3,200 sold']) assert.equal(knownSales(x),true);
  for(const x of ['1.2 sold','+3+ sold','999999999999 sold',null]) assert.equal(knownSales(x),false);
});
test('full packets split at contiguous absolute indices and empty failure exports',async()=>{
  const state={id,offset:4,count:6,reason:'end'};
  const batch={observation:{},screenshot:'x'.repeat(250)};
  const packets=[];
  for await(const p of shards(state,async()=>batch,550))packets.push(p.data);
  assert.deepEqual(packets.map(p=>[p.first_batch,p.final_count,p.reason]),[[4,5,'more'],[5,6,'end']]);
  for await(const p of shards({...state,count:4,reason:'read_failure'},async()=>assert.fail()))assert.equal(p.data.batches.length,0);
});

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
function worker(db,tab,respondToTab,files){
  const vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
  let listener,activeTab=tab;
  const event={addListener(){}};
  const chrome={
    tabs:{get:async()=>tab,query:async()=>[activeTab],onUpdated:event,onActivated:event,
      sendMessage:async(_id,msg)=>respondToTab(msg),captureVisibleTab:async()=>'data:image/jpeg;base64,YQ=='},
    downloads:{download:async({filename,url})=>{files.set(filename,JSON.parse(Buffer.from(url.split(',')[1],'base64')));}},
    runtime:{id:'extension',getURL:p=>'chrome-extension://extension/'+p,onMessage:{addListener(fn){listener=fn;}}},
  };
  const context=vm.createContext({chrome,Blob,URL,TextEncoder,crypto:require('node:crypto').webcrypto,
    indexedDB:db,IDBKeyRange:{bound:(a,b)=>[a,b]},navigator:{locks:{request:(_key,fn)=>fn()}},
    setTimeout:(fn)=>setTimeout(fn,0),sessionId:async()=>'browser-session',
    FileReader:class{async readAsDataURL(blob){this.result='data:application/json;base64,'+Buffer.from(await blob.arrayBuffer()).toString('base64');this.onload();}},
  });
  for(const file of ['term_collection','term_background']){
    vm.runInContext(fs.readFileSync(path.join(__dirname,'../shein_extension',file+'.js'),'utf8'),context);
  }
  return {switchAway(){activeTab={id:99};},action(action){
    return new Promise(resolve=>listener({type:'SHEIN_TERM_ACTION',action,id,tab:tab.id},
      {id:'extension',url:chrome.runtime.getURL('popup_entry.html')},resolve));
  }};
}
test('popup closes after start, restart exports stored prefix without scrolling, receipt controls cleanup',async()=>{
  const db=databaseFixture(),files=new Map();
  const tab={id:1,windowId:2,active:true,url:'https://us.shein.com/pdsearch/dress/#codex-term='+id+'~dress~0'};
  let signal,scrolls=0;
  const waiting=new Promise(resolve=>{signal=resolve;});
  const first=worker(db,tab,msg=>{
    if(msg.type==='SHEIN_TERM_SCROLL'){scrolls++;signal();return new Promise(()=>{});}
    return {document_id:'doc',page_url:tab.url,search_query:'dress',at_end:false,
      observations:[{product_id:'1',is_ad:false,sales_text:null}]};
  },files);
  assert.equal((await first.action('start')).running,true);
  await waiting;
  assert.equal((await first.action('start')).count,1);
  assert.equal(scrolls,1);
  const second=worker(db,tab,()=>assert.fail('recovery read page'),files);
  assert.equal((await second.action('export')).reason,'read_failure');
  const saved=[...files.values()][0];
  assert.equal(saved.data.final_count,1);
  await second.action('export');
  assert.deepEqual([...files.values()],[saved]);
  tab.url=tab.url.split('#')[0]+'#codex-term-ack='+id+'~2~dress';
  assert.equal((await second.action('ack')).error,'receipt_mismatch');
  assert.equal(db.stores.batches.size,1);
  tab.url=tab.url.replace('~2~','~1~');
  assert.equal((await second.action('ack')).acknowledged,true);
  assert.equal(db.stores.batches.size,0);
});
test('switching tabs during capture pauses original operation before committing',async()=>{
  const db=databaseFixture(),files=new Map();
  const tab={id:2,windowId:3,active:true,url:'https://us.shein.com/pdsearch/dress/#codex-term='+id+'~dress~0'};
  const w=worker(db,tab,()=>{
    w.switchAway();return {document_id:'doc',page_url:tab.url,search_query:'dress',observations:[{}]};
  },files);
  await w.action('start');
  for(let i=0;i<100;i++){
    const status=await w.action('status');
    if(status.paused){assert.equal(status.paused,'window_unavailable');assert.equal(status.count,0);return;}
    await new Promise(resolve=>setTimeout(resolve,1));
  }
  assert.fail('worker did not pause');
});
test('deliberate export while blocked preserves the pause and retains cached evidence',async()=>{
  const db=databaseFixture(),files=new Map();
  const tab={id:3,windowId:3,active:true,url:'https://us.shein.com/pdsearch/dress/#codex-term='+id+'~dress~0'};
  const w=worker(db,tab,msg=>msg.type==='SHEIN_TERM_SCROLL'?{blocked:true}:
    {document_id:'doc',page_url:tab.url,search_query:'dress',observations:[{product_id:'1',is_ad:false}]},files);
  await w.action('start');
  for(let i=0;i<100;i++){
    if((await w.action('status')).paused)break;
    await new Promise(resolve=>setTimeout(resolve,1));
  }
  const state=await w.action('export');
  assert.equal((await w.action('finishSaved')).error,'term_not_recoverable_as_partial');
  assert.equal(state.paused,'verification_required');
  assert.equal(state.prefix_exported,1);
  assert.equal(state.exported,false);
  assert.equal([...files.values()][0].data.reason,'more');
  assert.equal(db.stores.batches.size,1);
});
test('small images still observe the worker maximum of 256 batches per shard',async()=>{
  const counts=[];
  for await(const p of shards({id,offset:0,count:257,reason:'target'},async()=>({screenshot:'x'})))counts.push(p.data.batches.length);
  assert.deepEqual(counts,[256,1]);
});

test('recover a known zero-batch cache only after the original tab disappeared',async()=>{
  const db=databaseFixture(),files=new Map();
  const tab={id:10,windowId:3,active:true,url:'https://us.shein.com/pdsearch/dress/#codex-term='+id+'~dress~0'};
  const w=worker(db,tab,()=>{
    w.switchAway();return {document_id:'doc',page_url:tab.url,search_query:'dress',observations:[{}]};
  },files);
  assert.equal((await w.action('finishSaved')).error,'term_not_recoverable_as_partial');
  await w.action('start');
  for(let i=0;i<100 && !(await w.action('status')).paused;i++)await new Promise(r=>setTimeout(r,1));
  const replacement=worker(db,{...tab,id:11},()=>assert.fail('unexpected capture'),files);
  const result=await replacement.action('finishSaved');
  assert.equal(result.reason,'read_failure');assert.equal(result.exported,true);
  assert.equal([...files.values()][0].data.final_count,0);
});

test('Mercado term binds a results tab and preserves MLM and MLMU exclusions',()=>{
  const api=require('../chrome_extension/term_collection.js');
  const url='https://listado.mercadolibre.com.mx/falda-roja#codex-term='+id+'~falda%20roja~0~remaining=4~seen=MLM123,MLMU456';
  assert.deepEqual(api.binding(url).seen,['MLM123','MLMU456']);
  assert.equal(api.binding(url.replace('falda-roja','vestido')),null);
  assert.equal(api.binding(url.replace('falda-roja','falda-roja_Desde_51')),null);
  assert.equal(api.binding(url.replace('falda-roja','pantalon').replace('falda%20roja','pantal%C3%B3n')).query,'pantalón');
  assert.equal(api.binding(url.replace('listado.','articulo.')),null);
  assert.equal(api.knownSales('+1000 vendidos'),true);
});
