const test=require('node:test');
const assert=require('node:assert/strict');
const {walk,taskProduct}=require('../chrome_extension/direct_gallery.js');
const href='https://articulo.mercadolibre.com.mx/MLM-2257282835-set?attributes=COLOR';
const source=i=>'https://http2.mlstatic.com/D_NQ_NP_2X_'+(840000+i)+'-MLM94132912084_102025-F-set.webp';
function carousel(change) {
  let position=8;
  const moves=[];
  const read=()=>{
    const page={sourceArea:'viewer',kind:position===2?'video':'photo',slidePosition:position,
      slideTotal:10,photoTotal:9,variation:['Negro'],rows:position===2?[]:[{url:source(position)}]};
    return change?change(page,moves):page;
  };
  const move=(prev,direction)=>{assert.equal(position,prev.slidePosition);moves.push(direction);position+=direction==='next'?1:-1;};
  return {read,move,moves};
}
test('walks back from +3 then verifies nine images and skips video in a ten-slide viewer',async()=>{
  assert.equal(taskProduct('#codex-gallery=MLM2257282835&gid=1&pid=8'),'MLM2257282835');
  const {read,move,moves}=carousel();
  const result=await walk('MLM2257282835',href,read,move,async()=>{});
  assert.deepEqual(result.photos.map(p=>p.source),[1,3,4,5,6,7,8,9,10].map(source));
  assert.deepEqual(JSON.parse(result.variant)[1],[['attributes','COLOR']]);
  assert.equal(moves.filter(m=>m==='previous').length,7);
});
test('rejects variant changes, stale frames and mismatched advertised photo count',async()=>{
  for(const change of [(p,m)=>m.length?{...p,variation:['Azul']}:p,p=>({...p,photoTotal:10}),
    p=>p.kind==='photo'?{...p,rows:[{url:source(1)}]}:p]){
    const {read,move}=carousel(change);
    await assert.rejects(walk('MLM2257282835',href,read,move,async()=>{}));
  }
});
test('exports a complete bridge message even when accessibility text is clipped',async()=>{
  const {galleryPacket}=require('../chrome_extension/direct_gallery.js');
  const {read,move}=carousel();
  const observation=await walk('MLM2257282835',href,read,move,async()=>{});
  const packet=galleryPacket('MLM2257282835',observation);
  assert.match(packet.filename,/^mercado-gallery-MLM2257282835-[0-9a-f]{32}\.json$/);
  const raw=await packet.blob.text();
  assert.ok(raw.length>500);
  assert.deepEqual(JSON.parse(raw),{operation:'direct_gallery_manifest',
    data:{identity:observation.identity,observation}});
  assert.throws(()=>galleryPacket('MLM111',observation));
  assert.throws(()=>galleryPacket('MLM2257282835',{...observation,photos:[]}));
});
