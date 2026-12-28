'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const http=require('node:http');
const {Client}=require('@modelcontextprotocol/sdk/client/index.js');
const {StreamableHTTPClientTransport}=require('@modelcontextprotocol/sdk/client/streamableHttp.js');
const {createHttpServer}=require('../src/httpServer');
const tA='a'.repeat(40),tB='b'.repeat(40);
const unpack=result=>JSON.parse(result.content[0].text);
async function fixture(t){
 const calls=[]; let version='v1', conflict=false;
 const promotions=['discount_details','enroll'].map(action=>({
  operation_id:'promotions.'+action,domain:'promotions',exposure:'mcp',request_kind:'json',response_kind:'json',
  permission:action==='enroll'?'write':'read',input_schema:{type:'object',required:['item_id']}
 }));
 const bff=http.createServer(async(req,res)=>{let body='';for await(const c of req)body+=c;calls.push({path:req.url,auth:req.headers.authorization,body});res.setHeader('Content-Type','application/json');
  if(req.url==='/api/meli/operations'){return res.end(JSON.stringify({contract_version:version,operations:[{operation_id:'items.read',domain:'items',title:'Read item',description:'Read',permission:'read',scope:'shop',request_kind:'json',response_kind:'json',exposure:'mcp',input_schema:{type:'object',properties:{item_id:{type:'string',pattern:'^CBT[0-9]+$'}},required:['item_id'],additionalProperties:false}},{operation_id:'pictures.upload',domain:'pictures',title:'Upload',description:'Upload',permission:'write',scope:'shop',request_kind:'multipart',response_kind:'json',exposure:'mcp',input_schema:{type:'object',properties:{},additionalProperties:false}},{operation_id:'shipments.label',domain:'shipments',title:'Label',description:'Label',permission:'read',scope:'shop',request_kind:'json',response_kind:'binary',exposure:'mcp',input_schema:{type:'object',properties:{},additionalProperties:false}},...promotions]}));}
  if(req.url.startsWith('/api/meli/operations/promotions.')){
   if(conflict){res.writeHead(409);return res.end(JSON.stringify({error:conflict}));}
   return res.end(JSON.stringify({state:'unverified'}));
  }
  if(req.url==='/api/meli/operations/items.read/execute'){if(conflict){res.writeHead(409);return res.end(JSON.stringify({success:false,error:conflict===true?'Operation contract version changed':conflict}));}return res.end(JSON.stringify({owner:req.headers.authorization,version:JSON.parse(body).contract_version}));}
  if(req.url==='/api/meli/optimization/screening/1/execute')return res.end(JSON.stringify({success:true,data:{preview_id:1,job_state:'running',completed_reads:3,resume_action:'execute_same_preview'}}));
  if(req.url==='/api/meli/optimization/bestseller-import/step')return res.end(JSON.stringify({success:true,data:{job_state:'running',items:[],resume_action:'execute_same_import'}}));
  if(req.url==='/api/meli/optimization/bestseller-import/batch/26')return res.end(JSON.stringify({success:true,data:{batch_id:26,items:[{item_id:'MLM123'}]}}));
  if(req.url==='/api/meli/shops')return res.end(JSON.stringify({shops:[{id:42,name:req.headers.authorization}]}));
  if(req.url==='/api/meli/operations/pictures.upload/execute')return res.end('{"uploaded":true}');
  res.writeHead(404);res.end('{}');
 });
 await new Promise(r=>bff.listen(0,'127.0.0.1',r));
 const s=createHttpServer({erpBaseUrl:`http://127.0.0.1:${bff.address().port}`,credentials:[{mcpToken:tA,odooApiKey:'key-a'},{mcpToken:tB,odooApiKey:'key-b'}]});await new Promise(r=>s.listen(0,'127.0.0.1',r));
 const url=`http://127.0.0.1:${s.address().port}/mcp`,clients=[];
 t.after(async()=>{for(const c of clients)await c.close();await new Promise(r=>s.close(r));await new Promise(r=>bff.close(r));});
 async function connect(token){const c=new Client({name:'test',version:'1'});clients.push(c);await c.connect(new StreamableHTTPClientTransport(new URL(url),{requestInit:{headers:{Authorization:`Bearer ${token}`}}}));return c;}
 return {url,calls,connect,setVersion:v=>version=v,setConflict:v=>conflict=v};
}
test('real Streamable HTTP tools use the authorized catalog and per-user identity',async t=>{
 const f=await fixture(t),a=await f.connect(tA),b=await f.connect(tB);
 assert.equal((await a.listTools()).tools.length,12);
 const shopA=unpack(await a.callTool({name:'listing_shops',arguments:{}}));
 assert.equal(shopA.shops[0].name,'Bearer key-a');
 const list=unpack(await a.callTool({name:'listing_list_operations',arguments:{}}));assert.equal(list.operations[0].operation_id,'items.read');
 const invoke=c=>c.callTool({name:'listing_call',arguments:{operation:'items.read',shop_id:1,arguments:{item_id:'CBT123'}}});
 const [ra,rb]=await Promise.all([invoke(a),invoke(b)]);assert.equal(unpack(ra).owner,'Bearer key-a');assert.equal(unpack(rb).owner,'Bearer key-b');
 assert.equal(f.calls.filter(x=>x.path.endsWith('/execute')).length,2);
 f.setVersion('v2');assert.equal(unpack(await invoke(a)).version,'v2');
});

