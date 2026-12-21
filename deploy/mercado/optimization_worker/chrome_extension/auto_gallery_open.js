'use strict';
(() => {
  function create(limit=3) {
    if (!Number.isSafeInteger(limit) || limit<1 || limit>5) throw Error('invalid_retry_limit');
    let failures=0;
    return {exhausted:()=>failures>=limit,reset:()=>{failures=0},open:async operation=>{
      if(failures>=limit)throw Error('retry_exhausted');
      try {const value=await operation();failures=0;return value;}catch(error){failures++;throw error;}
    }};
  }
  globalThis.AutoGalleryOpen={create};if(typeof module!=='undefined')module.exports={create};
})();
