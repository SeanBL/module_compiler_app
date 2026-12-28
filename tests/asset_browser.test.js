/* Dependency-free DOM/window test; this does not assert rendered browser performance. */
if (typeof browserSource === 'undefined') var browserSource = require('fs').readFileSync(require('path').join(__dirname,'../static/asset_browser.js'),'utf8');
var assetBrowserTestResult = (async function () {
  function check(ok, message) { if (!ok) throw Error(message); }
  class Element {
    constructor() { this.value=''; this.children=[]; this.events={}; this.style={}; this.classList={add(){},remove(){}}; this.clientWidth=1000;this.clientHeight=600;this.scrollTop=0; }
    append(...items) { this.children.push(...items); }
    replaceChildren() { this.children=[]; }
    addEventListener(name,fn) { this.events[name]=fn; }
    querySelectorAll() { return this.children; }
  }
  const elements={}, waiting=[], requested=[];
  const entries=Array.from({length:1100},(_,n)=>({id:String(n),filename:'Image '+n,relative_path:(n%2?'nested/':'')+'Image '+n,folder:n%2?'nested':'.',source:n%3?'shared':'uploaded',supported:true,visual:n,name_score:0}));
  const document={getElementById(id){return elements[id]||(elements[id]=new Element());},createElement(){return new Element();}};
  document.getElementById('asset-data').textContent=JSON.stringify(entries);
  document.getElementById('asset-context').textContent=JSON.stringify({csrf:'token',revision:0,inspect:'/ENTRY',ranked:true});
  document.getElementById('asset-size').value='180';
  let concurrent=0, peak=0, requests=0, resized, failures=0;
  const fetch=(url)=>{requested.push(url);requests++;concurrent++;peak=Math.max(peak,concurrent);return new Promise((resolve,reject)=>waiting.push(()=>{concurrent--;if(failures>0){failures--;reject(Error('Canceled or failed'));return;}resolve({ok:true,json:async()=>({candidate:'candidate',url:'/raster'})});}));};
  new Function('document','fetch','URLSearchParams','ResizeObserver','requestAnimationFrame','cancelAnimationFrame','AbortController','setTimeout','clearTimeout',browserSource)(document,fetch,URLSearchParams,class {constructor(fn){resized=fn;}observe(){}},fn=>{fn();return 1;},()=>{},AbortController,setTimeout,clearTimeout);
  const space=elements['asset-space'], gallery=elements['asset-gallery'];
  check(space.children.length<=50,'initial DOM bounded');check(peak===3,'three concurrent requests maximum');
  check(Number.parseInt(space.style.height)>50000,'full collection scroll height');
  resized(); // Reuse pending jobs across a new generation before any response.
  for(let turn=0;turn<100;turn++){while(waiting.length)waiting.shift()();await new Promise(r=>setTimeout(r,0));}
  check(space.children.every(e=>e.children[0].src),'same-window rerender recovers all queued previews');
  const stale=space.children.map(e=>e.children[0]);
  stale.forEach(img=>{img.src='';});
  const requestStart=requested.length;
  gallery.scrollTop=50000;gallery.events.scroll();
  check(requested[requestStart]==='/945','viewport requests precede earlier overscan rows');
  check(space.children.length<=50,'scrolled DOM bounded');
  check(space.children.some(e=>e.children[1].textContent.includes('Image 9')),'far rows accessible');
  for(let turn=0;turn<100;turn++){while(waiting.length)waiting.shift()();await new Promise(r=>setTimeout(r,0));}
  check(stale.every(img=>!img.src),'stale preview responses do not update obsolete gallery');
  const loaded=requests;gallery.events.scroll();await new Promise(r=>setTimeout(r,0));
  check(requests===loaded,'revisiting window reuses preview cache');
  elements['asset-source'].value='uploaded';elements['asset-source'].events.input();
  check(elements['asset-count'].textContent.startsWith('367 assets'),'source filter count');
  elements['asset-folder'].value='nested';elements['asset-folder'].events.input();
  check(elements['asset-count'].textContent.startsWith('183 assets'),'nested folder filter');
  elements['asset-search'].value='nothing matches';elements['asset-search'].events.input();
  check(space.children.length===0 && elements['asset-count'].textContent.includes('no matching assets'),'empty state');
  elements['asset-clear'].onclick();check(elements['asset-count'].textContent.startsWith('1,100 assets'),'clear restores all assets');
  elements['asset-size'].value='260';resized();check(space.children.length<=40,'larger thumbnails recompute bounded rows');
  gallery.scrollTop=20000;gallery.events.scroll();
  gallery.scrollTop=40000;gallery.events.scroll();
  elements['asset-size'].value='180';resized();
  elements['asset-search'].value='Image 8';elements['asset-search'].events.input();
  failures=2; // Simulate cancellation/network failure while current cards wait.
  for(let turn=0;turn<100;turn++){while(waiting.length)waiting.shift()();await new Promise(r=>setTimeout(r,0));}
  check(space.children.every(e=>e.children[0].src),'visible cards recover after rapid scroll, resize, filter and failures');
  elements['asset-clear'].onclick();
  for(let turn=0;turn<100;turn++){while(waiting.length)waiting.shift()();await new Promise(r=>setTimeout(r,0));}
  check(space.children.every(e=>e.children[0].src),'previously deferred assets can be requested again');
  failures=200;
  elements['asset-search'].value='Image 10';elements['asset-search'].events.input();
  for(let turn=0;turn<100;turn++){while(waiting.length)waiting.shift()();await new Promise(r=>setTimeout(r,0));}
  check(space.children.some(e=>e.children[1].textContent.includes('preview unavailable')),'exhausted failures show unavailable state');
  failures=0;resized();
  for(let turn=0;turn<100;turn++){while(waiting.length)waiting.shift()();await new Promise(r=>setTimeout(r,0));}
  check(space.children.every(e=>e.children[0].src),'failed jobs are requestable again');
  check(elements['asset-count'].textContent.includes('assets'),'formatted result count remains readable');
  space.children[0].onclick();
  check(elements['asset-use'].disabled,'inspection starts with confirmation disabled');
  for(let turn=0;turn<100;turn++){while(waiting.length)waiting.shift()();await new Promise(r=>setTimeout(r,0));}
  check(elements['asset-use'].disabled,'server evidence alone waits for preview load');
  elements['asset-large'].onload();
  check(!elements['asset-use'].disabled && elements['asset-candidate'].value==='candidate','loaded verified evidence enables explicit confirmation');
  resized();check(space.children[0].className.includes('candidate-selected'),'inspection selection survives remount');
  return {entries:1100,peakRequests:peak,maxObservedTiles:50,result:'virtualization/filter/cache/stale-response checks passed'};
}());
