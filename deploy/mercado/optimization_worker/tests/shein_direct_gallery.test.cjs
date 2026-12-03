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
