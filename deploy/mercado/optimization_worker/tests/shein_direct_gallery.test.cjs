const {test}=require('node:test');
const assert=require('node:assert/strict');
const {collect}=require('../shein_extension/direct_gallery.js');
const url='https://us.shein.com/Dress-p-123.html', id='shein-us:123';
const a='https://img.ltwebstatic.com/a.jpg', b='https://img.ltwebstatic.com/b.jpg';
test('order follows thumbnails, missing originals can be filled on the same variant only',()=>{
  const page={variation:['Color: Black'],photoOrder:[b,a,b],rows:[{url:a}]}, cache={};
  assert.deepEqual(collect(id,url,page,[a],cache).photos.map(p=>p.source),[null,a]);
  assert.deepEqual(collect(id,url,page,[b],cache).photos.map(p=>p.source),[b,a]);
  assert.deepEqual(collect(id,url,{...page,variation:['Color: Red']},[b],cache).photos.map(p=>p.source),[b,null]);
  assert.throws(()=>collect(id,url,{...page,rows:[{url:'https://img.ltwebstatic.com/z.jpg'}]},[a],cache));
  assert.throws(()=>collect('shein-us:124',url,page,[a],cache));
});
test('visual mode reads stable variant thumbnails before originals are available',()=>{
 const page={variation:['Color: Blue'],photoOrder:[b,a],rows:[]};
 assert.equal(collect(id,url,page,[],{},true).photos[0].thumbnail,b);
 assert.throws(()=>collect(id,url,page,[],{}));
 assert.throws(()=>collect(id,url,{...page,variantUnverified:true},[],{},true));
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
  assert.equal(collect(id,url,page,[],{},true).photos[0].thumbnail,a);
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
  const page={variation:['Color: Black'],photoOrder:[b,a],rows:[{url:a}]};
  const obs=collect(id,url,page,[a,b],{});
  const packet=galleryPacket('123',obs);
  assert.match(packet.filename,/^shein-gallery-123-[a-f0-9]{32}\.json$/);
  assert.deepEqual(JSON.parse(await packet.blob.text()),{
    operation:'direct_gallery_manifest',data:{identity:id,observation:obs}
  });
  assert.throws(()=>galleryPacket('124',obs));
  assert.throws(()=>galleryPacket('123',collect(id,url,page,[a],{})),/第 1 张/);
  for (const changed of [{source:a},{order:3},{thumbnail:a,source:a}]) {
    assert.throws(()=>galleryPacket('123',{...obs,photos:[{...obs.photos[0],...changed},obs.photos[1]]}));
  }
});

test('walk loads only missing originals and stops on variant or order change',async()=>{
  const {walk}=require('../shein_extension/direct_gallery.js');
  const page={variation:['Color: Black'],photoOrder:[a,b],rows:[{url:a}]};
  const partial=collect(id,url,page,[a],{}), full=collect(id,url,page,[a,b],{});
  const visits=[];
  let loads=0;
  const result=await walk(partial,()=>++loads>1?full:partial,t=>visits.push(t),async()=>{});
  assert.deepEqual(result,full);
  assert.deepEqual(visits,[b]);
  for (const changed of [{variant:'other'},{photos:full.photos.slice().reverse()}]) {
    await assert.rejects(walk(partial,()=>({...full,...changed}),()=>{},async()=>{}),/变化/);
  }
  await assert.rejects(walk(partial,()=>partial,()=>{},async()=>{}),/第 2 张/);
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
  const partial=collect(id,url,{variation:['Color: Black'],photoOrder:[a,b],rows:[{url:a}]},[a],{});
  for (const transient of [false,true]) {
    let calls=0;
    const read=()=>{
      calls++;
      if (calls===1 || (transient && calls===33)) return partial;
      throw Error('gallery_thumbnail_only [遍历]');
    };
    await assert.rejects(walk(partial,read,()=>{},async()=>{}),err=>{
      assert.match(err.message,/32 次.*第 2 张/);
      assert.equal(err.message.includes('gallery_thumbnail_only'),!transient);
      return true;
    });
  }
});
