'use strict';
const assert = require('node:assert/strict');
const test = require('node:test');

test('candidate viewer returns to first item without changing the verified variant', async () => {
  const {returnToFirst} = require('../chrome_extension/gallery_capture.js');
  let position=3;
  const page=()=>({slidePosition:position,slideTotal:4,variant:'pink'});
  const result=await returnToFirst(page(),{read:async()=>page(),move:async()=>{position--},variant:p=>p.variant,sleep:async()=>{}});
  assert.equal(result.slidePosition,1);
  position=2;
  await assert.rejects(returnToFirst(page(),{read:async()=>({slidePosition:1,slideTotal:4,variant:'blue'}),move:async()=>{},variant:p=>p.variant,sleep:async()=>{}}),/规格/);
});

function signal() {
  const handlers = new Set();
  return {
    addListener: f => handlers.add(f),
    removeListener: f => handlers.delete(f),
    emit: (...args) => handlers.forEach(f => f(...args)),
    get size() { return handlers.size; },
  };
}

for (const [directory, platform, item, product, cdn] of [
  ['chrome_extension','mercado-libre-mx','MLM123','https://www.mercadolibre.com.mx/product/p/MLM123','https://http2.mlstatic.com'],
  ['shein_extension','shein-us','123','https://us.shein.com/Dress-p-123.html','https://img.sheincdn.com'],
]) {
  const {appendImage,observe,submitGallery} = require('../'+directory+'/gallery_capture.js');
  const {readVisibleGallery} = require('../'+directory+'/gallery_visible.js');
  const identity = platform+':'+item;
  const source = cdn+'/a.jpg';
  const page = {identity,page_url:product,variation:['红色'],rows:[{url:source,width:1000,height:1000}]};
  const binding = {request_id:'req',session_id:'session',tab_id:20,window_id:11};
  function setup() {
    const tabs = {
      get: async () => ({id:20,windowId:11,active:true,url:product}),
      query: async (args) => { assert.deepEqual(args,{active:true,windowId:11}); return [{id:20}]; },
      sendMessage: async (id,msg) => {
        assert.equal(id,20);
        assert.deepEqual(msg,{type:'COLLECTOR_VISIBLE_GALLERY',identity});
        return page;
      },
      captureVisibleTab: async (id,options) => {
        assert.equal(id,11);
        assert.equal(options.format,'jpeg');
        return 'data:image/jpeg;base64,/9j/2Q==';
      },
      onActivated:signal(), onUpdated:signal(),
    };
    return {tabs};
  }
  function img(url, options = {}) {
    return {
      currentSrc:url,complete:true,naturalWidth:1100,naturalHeight:1500,visible:true,
      getBoundingClientRect: () => ({width:700,height:900}),
      closest: () => null,
      ...options,
    };
  }
  function doc(images) {
    const gallery = {visible:true,querySelectorAll: q => q === "img" ? images : []};
    return {querySelectorAll: q => q.startsWith('.ui-pdp-gallery') || q.startsWith('.product-intro__gallery') ? [gallery] : []};
  }

  test(platform+' reads only a loaded, visible, full-size image of the main gallery', () => {
    const images = [img('https://different.invalid/a.jpg'),img(cdn+'/hidden',{visible:false}),
      img(cdn+'/thumb',{closest:()=>true}),img(cdn+'/small',{naturalWidth:499}),img(cdn+'/abc#private'),img(source)];
    assert.deepEqual(readVisibleGallery(platform,doc(images),el=>el.visible),{
      rows:[{url:source,width:1100,height:1500}],variation:[],sourceArea:"gallery",slidePosition:null,slideTotal:null,photoTotal:null,
    });
    assert.throws(()=>readVisibleGallery(platform,doc(images.slice(0,-1)),el=>el.visible), /gallery_source_untrusted/);
  });

  test(platform+' keeps observed images in order across visits to the same SKU', () => {
    const first = appendImage(null,page,1,2);
    const next = {...page,page_url:product+'?tracking_id=new',rows:[{url:cdn+'/b.jpg'}]};
    assert.equal(appendImage(first,page,1,2),first);
    assert.deepEqual(appendImage(first,next,2,2).images,[source,cdn+'/b.jpg']);
    assert.throws(()=>appendImage(first,next,2,2,source), /未匹配/);
    assert.throws(()=>appendImage(first,{...next,variation:['蓝色']},2,2), /规格/);
    assert.throws(()=>appendImage(first,{...next,page_url:product+'?sku=66'},2,2), /规格/);
    assert.throws(()=>appendImage(first,page,2,2), /冲突/);
  });

  if (platform === 'shein-us') test('SHEIN rejects a saved draft whose order differs from the visible gallery', async () => {
    const a='https://img.ltwebstatic.com/a_thumbnail_900x.webp';
    const b='https://img.ltwebstatic.com/b_thumbnail_900x.webp';
    const c='https://img.ltwebstatic.com/c_thumbnail_900x.webp';
    const order=['https://img.ltwebstatic.com/b_thumbnail_220x293.webp','https://img.ltwebstatic.com/a_thumbnail_220x293.webp','https://img.ltwebstatic.com/c_thumbnail_220x293.webp'];
    const wrong={identity,detail_url:product,variant:JSON.stringify([product,[],['红色']]),total:3,images:[a,b],photoOrder:[order[1],order[0],order[2]]};
    assert.throws(()=>appendImage(wrong,{...page,photoOrder:order,rows:[{url:c}]},3,3),/顺序/);
    const api=setup();api.tabs.sendMessage=async()=>({...page,photoOrder:order});
    await assert.rejects(submitGallery(api,binding,{...wrong,images:[a,b,c]},async()=>{throw Error('must not submit');},async()=>binding),/顺序/);
  });

  if (platform === 'shein-us') test('SHEIN keeps stable thumbnail positions across different original URLs', () => {
    const original='https://img.ltwebstatic.com/p/abc.webp';
    const observed={...page,rows:[{url:original}],photoOrder:['https://img.sheincdn.com/other/preview.webp']};
    assert.deepEqual(appendImage(null,observed,1,1).images,[original]);
  });

  if (platform === 'shein-us') test('SHEIN accepts refreshed thumbnail renditions in drafts and pre-submit checks',async()=>{
    const {submitGalleryV2,readCandidatePhoto}=require('../shein_extension/gallery_capture.js');
    const api=setup();
    let reads=0,activePhotoIndex=0;
    api.tabs.sendMessage=async()=>{
      reads++;
      return {...page,activePhotoIndex,sourceArea:'viewer',photoOrder:[cdn+'/a_thumbnail_220x293.webp?rev='+reads]};
    };
    const draft=appendImage(null,{...page,photoOrder:[source]},1,1),hash='a'.repeat(64);
    const result=await submitGalleryV2(api,binding,draft,async()=>({
      ok:true,identity,image_count:1,evidence_version:'gallery_evidence_v2',evidence_sha256:hash
    }),async()=>binding);
    assert.equal(result.confirmed,hash);
    const photo=await readCandidatePhoto(api,binding,identity,1);
    await photo.recheck();
    activePhotoIndex=1;
    await assert.rejects(photo.recheck(),/position_unverified/);
  });

  if (platform === 'shein-us') test('SHEIN submits ordered evidence without taking a screenshot',async()=>{
    const {submitGalleryV2}=require('../shein_extension/gallery_capture.js');
    const api=setup();
    api.tabs.get=async id=>({id,windowId:binding.window_id,url:product,active:false});
    api.tabs.query=async()=>assert.fail('background evidence must only reference the owned tab');
    api.tabs.sendMessage=async id=>{
      assert.equal(id,binding.tab_id);
      api.tabs.onActivated.emit({windowId:binding.window_id,tabId:999});
      return {...page,sourceArea:'viewer',photoOrder:[source]};
    };
    api.tabs.captureVisibleTab=async()=>{throw Error('screenshot must not be called');};
    const draft=appendImage(null,page,1,1),hash='a'.repeat(64);
    const result=await submitGalleryV2(api,binding,draft,async(op,event)=>{
      assert.equal(op,'gallery_capture');assert.equal(event.screenshot,undefined);
      assert.equal(event.gallery_evidence.version,'gallery_evidence_v2');
      assert.deepEqual(event.gallery_evidence.photos,[{order:0,thumbnail:source,source}]);
      return {ok:true,identity,image_count:1,evidence_version:'gallery_evidence_v2',evidence_sha256:hash};
    },async()=>binding);
    assert.equal(result.confirmed,hash);
  });

  if (platform === 'mercado-libre-mx') test('Mercado submits ordered evidence without taking a screenshot',async()=>{
    const {submitGalleryV2}=require('../chrome_extension/gallery_capture.js');
    const api=setup();api.tabs.sendMessage=async()=>({...page,sourceArea:'viewer',photoOrder:[source]});
    api.tabs.captureVisibleTab=async()=>{throw Error('screenshot must not be called');};
    const draft=appendImage(null,page,1,1),hash='a'.repeat(64);
    const result=await submitGalleryV2(api,binding,draft,async(op,event)=>{
      assert.equal(op,'gallery_capture');assert.equal(event.screenshot,undefined);
      assert.equal(event.gallery_evidence.version,'gallery_evidence_v2');
      assert.deepEqual(event.gallery_evidence.photos,[{order:0,thumbnail:source,source}]);
      return {ok:true,identity,image_count:1,evidence_version:'gallery_evidence_v2',evidence_sha256:hash};
    },async()=>binding);
    assert.equal(result.confirmed,hash);
  });

  test(platform+' rejects a gallery that changes between the two pre-submit observations',async()=>{
    const {submitGalleryV2}=require('../'+directory+'/gallery_capture.js');
    const api=setup();let reads=0;
    api.tabs.sendMessage=async()=>({...page,sourceArea:'viewer',photoOrder:[++reads===1?source:cdn+'/different.jpg']});
    const draft=appendImage(null,page,1,1);let called=false;
    await assert.rejects(submitGalleryV2(api,binding,draft,async()=>{called=true;},async()=>binding),/顺序|变化/);
    assert.equal(called,false);
  });

  if (platform === 'mercado-libre-mx') test('Mercado exposes order only when every labeled photo thumbnail is visible',()=>{
    const thumb=(n,url)=>({visible:true,getAttribute:()=>`Imagen ${n} de 2`,querySelector:()=>({complete:true,currentSrc:url})});
    const buttons=[thumb(1,cdn+'/a-V.webp'),thumb(2,cdn+'/b-V.webp')];
    const gallery={visible:true,querySelectorAll:q=>q==='img'?[img(source)]:q==='button[aria-label]'?buttons:[]};
    const d={querySelectorAll:q=>q.startsWith('.ui-pdp-gallery')?[gallery]:[]};
    assert.deepEqual(readVisibleGallery(platform,d,el=>el.visible).photoOrder,[cdn+'/a-V.webp',cdn+'/b-V.webp']);
    buttons[1].visible=false;
    assert.equal(readVisibleGallery(platform,d,el=>el.visible).photoOrder,undefined);
  });

  if (platform === 'shein-us') test('SHEIN never accepts an image when visible order is unavailable', () => {
    assert.throws(()=>appendImage(null,{...page,sourceArea:'gallery'},1,1),/无法核验.*顺序/);
    assert.throws(()=>appendImage(null,{...page,sourceArea:'viewer'},1,1),/无法核验.*顺序/);
  });

  if (platform === 'shein-us') test('SHEIN reads the complete visible photo list and excludes video', () => {
    const photo=url=>({visible:true,querySelector:q=>q==='.thumbs-video'?null:{complete:true,currentSrc:url}});
    const video={visible:true,querySelector:q=>q==='.thumbs-video'?{}:null};
    const list={visible:true,querySelectorAll:()=>[video,photo(cdn+'/a_thumbnail_220x293.webp'),photo(cdn+'/b_thumbnail_220x293.webp')]};
    const base=doc([img(source)]), original=base.querySelectorAll;
    base.querySelectorAll=q=>q==='ul.big-picture__thumbs'?[list]:q==='.big-picture'?[{visible:true,querySelectorAll:()=>[img(source)]}]:original(q);
    assert.deepEqual(readVisibleGallery(platform,base,el=>el.visible).photoOrder,[cdn+'/a_thumbnail_220x293.webp',cdn+'/b_thumbnail_220x293.webp']);
    list.querySelectorAll=()=>[video,{...photo(cdn+'/a_thumbnail_220x293.webp'),visible:false}];
    assert.equal(readVisibleGallery(platform,base,el=>el.visible).photoOrder,undefined);
  });

  if (platform === 'shein-us') test('SHEIN reads the open photo viewer instead of the obscured underlying gallery', () => {
    const large=img(cdn+'/viewer.jpg'), underlying=img(cdn+'/underlying.jpg');
    const viewer={visible:true,querySelectorAll:q=>q==='img'?[large]:[]};
    const base=doc([underlying]), original=base.querySelectorAll;
    base.querySelectorAll=q=>q==='.big-picture'?[viewer]:original(q);
    const observed=readVisibleGallery(platform,base,el=>el.visible);
    assert.equal(observed.sourceArea,'viewer');
    assert.equal(observed.rows[0].url,cdn+'/viewer.jpg');
  });

  if (platform === 'shein-us') test('reset archives an unconfirmed draft and never removes a confirmed manifest', async () => {
    const {resetUnconfirmedGallery}=require('../shein_extension/gallery_capture.js');
    const key='verified-gallery:req:'+identity, state={[key]:{identity,images:[source],total:2}};
    const api={storage:{local:{get:async k=>({[k]:state[k]}),set:async o=>Object.assign(state,o),remove:async k=>delete state[k]}}};
    await resetUnconfirmedGallery(api,binding,identity,'nonce');
    assert.equal(state[key],undefined);
    assert.deepEqual(state['verified-gallery-backup:req:'+identity+':nonce'].images,[source]);
    state[key]={identity,images:[source],total:1,confirmed:'receipt'};
    await assert.rejects(resetUnconfirmedGallery(api,binding,identity,'other'),/已确认/);
    assert.equal(state[key].confirmed,'receipt');
  });

  test(platform+' confirms the scoped host receipt and preserves its first screenshot hash on replay', async () => {
    const api=setup();
    const draft=appendImage(null,page,1,1);
    let submitted=0;
    const receiptHash='e'.repeat(64);
    const submit=async (operation,event) => {
      submitted++;
      assert.equal(operation,'gallery_capture');
      assert.deepEqual(event,{
        identity,detail_url:product,manifest:{detail_url:product,images:[source]},screenshot:'/9j/2Q==',
        ...(platform === 'mercado-libre-mx' ? {variant:draft.variant} : {}),
      });
      return {ok:true,identity,image_count:1,screenshot_sha256:receiptHash};
    };
    assert.deepEqual(await submitGallery(api,binding,draft,submit,async()=>binding),{changed:false,confirmed:receiptHash});
    assert.equal(submitted,1);
    assert.equal(api.tabs.onActivated.size+api.tabs.onUpdated.size,0);
    await assert.rejects(submitGallery(api,binding,draft,async()=>({ok:true}),async()=>binding),/宿主未确认/);
  });

  test(platform+' rejects swapped or inactive detail tabs and never sends their pixels', async () => {
    const api=setup();
    const draft=appendImage(null,page,1,1);
    api.tabs.captureVisibleTab = async () => {
      api.tabs.onActivated.emit({windowId:11,tabId:99});
      api.tabs.onActivated.emit({windowId:11,tabId:20});
      return 'data:image/jpeg;base64,/9j/2Q==';
    };
    await assert.rejects(submitGallery(api,binding,draft,()=>assert.fail('unexpected send'),async()=>binding),/变化/);
    assert.equal(api.tabs.onUpdated.size,0);
    api.tabs.query=async()=>[{id:99}];
    await assert.rejects(observe(api,binding,identity),/活动标签/);
    const swapped=setup();
    swapped.tabs.sendMessage=async()=>({...page,identity:platform+':other'});
    await assert.rejects(observe(swapped,binding,identity),/身份/);
  });
}
