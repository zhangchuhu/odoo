const {test}=require('node:test');
const assert=require('node:assert/strict');
const {collect}=require('../shein_extension/direct_gallery.js');
const url='https://us.shein.com/Dress-p-123.html', id='shein-us:123';
const a='https://img.ltwebstatic.com/a.jpg', b='https://img.ltwebstatic.com/b.jpg';
const {walk,galleryPacket,failurePacket}=require('../shein_extension/direct_gallery.js');
const originals=['https://img.sheincdn.com/large/333.avif','https://img.ltwebstatic.com/large/444.jpg'];
function view(current,photoOrder=[b,a],variation=['Color: Black']) {
  return collect(id,url,{variation,photoOrder,rows:[{url:current}]});
}
test('SHEIN binds stable visible originals to clicked positions across unrelated CDN paths',async()=>{
  const visits=[];
  const sequence=[originals[0],originals[0],originals[0],originals[0],originals[1],originals[1]];
  const result=await walk(view(originals[0]),()=>view(sequence.shift()||originals[1]),
    index=>visits.push(index),async()=>{});
  assert.deepEqual(visits,[0,1]);
  assert.deepEqual(result.photos.map(p=>p.source),originals);
  assert.deepEqual(result.photos.map(p=>p.thumbnail),[b,a]);
  assert.equal(Object.hasOwn(result,'current'),false);
  assert.throws(()=>view('https://evil.example/1.jpg'));
  assert.throws(()=>collect('shein-us:124',url,{variation:['Black'],photoOrder:[a],rows:[{url:a}]}));
});
test('a delayed first slide must not inherit the previously selected original',async()=>{
  const old={...view(originals[1]),selected:1};
  const frames=[old,old,{...old,selected:0},{...old,selected:0},view(originals[0]),view(originals[0])];
  const result=await walk(old,()=>frames.shift()||view(originals[1]),()=>{},async()=>{});
  assert.deepEqual(result.photos.map(p=>p.source),originals);
});
test('visual mode reads stable variant thumbnails before originals are available',()=>{
 const page={variation:['Color: Blue'],photoOrder:[b,a],rows:[]};
 assert.equal(collect(id,url,page,true).photos[0].thumbnail,b);
 assert.throws(()=>collect(id,url,page));
 assert.throws(()=>collect(id,url,{...page,variantUnverified:true},true));
});
test('visual preview keeps the loaded thumbnail when size selection scrolls it out of view',()=>{
  const {readVisibleGallery}=require('../shein_extension/gallery_visible.js');
  const item={querySelector:sel=>sel==='img'?{complete:true,currentSrc:a}:null};
  const gallery={contains:()=>false,querySelectorAll:()=>[]};
  const thumbs={querySelectorAll:()=>[item]};
  const heading={querySelector:sel=>({textContent:sel==='.title'?'Color:':'Blue'})};
  const doc={querySelectorAll:sel=>{
    if(sel.includes('section.main-picture'))return [gallery];
    if(sel==='ul.one-picture__thumbs')return [thumbs];
    if(sel==='.main-sales-attr__header h2.color-block')return [heading];
    return [];
  }};
  const page=readVisibleGallery('shein-us',doc,()=>false,true,()=>true);
  assert.equal(collect(id,url,page,true).photos[0].thumbnail,a);
  assert.throws(()=>readVisibleGallery('shein-us',doc,()=>false,false,()=>true),/gallery_not_visible/);
});

test('size-only product group proves the common color only when every displayed photo matches in order',()=>{
 const {singleGalleryColor}=require('../shein_extension/gallery_visible.js');
 const first='https://img.ltwebstatic.com/images/a_thumbnail_900x.webp',second='https://img.ltwebstatic.com/images/b_thumbnail_900x.webp';
 const thumbs=[first,second].map(url=>url.replace('_900x.webp','_220x293.jpg'));
 const group={color:'White',variesBy:['https://schema.org/size'],image:[first,second],
   hasVariant:[{'@type':'Product',size:'XS'},{'@type':'Product',size:'M'}]};
 assert.equal(singleGalleryColor(group,thumbs),'White');
 assert.equal(singleGalleryColor(group,thumbs.toReversed()),null);
 assert.equal(singleGalleryColor({...group,variesBy:['https://schema.org/color']},thumbs),null);
 assert.equal(singleGalleryColor({...group,hasVariant:[{'@type':'Product',size:'M',color:'Blue'}]},thumbs),null);
});

