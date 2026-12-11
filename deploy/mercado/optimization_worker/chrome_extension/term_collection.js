'use strict';
globalThis.MercadoTerm = (() => {
  const limits = {bytes:19*1024*1024, delay:700, stalls:3, idle:120000, target:30};
  const normalize = s => s.trim().replace(/\s+/g,' ').toLowerCase();
  function binding(raw) {
    try {
      const url=new URL(raw);
      const path=url.pathname.length>1;
      const start=/^#codex-term=([a-f0-9]{64})~([^~]+)~(\d+)(?:~remaining=(\d+)~seen=([MLU0-9,]*))?(?:~viewport=(\d+))?(~homepage)?(?:~anchor=([MLU0-9,]+)(?:~at=(\d+))?)?$/.exec(url.hash);
      const ack=/^#codex-term-ack=([a-f0-9]{64})~(\d+)~(.+)$/.exec(url.hash);
      if(url.origin!=='https://listado.mercadolibre.com.mx' || !path || !(start||ack))return null;
      const query=decodeURIComponent(start?start[2]:ack[3]);
      const offset=Number(start?start[3]:ack[2]);
      const pageOffset=/_Desde_(\d+)/i.exec(url.pathname);
      if(pageOffset && Number(pageOffset[1])>1)return null;
      const foldSlug=value=>normalize(value).normalize('NFD').replace(/\p{M}/gu,'');
      const slug=decodeURIComponent(url.pathname.slice(1)).split('_')[0].replaceAll('-', ' ').replace(/\/$/,'');
      if(!Number.isSafeInteger(offset) || !query.trim() || foldSlug(slug)!==foldSlug(query.replaceAll('-', ' ')))return null;
      const remaining=start?.[4] ? Number(start[4]) : limits.target;
      if(!Number.isSafeInteger(remaining)||remaining<1||remaining>limits.target)return null;
      const viewport=start?.[6]===undefined?null:Number(start[6]);
      if(viewport!==null && (!Number.isSafeInteger(viewport)||viewport>2147483647||start[4]))return null;
      const fullPage=!!start?.[7];
      const anchor=start?.[8]?.split(',') || [];
      const anchorY=start?.[9]===undefined ? null : Number(start[9]);
      if(anchor.length && (!fullPage || anchor.length>8 || anchor.some(id=>!/^MLMU?\d{1,24}$/.test(id))))return null;
      if(fullPage && (start[4] || (offset>0 && (!viewport || !anchor.length)) ||
         (!offset && (viewport!==null || anchor.length))))return null;
      if(anchorY!==null && (!Number.isSafeInteger(anchorY) || anchorY>=viewport))return null;
      if((fullPage || viewport!==null) && ['page','page_num'].some(k=>url.searchParams.getAll(k).some(p=>p!=='1')))return null;
      return {fullPage,viewport,anchor,anchorY,id:(start||ack)[1],query,offset,ack:!!ack,remaining,seen:start?.[5]?.split(',') || []};
    } catch {return null;}
  }
  function knownSales(text) {
    if(typeof text!=='string'||text.length>100)return false;
    const match=/^\s*\+?\s*(\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d{1,2})?)\s*(mil)?\s+vendidos?\s*$/i.exec(text);
    if(!match)return false;
    const number=match[1];
    if(/^\d{1,3}([.,])\d{3}(?:\1\d{3})*$/.test(number))
      return Number(number.replace(/[.,]/g,''))*(match[2]?1000:1)<=1e9;
    if(/[.,]/.test(number) && !match[2])return false;
    return Number(number.replace(',','.'))*(match[2]?1000:1)<=1e9;
  }
  async function* shards(s,read,max=limits.bytes) {
    let first=s.offset,batches=[];
    const packet=(reason)=>({operation:'search_term_save',data:{term_id:s.id,first_batch:first,batches,reason,final_count:first+batches.length,
      ...(s.fullPage && reason==='read_failure' && s.diagnostic ? {diagnostic:s.diagnostic} : {})}});
    let bytes=new Blob([JSON.stringify(packet('read_failure'))]).size+32;
    const overhead=bytes;
    for(let i=first;i<s.count;i++) {
      const batch=await read(i);
      if(!batch)throw Error('missing_batch');
      const added=new Blob([JSON.stringify(batch)]).size+1;
      if(added+overhead>max)throw Error('batch_too_large');
      if(bytes+added>max || batches.length>=256) {
        yield packet('more');
        first=i;batches=[];bytes=overhead;
      }
      batches.push(batch);bytes+=added;
    }
    yield packet(s.reason);
  }
  return {binding,knownSales,shards,normalize,limits};
})();
if(typeof module!=='undefined')module.exports=MercadoTerm;
