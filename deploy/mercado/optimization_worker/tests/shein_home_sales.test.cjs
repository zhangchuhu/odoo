const test = require('node:test');
const assert = require('node:assert/strict');
const {cardSales, productReviews, productRating, productPrice, noSearchResults} = require('../shein_extension/home_sales.js');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

test('uses only unambiguous visible sales labels inside a product card', () => {
  const card = {querySelectorAll: () => [{textContent:'100+ sold',visible:true},{textContent:'999+ sold',visible:false}]};
  assert.equal(cardSales(card, node=>node.visible), '100+ sold');
  const ambiguous = {querySelectorAll: () => [{textContent:'100+ sold',visible:true},{textContent:'200+ sold',visible:true}]};
  assert.equal(cardSales(ambiguous, node=>node.visible), null);
  assert.equal(cardSales({querySelectorAll:()=>[]}, node=>node.visible), null);
  assert.equal(cardSales({querySelectorAll:()=>[{textContent:'100+ sold',visible:true},{textContent:'unknown',visible:true}]}, node=>node.visible), null);
  assert.equal(cardSales({querySelectorAll:()=>[{textContent:'+100+ sold',visible:true}]}, node=>node.visible), null);
});

test('only the product header provides review count, not recommendation cards', () => {
  const product = {innerText:'(51 Reviews)', visible:true};
  const doc = {querySelectorAll:s => s === '.product-intro__head-reviews-text' ? [product] : [{innerText:'999 Reviews',visible:true}]};
  assert.equal(productReviews(doc, node=>node.visible), '51');
  assert.equal(productReviews({querySelectorAll:()=>[]}, node=>node.visible), null);
  assert.equal(productReviews({querySelectorAll:()=>[{innerText:'(51 Reviews)',visible:true},{innerText:'(52 Reviews)',visible:true}]}, node=>node.visible), null);
});

test('product rating is optional and read from the visible product header', () => {
  const doc = {querySelectorAll:()=>[{visible:true,getAttribute:()=> 'Average Rating 5.00 12 Reviews'}]};
  assert.equal(productRating(doc, node=>node.visible), '5.00');
  assert.equal(productRating({querySelectorAll:()=>[]}, node=>node.visible), null);
  assert.equal(productRating({querySelectorAll:()=>[{visible:true,getAttribute:()=> 'Average Rating 9.00'}]}, node=>node.visible), null);
});

test('current product price excludes coupons, ranges, and other products', () => {
  const doc = {querySelectorAll:s=>s==='#productMainPriceId' ? [{innerText:'$55.28',visible:true}] : []};
  assert.deepEqual(productPrice(doc, node=>node.visible), {amount:'55.28',currency:'USD',source:'product_detail'});
  assert.equal(productPrice({querySelectorAll:()=>[{innerText:'$55.28 - $99.00',visible:true}]},node=>node.visible),null);
  assert.equal(productPrice({querySelectorAll:()=>[]},node=>node.visible),null);
});

test('homepage card extraction adds scoped sales without changing the legacy contract', () => {
  let listener;
  const rect = {left:0, top:0, right:100, bottom:100, width:100, height:100};
  const elem = {getBoundingClientRect:()=>rect, getAttribute:()=>null};
  const link = {...elem, href:'https://us.shein.com/example-p-123.html', innerText:'Dress'};
  const img = {...elem, src:'https://img.example/test.jpg'};
  const badge = {...elem, textContent:'500+ sold'};
  const parent={matches:s=>s==='.product-list',closest:s=>s==='.product-list-v2__section'?{}:null};
  const card = {...elem, parentElement:parent, matches:s=>s==='.bs-product-card.product-list__item', querySelectorAll(selector) {
    if (selector.includes('a[href')) return [link];
    if (selector==='img') return [img];
    if (selector==='.bs-product-card__sales-label') return [badge];
    return [];
  }};
  const context = {URL, innerWidth:100, innerHeight:100, devicePixelRatio:1,
    getComputedStyle:()=>({display:'block', visibility:'visible', opacity:1}),
    location:{href:'https://us.shein.com/pdsearch/dress/'},
    document:{querySelectorAll:s=>s.startsWith('[role="dialog"]')?[]:[card]},
    SheinVisibleSearch:{visibleSearch:()=> 'dress'},
    chrome:{runtime:{onMessage:{addListener:fn=>listener=fn}}}};
  vm.createContext(context);
  for (const f of ['home_sales.js','content.js']) vm.runInContext(fs.readFileSync(path.join(__dirname,'../shein_extension',f),'utf8'),context);
  function read(type) {let result;listener({type,query:'dress',limit:30},null,x=>result=x);return result;}
  assert.equal(read('SHEIN_COLLECTOR_EXTRACT_HOME_SEARCH').observations[0].sales_text,'500+ sold');
  const offscreenHeading={getBoundingClientRect:()=>({...rect,top:-200,bottom:-100})};
  context.SheinVisibleSearch.visibleSearch=(_doc,rendered)=>rendered(offscreenHeading)?'dress':null;
  assert.equal(read('SHEIN_COLLECTOR_EXTRACT_HOME_SEARCH').search_query,'dress');
  assert.equal('sales_text' in read('SHEIN_COLLECTOR_EXTRACT_SEARCH').observations[0],false);
  badge.getBoundingClientRect=()=>({...rect,top:150,bottom:200});
  assert.equal(read('SHEIN_COLLECTOR_EXTRACT_HOME_SEARCH').observations.length,0);
  badge.getBoundingClientRect=()=>rect;card.parentElement={matches:()=>false,closest:()=>null};
  assert.equal(read('SHEIN_COLLECTOR_EXTRACT_HOME_SEARCH').observations.length,0);
});