test('full gallery reads the rendered selected color heading below the viewport',()=>{
 const {readVisibleGallery}=require('../shein_extension/gallery_visible.js');
 const img={complete:true,currentSrc:a,naturalWidth:900,naturalHeight:1200,closest:()=>null,getBoundingClientRect:()=>({width:600,height:800})};
 const gallery={contains:()=>false,querySelectorAll:()=>[img]};
 const heading={querySelector:sel=>({textContent:sel==='.title'?'Color:':'Black'})};
 const thumbs={querySelectorAll:()=>[{querySelector:s=>s==='img'?img:null}]};
 const doc={querySelectorAll:sel=>sel.includes('section.main-picture')?[gallery]:sel==='ul.one-picture__thumbs'?[thumbs]:sel==='.main-sales-attr__header h2.color-block'?[heading]:[]};
 const view=readVisibleGallery('shein-us',doc,el=>el!==heading,false,()=>true);
 assert.deepEqual(view.variation,['Color: Black']);
 assert.deepEqual(view.photoOrder,[a]);
});

test('only complete ordered SHEIN originals can leave the current product as a bridge packet',async()=>{
  const {galleryPacket}=require('../shein_extension/direct_gallery.js');
  let slot=0;
  const obs=await walk(view(originals[0]),()=>view(originals[slot]),i=>slot=i,async()=>{});
  const packet=galleryPacket('123',obs);
  assert.match(packet.filename,/^shein-gallery-123-[a-f0-9]{32}\.json$/);
  assert.deepEqual(JSON.parse(await packet.blob.text()),{
    operation:'direct_gallery_manifest',data:{identity:id,observation:obs}
  });
  assert.throws(()=>galleryPacket('124',obs));
  assert.throws(()=>galleryPacket('123',view(a,[a])),/第 1 张/);
  for (const changed of [{source:originals[1]},{order:3},{thumbnail:'https://evil.example/1.jpg'}]) {
    assert.throws(()=>galleryPacket('123',{...obs,photos:[{...obs.photos[0],...changed},obs.photos[1]]}));
  }
});

test('walk stops on variant or order change and never fills a second slot with the old original',async()=>{
  for (const changed of [view(a,[b,a],['Color: Red']),view(a,[a,b])]) {
    await assert.rejects(walk(view(a),()=>changed,()=>{},async()=>{}),/变化/);
  }
  await assert.rejects(walk(view(a),()=>view(a),()=>{},async()=>{}),/第 2 张/);
});

test('only a product gallery error exports a scoped failure receipt',async()=>{
  const packet=failurePacket('123',Error('gallery_image_not_loaded：未加载'));
  assert.match(packet.filename,/^shein-gallery-123-[a-f0-9]{32}\.json$/);
  assert.deepEqual(JSON.parse(await packet.blob.text()),{operation:'candidate_failure',
    data:{identity:id,stage:'gallery',code:'gallery_not_available'}});
  for(const message of ['页面或身份尚未核实','图库已关闭','采集期间款式或图库已变化','Unexpected error'])
    assert.equal(failurePacket('123',Error(message)),null);
});

