/* Lazy storage disclosure only; no browser-rendered performance claim. */
var buildStorageTestResult = (async function () {
  let ready, toggle, requests=0, mounted=0;
  const details={open:false,addEventListener(name,fn){toggle=fn;}};
  const host={replaceChildren(...children){mounted=children.length;}};
  const document={addEventListener(name,fn){ready=fn;},getElementById(id){return id==='build-storage'?details:host;}};
  new Function('document','fetch','DOMParser',storageSource)(document,async()=>{requests++;return {ok:true,text:async()=>'<section></section>'};},class {parseFromString(){return {querySelector(){return {childNodes:[1,2]};}};}});
  ready();if(requests)throw Error('ordinary rendering scanned storage');
  await toggle();if(requests)throw Error('closed panel scanned storage');
  details.open=true;await toggle();if(requests!==1 || mounted!==2)throw Error('storage summary did not load');
  details.open=false;await toggle();details.open=true;await toggle();if(requests!==1)throw Error('reopening unnecessarily rescanned storage');
  return 'lazy storage disclosure checks passed';
}());