test('homepage collector scrolls to end and never asks for a later page', async () => {
  const {collectHome} = require('../shein_extension/home_collector.js');
  const messages=[],saved=[];
  const card={product_id:'123',sales_text:'500+ sold'};
  const result=await collectHome({query:'dress',queryIndex:0,prior:[],nextBatch:0,
    send:async msg=>{messages.push(msg.type);if(msg.type==='SHEIN_COLLECTOR_EXTRACT_HOME_SEARCH')return {page_url:'https://us.shein.com/pdsearch/dress/',search_query:'dress',observations:[card]};return {at_end:true};},
    save:async (...args)=>{saved.push(args);return true;},finish:async()=>true,delay:async()=>{}});
  assert.equal(result.cards.length,1);assert.equal(saved.length,1);
  assert.equal(messages.includes('SHEIN_COLLECTOR_NEXT_PAGE'),false);
  assert.equal(messages.filter(x=>x==='SHEIN_COLLECTOR_SCROLL').length,4);
});

test('an explicit no-results message prevents collecting recommended products', async () => {
  const node={innerText:"We couldn't find any results for blue unicorn but these other products might interest you:"};
  const doc={querySelectorAll:s=>s==='.product-list-v2__hypernym-hint-old'?[node]:[]};
  assert.equal(noSearchResults(doc,()=>true,'blue unicorn'),true);
  assert.equal(noSearchResults(doc,()=>true,'different query'),false);
  const {collectHome}=require('../shein_extension/home_collector.js');let finish;
  const result=await collectHome({query:'blue unicorn',queryIndex:0,prior:[],nextBatch:0,
    send:async()=>({page_url:'https://us.shein.com/pdsearch/blue-unicorn/',search_query:'blue unicorn',observations:[],no_results:true}),
    save:async()=>{throw Error('must not save recommendations')},finish:async(...args)=>{finish=args;return true},delay:async()=>{}});
  assert.equal(result.cards.length,0);assert.equal(finish[2],true);
});

test('home detail keeps reviews and price without inventing detail sales', () => {
  const context={URL,__SHEIN_COLLECTOR_TEST__:{}};vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../shein_extension/collector.js'),'utf8'),context);
  const visible={identity:'shein-us:123',identity_matches:true,product_id:'123',title:'Dress',page_url:'https://us.shein.com/x-p-123.html',reviews_display:'21',rating_display:'4.9',price_observation:{amount:'10.00',currency:'USD',source:'product_detail'}};
  const detail=context.__SHEIN_COLLECTOR_TEST__.homeDetailOutcome('shein-us:123',visible);
  assert.equal(detail.sold_display,null);assert.equal(detail.reviews_display,'21');assert.equal(detail.price_observation.amount,'10.00');
  assert.throws(()=>context.__SHEIN_COLLECTOR_TEST__.homeDetailOutcome('shein-us:999',visible));
});