test('SHEIN reports rejection branches without exposing image sources',()=>{
  const {readVisibleGallery}=require('../shein_extension/gallery_visible.js');
  const rect={left:551,top:25,width:638,height:850};
  const image={currentSrc:a,complete:true,naturalWidth:1340,naturalHeight:1785,
    getBoundingClientRect:()=>rect,closest:()=>null};
  function read(images,viewer=true) {
    const root={querySelectorAll:()=>images};
    const doc={querySelectorAll:s=>(viewer?s==='.big-picture':s.includes('section.main-picture'))?[root]:[]};
    return readVisibleGallery('shein-us',doc,el=>!el.hidden);
  }
  assert.equal(read([image]).rows[0].url,a);
  const label={...image,currentSrc:b,closest:s=>s.includes('.locate-labels')?{}:null};
  assert.deepEqual(read([image,label],false).rows.map(row=>row.url),[a]);
  assert.deepEqual(read([image,label],true).rows.map(row=>row.url),[a]);
  const small={...image,naturalWidth:224,naturalHeight:298};
  assert.throws(()=>read([small],false),/gallery_thumbnail_only.*主图库.*500px 1/);
  assert.throws(()=>read([{...image,complete:false},{...image,hidden:true}]),
    /gallery_image_not_loaded.*不可见 1，未加载 1/);
  const neighbor={...image,closest:s=>s==='.simple-swiper__container'?
    {getBoundingClientRect:()=>({...rect,left:1400})}:null};
  const video={...image,closest:s=>s.includes('video')?{}:null};
  const tiny={...image,getBoundingClientRect:()=>({...rect,width:50})};
  assert.throws(()=>read([neighbor,video,tiny]),err=>{
    assert.match(err.message,/gallery_thumbnail_only.*放大层.*视频封面 1，偏离轮播中心 1.*150px 1/);
    assert.doesNotMatch(err.message,/https|500px/);
    return true;
  });
});

test('SHEIN walk reports the last failed read and clears stale errors',async()=>{
  const {walk}=require('../shein_extension/direct_gallery.js');
  const partial=view(a);
  for (const transient of [false,true]) {
    let calls=0;
    const read=()=>{
      calls++;
      if (calls<=2 || (transient && calls===34)) return partial;
      throw Error('gallery_thumbnail_only [遍历]');
    };
    await assert.rejects(walk(partial,read,()=>{},async()=>{}),err=>{
      assert.match(err.message,/32 次.*第 2 张/);
      assert.equal(err.message.includes('gallery_thumbnail_only'),!transient);
      return true;
    });
  }
});

async function readLinkFixture(orderAt=()=>[b,a], acceptClick=()=>true, report) {
  const vm=require('node:vm'), fs=require('node:fs');
  let position=0, reads=0;
  const items=[b,a].map((currentSrc,i)=>({
    getClientRects:()=>[{}],closest:()=>null,scrollIntoView(){},dispatchEvent(){},click(){if (acceptClick(i)) position=i;},
    querySelector:s=>s==='img'?{currentSrc,complete:true,dispatchEvent(){}}:null
  }));
  const doc={
    title:'Dress | SHEIN USA',querySelector:()=>null,
    querySelectorAll:s=>s==='ul.one-picture__thumbs'?[{
      getClientRects:()=>[{}],querySelectorAll:()=>items
    }]:[]
  };
  const ctx=vm.createContext({
    document:doc,location:{href:url},getComputedStyle:()=>({visibility:'visible'}),
    setTimeout:fn=>fn(), MouseEvent:class {}, URL,
    SheinHomeSales:{productPrice(){},productReviews(){},productRating(){}},
    mockPage:()=>({photoOrder:orderAt(++reads),variation:[],variantUnverified:true,
      activePhotoIndex:position,rows:[{url:originals[position]}]})
  });
  for (const script of ['gallery_visible','direct_gallery','detail_link_read'])
    vm.runInContext(fs.readFileSync(require.resolve('../shein_extension/'+script+'.js'),'utf8'),ctx);
  ctx.readVisibleGallery=ctx.mockPage;
  return ctx.readDetailLink({platform:'shein-us',item:'123',capture_mode:'current_gallery'}, report);
}

test('keyword and direct link reader retain all stable originals across thumbnail clicks', async () => {
  const result=await readLinkFixture();
  assert.deepEqual(Array.from(result.observation.photos, row=>row.source), originals);
  assert.deepEqual(Object.keys(result.observation).sort(), ['detail_url','identity','photos','variant']);
});

