/* Run with Node, or inject navigationSource into a V8 unit-test context. */
if (typeof navigationSource === 'undefined') {
  var navigationSource = require('fs').readFileSync(require('path').join(__dirname, '../static/diagnostic_navigation.js'), 'utf8');
}
var navigationTestResult = (function () {
  function check(value, message) { if (!value) throw new Error(message); }
  function environment(build, storage, hash, blockerIDs, errorContext) {
    var events = {}, windowEvents = {}, scrolled = [], focused = [];
    var group = {id: 'diagnostic-group-2', tagName: 'DETAILS', open: false, parentElement: null};
    var card = {id: 'diagnostic-source', tagName: 'DETAILS', open: false, parentElement: group};
    var target = {id: 'image-' + 'a'.repeat(24), parentElement: card,
      scrollIntoView: function () { scrolled.push(this.id); }, focus: function () { focused.push(this.id); },
      getBoundingClientRect: function () { return {top: 10}; }};
    card.matches=function(selector){return selector==='details.diagnostic';};
    card.style={};card.scrollIntoView=function(){check(card.open && group.open,'expand before scroll');scrolled.push(this.id);};
    card.querySelector=function(){return {id:'card-summary',focus:function(options){check(options.preventScroll,'focus must suppress scrolling');focused.push(this.id);}};};
    var summary = {id: 'correction-review', parentElement: null, scrollIntoView: target.scrollIntoView, focus: target.focus};
    var manual = {id:'diagnostic-'+ 'b'.repeat(24), parentElement:card, scrollIntoView:target.scrollIntoView, focus:target.focus};
    manual.style={};manual.matches=card.matches;manual.tagName='DETAILS';manual.open=false;
    manual.querySelector=function(){return {id:manual.id,focus:target.focus};};
    manual.getBoundingClientRect=function(){return {top:30};};
    var ready = {id:'recompile-module', parentElement:null, scrollIntoView:target.scrollIntoView, focus:target.focus};
    var feedback = {id:'selection-feedback',dataset:{errorTarget:target.id},parentElement:null,scrollIntoView:target.scrollIntoView,focus:target.focus};
    target.insertAdjacentElement=function(where,node){node.parentElement=card;};
    var list = {dataset: {buildId: build}, querySelectorAll: function (selector) {
      return selector === 'details.diagnostic, details.diagnostic-group' ? [card,group] : selector === 'img' ? [] : [target]; }};
    var section = {querySelector: function () { return target; }};
    var document = {getElementById: function (id) { return id === 'diagnostic-list' ? list : id === target.id ? target : id === summary.id ? summary : id === manual.id ? manual : id === ready.id ? ready : id === feedback.id && errorContext ? feedback : id === 'blocker-navigation' ? {textContent:JSON.stringify(blockerIDs || [])} : null; },
      querySelector: function () { return {getBoundingClientRect:function(){return {height:72};}}; },
      addEventListener: function (name, fn) { events[name] = fn; }, createElement: function () { return {}; }};
    var window = {location: {hash: hash || ''}, addEventListener: function (name, fn) { windowEvents[name] = fn; }};
    window.history={replaceState:function(a,b,hash){window.location.hash=hash;}};
    var sessionStorage = {getItem: function (key) { return storage[key] || null; }, setItem: function (key, value) { storage[key] = value; }};
    new Function('document', 'window', 'sessionStorage', navigationSource)(document, window, sessionStorage);
    events.DOMContentLoaded();
    return {card: card, group: group, target: target, manual: manual, events: events, windowEvents: windowEvents, window: window,
      scrolled: scrolled, focused: focused, submit: function (action) {
        var fields=[];
        events.submit({target: {getAttribute: function () { return '/corrections/'+build+'/'+action; },
          closest: function () { return section; }, appendChild: function (field) { fields.push(field); }}});
        return fields;
      }};
  }
  var storage = {}, first = environment('source',storage);
  first.card.open = true; first.submit('confirm');
  var saved = JSON.parse(storage['compiler-diagnostic-navigation:source']);
  check(saved.open['diagnostic-source'] === true, 'expanded state saved');
  check(saved.open['diagnostic-group-2'] === false, 'collapsed group state saved');
  check(Object.keys(saved).sort().join(',') === 'open,target', 'no authoritative selections stored');
  var returned = environment('source',storage,'#'+first.target.id);
  check(returned.card.open, 'expanded card restored');
  check(!returned.group.open, 'collapsed group restored before navigating');
  returned.submit('remove');
  var refreshFields = returned.submit('refresh');
  check(refreshFields[0].name === 'navigation' && refreshFields[0].value === returned.target.id, 'refresh sends presentation target');
  var compiled = environment('child',storage);
  check(!compiled.card.open, 'source disclosure state never copied to child');
  var count = Object.keys(storage).length; compiled.submit('recompile');
  check(Object.keys(storage).length === count, 'recompile does not save child navigation');
  var changed = environment('source',storage); changed.card.open=false; changed.window.location.hash='#'+changed.target.id;
  changed.windowEvents.hashchange();
  check(changed.scrolled[0] === changed.card.id && changed.focused[0] === 'card-summary', 'Change selection positions heading rather than source label');
  check(changed.card.open && changed.focused.length === 1, 'change link expands and focuses its card');
  changed.card.open=false;
  var prevented=false;
  changed.events.click({target:{closest:function(){return {pathname:undefined,origin:undefined,hash:changed.window.location.hash};}},
    preventDefault:function(){prevented=true;}});
  check(prevented && changed.card.open, 'same-fragment Change link reopens a collapsed card');
  var fallback = environment('new-evidence',storage,'#image-'+ 'b'.repeat(24));
  var imageID='image-'+ 'a'.repeat(24), manualID='diagnostic-'+ 'b'.repeat(24);
  var guided=environment('guided',{},'#'+imageID,[imageID,manualID]);
  function nextIssue() { guided.events.click({target:{closest:function(){return {hash:'#'+imageID,hasAttribute:function(){return true;}};}},preventDefault:function(){}}); }
  nextIssue(); check(guided.window.location.hash==='#'+manualID,'next opens independent manual blocker');
  check(guided.scrolled[0]===manualID,'Next unresolved positions destination diagnostic');
  check(guided.manual.open && guided.focused.indexOf(manualID)>=0,'manual details itself opens and its summary receives focus');
  nextIssue(); check(guided.window.location.hash==='#'+imageID,'next wraps to earlier source issue');
  var start=environment('guided-start',{},'',[imageID,manualID]);
  start.events.click({target:{closest:function(){return {hash:'#'+imageID,hasAttribute:function(){return true;}};}},preventDefault:function(){}});
  check(start.window.location.hash==='#'+imageID,'initial next action does not skip the first blocker');
  var priority=environment('priority-start',{},'',[manualID,imageID]);
  function priorityNext() { priority.events.click({target:{closest:function(){return {hash:'#'+manualID,hasAttribute:function(){return true;}};}},preventDefault:function(){}}); }
  priorityNext();check(priority.window.location.hash==='#'+manualID,'first next follows server priority even when image is nearer viewport');
  priorityNext();check(priority.window.location.hash==='#'+imageID,'operator can continue past manual-only blocker');
  priorityNext();check(priority.window.location.hash==='#'+manualID,'priority navigation preserves wraparound');
  var complete=environment('ready',{},'#recompile-module');
  var rejected=environment('source',storage,'',[],true);
  return Promise.resolve().then(function () {
    check(returned.card.style.scrollMarginTop === '88px', 'containing heading clears sticky toolbar');
    check(returned.scrolled[0] === returned.card.id && returned.focused[0] === 'card-summary', 'automatic source-target restoration uses containing heading');
    check(returned.scrolled.length === 1, 'one restoration after image readiness');
    check(returned.group.open, 'fragment restoration opens containing priority group');
    check(compiled.scrolled.length === 0, 'new result starts at top');
    check(fallback.scrolled[0] === 'correction-review', 'missing target uses review fallback');
    check(complete.focused[0] === 'recompile-module','readiness focuses explicit recompile button without submission');
    check(rejected.focused[0] === 'selection-feedback' && rejected.card.open,'rejected action feedback stays visible in its source context');
    return 'navigation JavaScript checks passed';
  });
}());