test('visual photo is bound to the visible SHEIN gallery and must remain unchanged', async () => {
  const {readCandidatePhoto}=require('../shein_extension/gallery_capture.js');
  let source='https://img.sheincdn.com/a.jpg';const url='https://us.shein.com/x-p-123.html';
  const api={tabs:{get:async()=>({id:1,windowId:2,active:false,url}),query:async()=>assert.fail('must read the bound background tab'),
    sendMessage:async()=>({identity:'shein-us:123',page_url:url,variation:[],rows:[{url:source}]})}};
  const photo=await readCandidatePhoto(api,{tab_id:1,window_id:2},'shein-us:123');
  assert.equal(photo.source,source);await photo.recheck();
  source='https://img.sheincdn.com/b.jpg';await assert.rejects(photo.recheck());
});

test('a confirmed visual photo receipt can be resumed without downloading again', async () => {
  const {downloadVisualCandidatePhoto}=require('../shein_extension/gallery_download.js');
  const token='a'.repeat(32),request='01234567-89ab-4cde-8fab-0123456789ab',source='https://img.sheincdn.com/a.jpg';
  const receipt={ok:true,source,receipt:token,token,confirmed:true,filename:`Odoo-Research/${request}/1/${token}.jpg`};
  const result=await downloadVisualCandidatePhoto({api:{},requestId:request,observation:{source},checkpoint:async()=>receipt,recheck:async()=>{}});
  assert.equal(result,receipt);
});

test('confirmed visual photo from a previous lease can be reused without downloading', async () => {
  const {downloadVisualCandidatePhoto}=require('../shein_extension/gallery_download.js');
  const token='a'.repeat(32),old='37aaa33c-cc79-4c56-be71-fb642fd4a37b',current='b4f76f03-a6f9-4253-a4d8-804ac888c04b',source='https://img.sheincdn.com/a.jpg';
  const receipt={ok:true,source,receipt:token,token,confirmed:true,filename:`Odoo-Research/${old}/5/${token}.webp`};
  assert.equal(await downloadVisualCandidatePhoto({api:{},requestId:current,observation:{source},checkpoint:async()=>receipt,recheck:async()=>{}}),receipt);
  await assert.rejects(downloadVisualCandidatePhoto({api:{},requestId:current,observation:{source},checkpoint:async()=>({...receipt,confirmed:false}),recheck:async()=>{}}),/visual_photo_slot_invalid/);
});

test('SHEIN current product gallery supports the observed main-picture layout', () => {
  const {readVisibleGallery}=require('../shein_extension/gallery_visible.js');
  const img={complete:true,naturalWidth:900,naturalHeight:1200,currentSrc:'https://img.ltwebstatic.com/a.jpg',closest:()=>null,getBoundingClientRect:()=>({width:300,height:400})};
  const gallery={contains:()=>false,querySelectorAll:s=>s==='img'?[img]:[]};
  const doc={querySelectorAll:s=>s.includes('.main-picture')?[gallery]:[]};
  assert.equal(readVisibleGallery('shein-us',doc,()=>true).rows[0].url,img.currentSrc);
});

test('SHEIN carousel ignores neighboring slides and video posters', () => {
  const {readVisibleGallery}=require('../shein_extension/gallery_visible.js');
  const swiper={getBoundingClientRect:()=>({left:100,top:0,width:600,height:800})};
  const make=(name,left,video=false)=>({complete:true,naturalWidth:900,naturalHeight:1200,currentSrc:`https://img.ltwebstatic.com/${name}.jpg`,
    getBoundingClientRect:()=>({left,top:0,width:600,height:800}),
    closest:s=>s==='.simple-swiper__container'?swiper:s==='[class*="video-player"], video'&&video?{}:null});
  const gallery={contains:()=>false,querySelectorAll:s=>s==='img'?[make('poster',100,true),make('current',100),make('next',710)]:[]};
  const doc={querySelectorAll:s=>s.includes('.main-picture')?[gallery]:[]};
  assert.deepEqual(readVisibleGallery('shein-us',doc,()=>true).rows.map(r=>r.url),['https://img.ltwebstatic.com/current.jpg']);
});

test('same card labels keep sales, review count and rating distinct',()=>{
  const {cardMetrics}=require('../shein_extension/home_sales.js');
  const extract=labels=>cardMetrics({querySelectorAll:()=>labels.map(innerText=>({innerText}))},()=>true);
  const metrics=extract(['100+ sold · Rating 4.8 · 46 reviews']);
  assert.equal(metrics.reviews_display,'46');
  assert.equal(metrics.rating_display,'4.8');
  assert.equal(extract(['100+ sold · Rating 4.8']).reviews_display,null);
  assert.equal(extract(['46 reviews','47 reviews']).reviews_display,null);
});