test('link capture waits for the initial SHEIN thumbnail list to settle before walking',async()=>{
  const result=await readLinkFixture(n=>n===1?[b]:[b,a]);
  assert.deepEqual(Array.from(result.observation.photos,p=>p.source),originals);
});
test('link capture still rejects a gallery change during the walk',async()=>{
  await assert.rejects(readLinkFixture(n=>n<4?[b,a]:[a,b]),/图库已变化/);
});

test('link capture reselects a missed slide once without importing a repeated source',async()=>{
  let clicks=0;
  const result=await readLinkFixture(undefined,i=>!i || ++clicks===2);
  assert.deepEqual(Array.from(result.observation.photos,p=>p.source),originals);
  assert.equal(clicks,2);
  clicks=0;
  await assert.rejects(readLinkFixture(undefined,i=>!i || ++clicks>2),/gallery_order_unverified/);
  assert.equal(clicks,2);
});

test('link diagnostics identify a stuck second slide separately from a repeated original',async()=>{
  const steps=[];
  await assert.rejects(readLinkFixture(undefined,i=>i===0,(...step)=>steps.push(step)),
    err=>err.diagnostic==='selection_stuck');
  assert.deepEqual(steps.filter(s=>s[0]==='photo'),[
    ['photo',1,2,'started'],['photo',2,2,'started'],['photo',2,2,'reselect']
  ]);
  await assert.rejects(walk(view(originals[0]),()=>view(originals[0]),()=>{},async()=>{}),
    err=>err.diagnostic==='duplicate_source');
});

test('same photo positions survive changing thumbnail URLs from initialization to final confirmation',async()=>{
  const result=await readLinkFixture(n=>[b,a].map(t=>t+'?size='+n));
  assert.deepEqual(Array.from(result.observation.photos,p=>p.source),originals);
});

test('missing positions and untrusted thumbnail sources still block the manifest',async()=>{
  await assert.rejects(readLinkFixture(n=>n<4?[b,a]:[b]),/图库已变化/);
  assert.throws(()=>view(a,[b,'https://evil.example/a.jpg']),/来源/);
});

test('SHEIN walks A B C D D by position and exports both originals for D',async()=>{
  const thumbs=[a,b,'https://img.sheincdn.com/c.jpg','https://img.sheincdn.com/d.jpg','https://img.sheincdn.com/d.jpg'];
  const sources=thumbs.map((_,i)=>'https://img.sheincdn.com/large/'+i+'.jpg');
  let slot=0;
  const visits=[];
  const read=()=>({...view(sources[slot],thumbs),selected:slot});
  const result=await walk(read(),read,i=>{slot=i; visits.push(i);},async()=>{});
  assert.deepEqual(visits,[0,1,2,3,4]);
  const packet=JSON.parse(await galleryPacket('123',result).blob.text());
  assert.deepEqual(packet.data.observation.photos,thumbs.map((thumbnail,order)=>({order,thumbnail,source:sources[order]})));
});

test('a shared preview can resolve to distinct thumbnails without changing slots',async()=>{
  const result=await readLinkFixture(n=>n<=2?[b,b+'?rev=2']:[b,a]);
  assert.deepEqual(Array.from(result.observation.photos,p=>p.source),originals);
});

test('repeated thumbnail renditions never bypass original or order checks',async()=>{
  const repeated=[a,a+'?rev=2',b];
  const initial=view(originals[0],repeated);
  await assert.rejects(walk(initial,()=>view(originals[0],[b,a,a]),()=>{},async()=>{}),/图库已变化/);
  await assert.rejects(walk(initial,()=>initial,()=>{},async()=>{}),e=>e.diagnostic==='duplicate_source');
  const photos=[a,a].map((thumbnail,order)=>({order,thumbnail,source:originals[0]+'?v='+order}));
  assert.throws(()=>galleryPacket('123',{identity:id,photos}),/重复/);
});
