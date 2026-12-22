'use strict';
globalThis.SheinTerm = (() => {
  const limits = {bytes:19*1024*1024, delay:700, stalls:3, idle:120000, target:30};
  const normalize = s => s.trim().replace(/\s+/g,' ').toLowerCase();
  // The visible URL identifies only the storefront and query. It never authorizes a round.
  function homeQuery(raw){
    try{
      const url=new URL(raw);
      const path=/^\/pdsearch\/([^/]+)\/?$/i.exec(url.pathname);
      if(url.origin!=='https://us.shein.com'||url.username||url.password||!path||
         /^#codex-/i.test(url.hash)||['page','page_num'].some(k=>url.searchParams.getAll(k).some(p=>p!=='1')))return null;
      const query=normalize(decodeURIComponent(path[1]));
      return query&&query.length<=512?query:null;
    }catch{return null;}
  }
  function binding(raw) {
    try {
      const url=new URL(raw);
      const path=/^\/pdsearch\/([^/]+)\/?$/i.exec(url.pathname);
      const start=/^#codex-term=([a-f0-9]{64})~([^~]+)~(\d+)(?:~remaining=(\d+)~seen=([0-9,]*))?(?:~viewport=(\d+))?(~homepage)?(?:~anchor=([0-9,]+)(?:~at=(\d+))?)?(?:~sort=(popular|rated|recommend))?$/.exec(url.hash);
      const ack=/^#codex-term-ack=([a-f0-9]{64})~(\d+)~(.+)$/.exec(url.hash);
      if(url.origin!=='https://us.shein.com' || url.username || url.password || !path || !(start||ack))return null;
      const query=decodeURIComponent(start?start[2]:ack[3]);
      const offset=Number(start?start[3]:ack[2]);
      if(!Number.isSafeInteger(offset) || normalize(decodeURIComponent(path[1]))!==normalize(query))return null;
      const remaining=start?.[4] ? Number(start[4]) : limits.target;
      if(!Number.isSafeInteger(remaining)||remaining<1||remaining>limits.target)return null;
      const viewport=start?.[6]===undefined?null:Number(start[6]);
      if(viewport!==null && (!Number.isSafeInteger(viewport)||viewport>2147483647||start[4]))return null;
      const fullPage=!!start?.[7];
      const anchor=start?.[8]?.split(',') || [];
      if(fullPage && (start[4] || (offset>0 && (!viewport || !anchor.length)) ||
        (!offset && (viewport!==null || anchor.length))))return null;
      const anchorY=start?.[9]===undefined?null:Number(start[9]);
      if(anchorY!==null && (!Number.isSafeInteger(anchorY) || anchorY>=viewport))return null;
      if(anchor.length && (!fullPage || anchor.length>8 || anchor.some(id=>!/^\d{1,24}$/.test(id))))return null;
      if((ack || fullPage || viewport!==null) && ['page','page_num'].some(k=>url.searchParams.getAll(k).some(p=>p!=='1')))return null;
      if(start?.[10] && (!fullPage || start[10]==='recommend'))return null;
      return {...(start?.[10]?{sort:start[10]}:{}),fullPage,viewport,anchor,anchorY,id:(start||ack)[1],query,offset,ack:!!ack,remaining,seen:start?.[5]?.split(',') || []};
    } catch {return null;}
  }
  function knownSales(text) {
    if(typeof text!=='string'||text.length>100)return false;
    const m=/^\s*(\+)?\s*(\d{1,3}(?:,\d{3})+|\d+(?:\.\d{1,2})?)\s*(k)?\s*(\+)?\s+sold\s*$/i.exec(text);
    return !!m && !(m[1]&&m[4]) && (!m[2].includes('.')||!!m[3]) &&
      Number(m[2].replaceAll(',',''))*(m[3]?1000:1)<=1e9;
  }
  async function* shards(s,read,max=limits.bytes) {
    let first=s.offset,batches=[];
    const packet=(reason)=>({operation:'search_term_save',data:{term_id:s.id,first_batch:first,batches,reason,final_count:first+batches.length,
      ...((reason==='read_failure' || reason==='timeout') && s.diagnostic ? {diagnostic:s.diagnostic} : {})}});
    let bytes=new Blob([JSON.stringify(packet('read_failure'))]).size+(s.diagnostic?512:32);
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
  return {homeQuery,binding,knownSales,shards,normalize,limits};
})();
if(typeof module!=='undefined')module.exports=SheinTerm;
