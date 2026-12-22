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
function worker(db,tab,respondToTab,files,platform="SHEIN"){
  const vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
  let listener,activeTab=tab;
  const event={addListener(){}};
  const chrome={
    windows:{getLastFocused:async()=>({id:tab.windowId,focused:true,type:'normal'})},
    storage:{session:{get:async()=>({})},local:{get:async()=>({})}},
    tabs:{get:async()=>tab,query:async()=>[activeTab],onUpdated:event,onActivated:event,
      sendMessage:async(_id,msg)=>respondToTab(msg),captureVisibleTab:async()=>'data:image/jpeg;base64,YQ=='},
    downloads:{download:async({filename,url})=>{files.set(filename,JSON.parse(Buffer.from(url.split(',')[1],'base64')));}},
    runtime:{id:'extension',getManifest:()=>({version:'0.5.5'}),getURL:p=>'chrome-extension://extension/'+p,onMessage:{addListener(fn){listener=fn;}}},
  };
  const context=vm.createContext({chrome,Blob,URL,TextEncoder,crypto:require('node:crypto').webcrypto,
    indexedDB:db,IDBKeyRange:{bound:(a,b)=>[a,b]},navigator:{locks:{request:(_key,fn)=>fn()}},
    setTimeout:(fn)=>setTimeout(fn,0),sessionId:async()=>'browser-session',
    FileReader:class{async readAsDataURL(blob){this.result='data:application/json;base64,'+Buffer.from(await blob.arrayBuffer()).toString('base64');this.onload();}},
  });
  for(const file of ['term_collection',...(platform==='SHEIN'?['sort_session']:[]),'term_background']){
    vm.runInContext(fs.readFileSync(path.join(__dirname,(platform==='SHEIN'?'../shein_extension':'../chrome_extension'),file+'.js'),'utf8'),context);
  }
  return {probe(target,session){
    return new Promise(resolve=>{
      const sender={id:'extension',url:chrome.runtime.getURL('collector.html')+'?tab='+target+'&popup_session='+session};
      if(!listener({type:'SHEIN_SORT_PROBE'},sender,resolve))resolve(null);
    });
  },switchAway(){activeTab={id:99};},action(action){
    return new Promise(resolve=>listener({type:platform+'_TERM_ACTION',action,id,tab:tab.id,mode:'native-sort-v5'},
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

for(const [platform,base] of [['SHEIN','https://us.shein.com/pdsearch/dress/'],['MERCADO','https://listado.mercadolibre.com.mx/dress']]){
  test(platform+' homepage command exports one viewport and waits for another command',async()=>{
    const db=databaseFixture(),files=new Map(),moves=[];
    const tab={id:1,windowId:2,active:true,url:base+'#codex-term='+id+'~dress~2~viewport=900'};
    const w=worker(db,tab,msg=>{
      if(msg.type.endsWith('SCROLL')){moves.push(msg.viewport);return {ok:true};}
      return {document_id:'doc',page_url:tab.url,search_query:'dress',at_end:false,next_y:1500,
        observations:Array.from({length:35},(_,i)=>({product_id:platform==='SHEIN'?String(i):'MLM'+i,is_ad:false,sales_text:platform==='SHEIN'?'900 sold':'+900 vendidos'}))};
    },files,platform);
    assert.equal((await w.action('status')).protocol,'homepage-batch-v1');
    await w.action('start');
    for(let i=0;i<100 && !(await w.action('status')).exported;i++)await new Promise(r=>setTimeout(r,1));
    const packet=[...files.values()][0].data;
    assert.deepEqual([packet.reason,packet.first_batch,packet.final_count],['batch_ready',2,3]);
    await w.action('start');
    assert.deepEqual(moves,[900]);
  });
}

test('clamped restoration of a lazy list never seals the homepage',async()=>{
  const db=databaseFixture(),files=new Map(),moves=[];
  const tab={id:1,windowId:2,active:true,url:'https://us.shein.com/pdsearch/dress/#codex-term='+id+'~dress~2~viewport=2400'};
  const w=worker(db,tab,msg=>{
    if(msg.type.endsWith('SCROLL')){moves.push(msg.viewport);return {ok:true};}
    return {document_id:'doc',page_url:tab.url,search_query:'dress',at_end:true,next_y:800,
      observations:[{product_id:'1',is_ad:false,sales_text:'900 sold'}]};
  },files);
  await w.action('start');
  for(let i=0;i<100 && !(await w.action('status')).exported;i++)await new Promise(r=>setTimeout(r,1));
  assert.deepEqual(moves,[2400,2400]);
  assert.equal([...files.values()][0].data.reason,'read_failure');
});

for(const platform of ['SHEIN','MERCADO'])test(platform+' full homepage continues past 30 and seals at the foot',async()=>{
  const files=new Map(),db=databaseFixture();let pos=0,anchors=0;
  const tab={id:4,windowId:2,active:true,url:(platform==='SHEIN'?'https://us.shein.com/pdsearch/dress/':'https://listado.mercadolibre.com.mx/dress')+'#codex-term='+id+'~dress~0~homepage'};
  const w=worker(db,tab,msg=>{
    if(msg.type.endsWith('_SCROLL')){
      if(msg.viewport===0){pos=0;anchors++;}else pos++;
      return {ok:true};
    }
    return {document_id:'doc',page_url:tab.url,search_query:'dress',at_end:pos===2,next_y:800*(pos+1),
      checkpoint:{scroll_y:800*pos,step:800,pagination_visible:pos===2,last_card_visible:pos===2},
      observations:pos===2&&platform==='MERCADO'?[]:Array.from({length:35},(_,i)=>({product_id:(platform==='SHEIN'?'':'MLM')+(pos*35+i+1),
      is_ad:false,sales_text:platform==='SHEIN'?'600 sold':'+600 vendidos'}))};
  },files,platform);
  assert.equal((await w.action('status')).protocol,'homepage-continuous-v1');
  await w.action('start');
  for(let i=0;i<200&&!files.size;i++)await new Promise(resolve=>setTimeout(resolve,2));
  const packet=[...files.values()][0]?.data;
  assert.equal(packet?.reason,'end');assert.equal(packet.batches.length,3);
  assert.equal(packet.batches[2].observation.end,true);assert.equal(anchors,1);
});

test('SHEIN full homepage restores the checkpoint and seals a verified anchor at the boundary',async()=>{
  const files=new Map(),db=databaseFixture(),moves=[];
  let pos=0;
  const tab={id:4,windowId:2,active:true,url:'https://us.shein.com/pdsearch/dress/#codex-term='+id+'~dress~48~viewport=1600~homepage~anchor=21,22'};
  const w=worker(db,tab,msg=>{
    if(msg.type.endsWith('_SCROLL')){pos=msg.viewport;moves.push(pos);return {ok:true};}
    return {document_id:'doc',page_url:tab.url,search_query:'dress',next_y:pos+800,
      checkpoint:{scroll_y:pos,step:800,pagination_visible:pos===800,last_card_visible:pos===800},
      at_end:pos===800, observations:(pos===800?['9','21','22']:['1','2']).map((product_id,index)=>({product_id,
        bbox:[0,index===0?0:60,10,10]}))};
  },files);
  await w.action('start');
  for(let i=0;i<200&&!files.size;i++)await new Promise(resolve=>setTimeout(resolve,2));
  assert.deepEqual(moves,[800]);
  const packet=[...files.values()][0].data;
  assert.equal(packet.reason,'end');
  assert.equal(packet.first_batch,48);
  assert.deepEqual(packet.batches[0].observation.observations,[]);
});

test('SHEIN boundary requires visible page-one pagination and the actual last grid card',()=>{
  const vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
  const box=top=>({left:0,top,right:100,bottom:top+40,width:100,height:40});
  const marker={innerText:'1',getBoundingClientRect:()=>box(460)};
  const nav={getBoundingClientRect:()=>box(460),querySelector:selector=>selector.startsWith('[aria-current')?marker:null};
  let lastTop=400, navVisible=true;
  const last={getBoundingClientRect:()=>box(lastTop),querySelectorAll:()=>[{href:'https://us.shein.com/Dress-p-22.html'}]};
  const context={URL,innerWidth:800,innerHeight:600,scrollY:1200,getComputedStyle:()=>({}),
    document:{querySelector:()=>navVisible?nav:null,querySelectorAll:()=>[last]},
    __SHEIN_COLLECTOR_TEST__:{}};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../shein_extension/content.js'),'utf8'),context);
  const checkpoint=context.__SHEIN_COLLECTOR_TEST__.homepageCheckpoint;
  const cards=[{product_id:'22'}];
  assert.equal(checkpoint(cards).pagination_visible,true);
  assert.equal(checkpoint(cards).last_card_visible,true);
  assert.equal(checkpoint([{product_id:'21'}]).last_card_visible,false);
  lastTop=800;
  assert.equal(checkpoint(cards).last_card_visible,false);
  marker.innerText='2';
  assert.equal(checkpoint(cards).pagination_visible,false);
  navVisible=false;
  assert.equal(checkpoint(cards).pagination_visible,false);
});

test('Mercado resumes from the last row after layout shifts, without returning to the top',async()=>{
  const files=new Map(),db=databaseFixture(),moves=[];
  const tab={id:4,windowId:2,active:true,url:'https://listado.mercadolibre.com.mx/dress#codex-term='+id+'~dress~10~viewport=1600~homepage~anchor=MLM21,MLMU22~at=800'};
  let pos=0;
  const w=worker(db,tab,msg=>{
    if(msg.type.endsWith('_SCROLL')){pos=msg.viewport;moves.push(pos);return {ok:true};}
    const cards=pos===400?['MLM21','MLMU22']:['MLMU30'];
    return {document_id:'doc',page_url:tab.url,search_query:'dress',next_y:pos+800,
      checkpoint:{scroll_y:pos,step:800},at_end:pos===1200,
      observations:cards.map(product_id=>({product_id,bbox:[0,0,10,10],is_ad:false,sales_text:'+600 vendidos'}))};
  },files,'MERCADO');
  await w.action('start');
  for(let i=0;i<200&&!files.size;i++)await new Promise(resolve=>setTimeout(resolve,2));
  assert.deepEqual(moves,[800,400,1200]);
  const packet=[...files.values()][0].data;
  assert.equal(packet.reason,'end');assert.equal(packet.first_batch,10);assert.equal(packet.batches.length,1);
});
test('bare start or stale sorted fragment never creates a term',async()=>{
  const db=databaseFixture(),files=new Map(),tab={id:1,windowId:2,active:true,url:'https://us.shein.com/pdsearch/dress/'};
  const w=worker(db,tab,()=>({}),files);
  assert.equal((await w.action('start')).error,'term_binding_mismatch');
  tab.url+='#codex-term='+id+'~dress~0~homepage~sort=popular';
  assert.equal((await w.action('start')).error,'sort_extension_upgrade_required');
  assert.equal(db.stores.terms?.size??0,0);assert.equal(files.size,0);
});
test('obsolete sorted marker cannot export a saved prefix',async()=>{
  const db=databaseFixture(),files=new Map(),tab={id:1,windowId:2,active:true,
    url:'https://us.shein.com/pdsearch/dress/#codex-term='+id+'~dress~1~viewport=800~homepage~anchor=12~sort=rated'};
  const w=worker(db,tab,()=>({}),files);
  Object.assign(db.stores,{terms:new Map(),batches:new Map()});
  db.stores.terms.set(JSON.stringify(id),{id,query:'dress',sort:'rated',offset:0,count:1,paused:'window_unavailable',prefix_exported:1});
  assert.equal((await w.action('status')).error,'sort_extension_upgrade_required');
  assert.equal((await w.action('start')).error,'sort_extension_upgrade_required');
  assert.equal(db.stores.terms.get(JSON.stringify(id)).offset,0);
  assert.equal(files.size,0);
});
test('obsolete sorted marker cannot resume a zero-batch pause',async()=>{
  const db=databaseFixture(),files=new Map(),tab={id:1,windowId:2,active:true,
    url:'https://us.shein.com/pdsearch/dress/#codex-term='+id+'~dress~0~homepage~sort=popular'};
  const w=worker(db,tab,()=>({}),files);
  Object.assign(db.stores,{terms:new Map(),batches:new Map()});
  db.stores.terms.set(JSON.stringify(id),{id,query:'dress',sort:'popular',offset:0,count:0,paused:'window_unavailable'});
  assert.equal((await w.action('start')).error,'sort_extension_upgrade_required');
  assert.equal(files.size,0);
});
test('dedicated collector probes its original SHEIN tab, never the popup tab',async()=>{
  const seen=[],tab={id:12,active:true,url:'https://us.shein.com/'};
  const w=worker(databaseFixture(),tab,m=>{
    seen.push(m.type);return {sort_capability:'controls-v1',document_id:'doc'};
  },new Map());
  assert.ok(!(await w.probe(12,'stale'))?.page);
  assert.equal((await w.probe(12,'browser-session'))?.page,'controls-v1');
  assert.deepEqual(seen,['SHEIN_SORT_CAPABILITIES']);
});
test('probe identifies both visual endpoints and rejects unknown page capabilities',async()=>{
  const tab={id:12,active:true,url:'https://us.shein.com/'};
  const cap={sort_capability:'controls-v1',document_id:'doc',visual_capability:'untrusted'};
  const w=worker(databaseFixture(),tab,()=>cap,new Map());
  const probe=()=>w.probe(12,'browser-session');
  assert.equal((await probe()).page_visual_capability,null);
  assert.equal((await probe()).page_mode,null);
  cap.mode='native-sort-v5';
  assert.equal((await probe()).page_mode,cap.mode);
  cap.visual_capability='visual-native-v1';
  const s=await probe();
  assert.equal(s.visual_capability,'visual-native-v1');
  assert.equal(s.page_visual_capability,'visual-native-v1');
});
test('sorted homepage validates URL and strictly bound receipt',()=>{
  const url='https://us.shein.com/pdsearch/dress/?src=normal#codex-term='+id+'~dress~0~homepage~sort=popular';
  assert.equal(binding(url).sort,'popular');
  for(const bad of ['page=2','page_num=2','page=1&page=2'])assert.equal(binding(url.replace('src=normal',bad)),null);
  for(const bad of [url.replace('us.shein','me@us.shein'),url.replace('~dress~','~coat~'),url+'#other',
    url.replace('popular','recommend'),url.replace('~dress~','~%zz~')])assert.equal(binding(bad),null);
  const ack=url.split('#')[0]+'#codex-term-ack='+id+'~5~dress';
  assert.equal(binding(ack).ack,true);
  assert.equal(binding(ack.replace('src=normal','page=2')),null);
});