test('promotion tools bind the shop, require an exact ticket and never replay',async t=>{
 const f=await fixture(t),client=await f.connect(tA);
 const args={item_id:'MLM4523245572',max_discount_pct:10,inclusive:true};
 const invoke=(name,params)=>client.callTool({name,arguments:{shop_id:1584,...params}});
 await invoke('promotion_discount_preview',args);
 assert.equal(f.calls.at(-1).path,'/api/meli/operations/promotions.discount_details/execute');
 assert.deepEqual(JSON.parse(f.calls.at(-1).body),{contract_version:'v1',shop_id:1584,arguments:args});
 const enrollment={...args,promotion_id:'P-MLM123',expires_at:1800000000,signature:'c'.repeat(64)};
 for(const invalid of [{enrollment},{enrollment,confirm:false},{enrollment:{...enrollment,price:10},confirm:true}]){
  assert.equal((await invoke('promotion_enroll',invalid)).isError,true);
 }
 assert.equal(f.calls.filter(r=>r.path.endsWith('/execute')).length,1);
 const result=await invoke('promotion_enroll',{enrollment,confirm:true});
 assert.equal(unpack(result).state,'unverified');
 assert.equal(f.calls.at(-1).path,'/api/meli/operations/promotions.enroll/execute');
 assert.equal(f.calls.at(-1).auth,'Bearer key-a');
 assert.deepEqual(JSON.parse(f.calls.at(-1).body).arguments,{...enrollment,confirm:true});
 f.setConflict('Promotion preview expired or changed');
 assert.equal(unpack(await invoke('promotion_enroll',{enrollment,confirm:true})).code,'PROMOTION_CHANGED');
 assert.equal(f.calls.filter(r=>r.path.endsWith('/execute')).length,3);
});

test('batch import tool forwards one idempotent step with authorized identity',async t=>{
 const f=await fixture(t),c=await f.connect(tA);
 const args={batch_id:26,request_key:'batch-26-v1',config:{platform:'mercado-libre-mx',result_limit:5,min_sold:100,min_reviews:0,min_rating:0},retry_failed:true};
 const r=await c.callTool({name:'optimization_bestseller_import',arguments:args});
 assert.equal(unpack(r).data.job_state,'running');
 const call=f.calls.at(-1);assert.equal(call.path,'/api/meli/optimization/bestseller-import/step');assert.equal(call.auth,'Bearer key-a');assert.deepEqual(JSON.parse(call.body),args);
});
test('batch details use scoped BFF identity',async t=>{
 const f=await fixture(t),c=await f.connect(tA);
 const r=await c.callTool({name:'optimization_bestseller_batch',arguments:{batch_id:26}});
 assert.equal(unpack(r).data.items[0].item_id,'MLM123');assert.equal(f.calls.at(-1).auth,'Bearer key-a');
});
test('contract conflict is reported without replaying an operation',async t=>{
 const f=await fixture(t),c=await f.connect(tA);f.setConflict(true);
 const result=await c.callTool({name:'listing_call',arguments:{operation:'items.read',shop_id:1,arguments:{item_id:'CBT123'}}});
 assert.equal(result.isError,true);assert.equal(unpack(result).code,'CONTRACT_CHANGED');
 assert.equal(f.calls.filter(x=>x.path.endsWith('/execute')).length,1);
});
test('shop authorization conflict is not a contract change',async t=>{
 const f=await fixture(t),c=await f.connect(tA);f.setConflict('Shop authorization unavailable; retry or authorize the shop');
 const result=await c.callTool({name:'listing_call',arguments:{operation:'items.read',shop_id:1,arguments:{item_id:'CBT123'}}});
 assert.equal(result.isError,true);assert.equal(unpack(result).code,'SHOP_AUTHORIZATION_UNAVAILABLE');
});
test('files are bounded and malformed data or binary downloads never reach execute',async t=>{
 const f=await fixture(t),c=await f.connect(tA);
 const call=(operation,file)=>c.callTool({name:'listing_call',arguments:{operation,shop_id:1,arguments:{},...(file?{file}:{})}});
 assert.equal((await call('pictures.upload',{filename:'../bad.jpg',mime_type:'image/jpeg',base64:'YWJj'})).isError,true);
 assert.equal((await call('pictures.upload',{filename:'good.jpg',mime_type:'image/jpeg',base64:'!!!'})).isError,true);
 assert.equal((await call('shipments.label')).isError,true);
 assert.equal(f.calls.some(x=>x.path.endsWith('/execute')),false);
 assert.equal(unpack(await call('pictures.upload',{filename:'good.jpg',mime_type:'image/jpeg',base64:'YWJj'})).uploaded,true);
 const body=f.calls.find(x=>x.path.endsWith('/execute')).body;
 assert.match(body,/name="request"/);assert.match(body,/filename="good.jpg"/);assert.match(body,/"shop_id":1/);
});
test('reject untrusted hosts, origins, credentials, paths and invalid operation parameters',async t=>{
 const f=await fixture(t);assert.equal((await fetch(f.url,{method:'POST'})).status,401);assert.equal((await fetch(f.url,{headers:{Authorization:`Bearer ${tA}`,Origin:'https://evil.test'}})).status,403);
 const c=await f.connect(tA);const before=f.calls.length;
 const bad=await c.callTool({name:'listing_call',arguments:{operation:'items.read',shop_id:1,arguments:{item_id:'../bad'}}});assert.equal(bad.isError,true);assert.equal(f.calls.slice(before).some(x=>x.path.endsWith('/execute')),false);
 const unknown=await c.callTool({name:'listing_call',arguments:{operation:'../admin',shop_id:1,arguments:{}}});assert.equal(unknown.isError,true);
});