test('color selector needs a selected value even when size is known',()=>{
  const {sheinSelectedVariant}=require('../shein_extension/gallery_visible.js');
  const node=value=>({getAttribute:()=>null,innerText:value});
  function read(heading,selected){
    return sheinSelectedVariant({querySelectorAll:sel=>{
      if(sel.includes('color-block_active'))return selected.map(node);
      if(sel.includes('color-title') && !sel.includes(','))return [node(heading)];
      if(sel.includes('size [aria-checked'))return [node('M')];
      if(sel.includes('color-selector'))return [node('')];
      return [];
    }},()=>true);
  }
  assert.equal(read('Color',[]).unresolved,true);
  assert.equal(read('Color:',['Color']).unresolved,true);
  assert.equal(read('Color: Blue',['Red']).unresolved,true);
  assert.deepEqual(read('Color: Blue',['Blue']),{variation:['Color: Blue','Size: M'],unresolved:false});
});

test('resume a partial second query after pre-submit cards change; keep committed batch index',async()=>{
  const {collectHome}=require('../shein_extension/home_collector.js');
  const prior=Array.from({length:58},(_,i)=>({product_id:String(i)}));
  const calls=[];
  const result=await collectHome({query:'skirt',queryIndex:1,prior,nextBatch:11,
    send:async m=>m.type==='SHEIN_COLLECTOR_SCROLL'?{at_end:true}:{page_url:'search',search_query:'skirt',observations:[...prior,{product_id:'next'}]},
    save:async (q,text,i)=>{calls.push(i);if(calls.length===1)throw Error('home_cards_changed');return true;},
    finish:async()=>true,delay:async()=>{}});
  assert.deepEqual(calls,[11,11]);assert.equal(result.nextBatch,12);assert.equal(result.cards.length,59);
});
test('ambiguous native write is reported without automatic replay',async()=>{
  const {collectHome}=require('../shein_extension/home_collector.js');let calls=0;
  await assert.rejects(collectHome({query:'skirt',queryIndex:1,prior:[],nextBatch:11,
    send:async()=>({page_url:'search',search_query:'skirt',observations:[{product_id:'next'}]}),
    save:async()=>{calls++;throw Error('home_batch_submit_unknown')},finish:async()=>true,delay:async()=>{}}),/home_batch_submit_unknown/);
  assert.equal(calls,1);
});

test('a committed sales target receipt stops the first page before scrolling', async()=>{
  const {collectHome}=require('../shein_extension/home_collector.js');
  const result=await collectHome({query:'dress',queryIndex:0,prior:[],nextBatch:0,
    send:async event=>{
      assert.equal(event.type,'SHEIN_COLLECTOR_EXTRACT_HOME_SEARCH');
      return {search_query:'dress',page_url:'https://us.shein.com/pdsearch/dress/',observations:[{product_id:'30'}]};
    },
    save:async()=>({ok:true,search_complete:true,known_products:30}),
    finish:async()=>assert.fail('unexpected page end'),delay:async()=>{}});
  assert.equal(result.knownProducts,30);
  assert.equal(result.nextBatch,1);
});

test('SHEIN current color heading reads only its value, excluding adjacent Large Image action', () => {
  const {sheinSelectedVariant}=require('../shein_extension/gallery_visible.js');
  const heading={querySelector:sel=>({textContent:sel==='.title'?'Color:':'Black'})};
  const doc={querySelectorAll:sel=>sel==='.main-sales-attr__header h2.color-block'?[heading]:[]};
  assert.deepEqual(sheinSelectedVariant(doc,()=>true),{variation:['Color: Black'],unresolved:false});
});

test('review badges remain bound to the individual card in a four-card viewport',()=>{
  const {cardMetrics,cardSales}=require('../shein_extension/home_sales.js');
  const rows=[['(100+)','200+ sold'],[null,'900+ sold'],['(1000+)','600+ sold'],[null,'1.4k+ sold']];
  const records=rows.map(([review,sales])=>{
    const card={querySelectorAll:selector=>{
      const text=selector.includes('sales-label')?sales:selector.includes('review')?review:null;
      return text?[{innerText:text}]:[];
    }};
    return [cardMetrics(card,()=>true).reviews_display,cardSales(card,()=>true)];
  });
  assert.deepEqual(records,[['100+','200+ sold'],[null,'900+ sold'],['1000+','600+ sold'],[null,'1.4k+ sold']]);
});
