'use strict';
// The popup identifies the round only after Chrome has selected the sort.
globalThis.SheinSortControls=(()=>{
  const mode='marker-sort-v1';
  let checked;
  function check(m,env){
    const {id,query,code,offset}=m;
    const norm=SheinTerm.normalize;
    const b=SheinTerm.binding(location.href);
    if(m.document_id && m.document_id!==env.documentId)throw Error('document_changed');
    if(!b?.fullPage||!b.sort||b.id!==id||b.sort!==code||b.query!==query||b.offset!==offset||
      document.hidden)throw Error('sort_wrong_page');
    const headings=[...document.querySelectorAll('h1')].filter(SheinSort.visible)
      .map(n=>n.textContent.trim().match(/^search results for\s*["“]([^"”]+)["”]\s*$/i)).filter(Boolean);
    const value=env.visibleQuery();
    if((value&&norm(value)!==norm(query))||headings.length>1||
       (headings.length===1?norm(headings[0][1])!==norm(query):checked!==location.href))
      throw Error('sort_wrong_page');
    if(SheinSort.readSort(document)!==code)throw Error('sort_unconfirmed');
  }
  async function confirm(m,env){
    const {id,query,code}=m;
    const validate=()=>check(m,env);
    const proof=await SheinSort.confirm({id,code,query,offset:m.offset,resume:m.resume===true,validate,blocked:env.blocked,empty:env.empty});
    checked=location.href;
    return proof;
  }
  return {mode,check,confirm};
})();