test('screening tools expose structured preview then execute without confirmation',async t=>{
 const f=await fixture(t),c=await f.connect(tA);
 const tools=(await c.listTools()).tools.map(t=>t.name);
 for(const name of ['optimization_screen_preview','optimization_screen_execute','optimization_screen_history'])assert.ok(tools.includes(name),name);
 await c.callTool({name:'optimization_screen_preview',arguments:{shop_id:42,request_key:'stable',criteria:{site_id:'MLM',timezone:'America/Mexico_City',start:'2026-11-01T00:00:00-06:00',end:'2026-11-08T00:00:00-06:00',sales_max:2,stock_min:10,sales_policy:'paid_gross_units',require_all_skus_in_stock:true}}});
 assert.equal(f.calls.at(-1).path,'/api/meli/optimization/screening/preview');
 assert.equal(JSON.parse(f.calls.at(-1).body).criteria.require_all_skus_in_stock,true);
 assert.equal(f.calls.at(-1).auth,'Bearer key-a');
 const inventory={site_id:'MLM',timezone:'America/Mexico_City',stock_min:51};
 await c.callTool({name:'optimization_screen_preview',arguments:{shop_id:42,request_key:'stock-only',criteria:inventory}});
 assert.deepEqual(JSON.parse(f.calls.at(-1).body).criteria,inventory);
 const before=f.calls.length;
 const invalid=await c.callTool({name:'optimization_screen_preview',arguments:{shop_id:42,request_key:'partial-sales',criteria:{...inventory,sales_max:0}}});
 assert.equal(invalid.isError,true);
 assert.equal(f.calls.length,before);
 const progress=await c.callTool({name:'optimization_screen_execute',arguments:{preview_id:1,digest:'abc'}});
 assert.equal(unpack(progress).data.job_state,'running');
 assert.equal(unpack(progress).data.resume_action,'execute_same_preview');
 assert.equal(f.calls.at(-1).path,'/api/meli/optimization/screening/1/execute');
});

test('local preview uses order counts and cannot override seller, route or token',async t=>{
 const f=await fixture(t),c=await f.connect(tA);
 const preview=criteria=>c.callTool({name:'optimization_screen_preview',arguments:{shop_id:42,request_key:'mx',criteria}});
 const local={site_id:'MLM',stock_min:16,orders_max:4};
 await preview(local);
 assert.deepEqual(JSON.parse(f.calls.at(-1).body).criteria,local);
 const before=f.calls.length;
 for(const invalid of [{sales_max:4},{seller_id:'123'},{route:'global'},{token:'fake'},{path:'/users/me'},
                       {site_id:'MLB'},{orders_max:-1},{orders_max:2.5}]) {
   assert.equal((await preview({...local,...invalid})).isError,true);
 }
 assert.equal(f.calls.length,before);
});
