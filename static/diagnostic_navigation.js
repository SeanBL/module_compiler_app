/* Presentation state only. The server owns all confirmation/revision state. */
(function () {
  'use strict';
  document.addEventListener('DOMContentLoaded', function () {
    var list = document.getElementById('diagnostic-list');
    if (!list) return; // In particular, never scroll away from a rejected POST.
    var build = list.dataset.buildId;
    var prefix = 'compiler-diagnostic-navigation:';
    var cards = Array.from(list.querySelectorAll('details.diagnostic, details.diagnostic-group'));
    var guidance = document.getElementById('blocker-navigation');
    var blockers = guidance ? JSON.parse(guidance.textContent) : [];
    function validTarget(id) {
      return /^(image|diagnostic)-[a-f0-9]{24}(-\d+)?$/.test(id) ||
        id === 'correction-review' || id === 'recompile-module';
    }
    function load(id) {
      try { return JSON.parse(sessionStorage.getItem(prefix + id) || 'null'); }
      catch (_) { return null; }
    }
    function openParents(target) {
      for (var node = target; node; node = node.parentElement) {
        if (node.tagName === 'DETAILS') node.open = true;
      }
    }
    function navigate(id) {
      var target = document.getElementById(id) || document.getElementById('correction-review');
      if (!target) return;
      // Source IDs retain navigation identity; their containing card owns presentation.
      if (/^(image|diagnostic)-/.test(id)) {
        for (var node = target; node; node = node.parentElement) {
          if (node.matches && node.matches('details.diagnostic')) { target = node; break; }
        }
      }
      openParents(target);
      var toolbar = document.querySelector && document.querySelector('.diagnostic-toolbar');
      if (toolbar && target.style) target.style.scrollMarginTop = (toolbar.getBoundingClientRect().height + 16) + 'px';
      var focus = target.tagName === 'DETAILS' ? target.querySelector('summary') : target;
      if (focus) focus.focus({preventScroll: true});
      // Layout is read after disclosure changes; final scrolling follows focus.
      target.scrollIntoView({block: 'start', behavior: 'auto'});
    }
    function hashTarget() {
      var id = window.location.hash.slice(1);
      return validTarget(id) ? id : null;
    }
    var saved = load(build);
    if (saved && saved.open) {
      cards.forEach(function (card) {
        if (Object.prototype.hasOwnProperty.call(saved.open, card.id)) card.open = saved.open[card.id];
      });
    }
    var feedback = document.getElementById('selection-feedback');
    if (feedback && feedback.dataset.errorTarget) {
      var context = document.getElementById(feedback.dataset.errorTarget);
      if (context) { openParents(context); context.insertAdjacentElement('afterend', feedback); }
    }
    var initial = feedback ? feedback.id : hashTarget() || (saved && saved.target);
    if (initial) {
      // Wait for owned preview dimensions once, avoiding repeated image-load jumps.
      var images = Array.from(list.querySelectorAll('img'));
      Promise.all(images.map(function (image) {
        if (image.complete) return Promise.resolve();
        return new Promise(function (resolve) {
          image.addEventListener('load', resolve, {once: true});
          image.addEventListener('error', resolve, {once: true});
        });
      })).then(function () { navigate(initial); });
    }
    window.addEventListener('hashchange', function () {
      var target = hashTarget();
      if (target) navigate(target);
    });
    document.addEventListener('click', function (event) {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button > 0) return;
      var link = event.target.closest && event.target.closest('a');
      if (!link || link.pathname !== window.location.pathname || link.origin !== window.location.origin) return;
      var id = (link.hash || '').slice(1);
      if (link.hasAttribute && link.hasAttribute('data-next-unresolved') && blockers.length) {
        var current = blockers.indexOf(hashTarget());
        if (current < 0) {
          id = blockers[0];
        } else {
          id = blockers[(current + 1) % blockers.length];
        }
      }
      if (!validTarget(id)) return;
      // Clicking the current fragment again emits no hashchange. Expand it
      // explicitly, including when the operator collapsed that card meanwhile.
      event.preventDefault();
      navigate(id);
      if (window.location.hash !== '#'+id) window.history.replaceState(null, '', '#'+id);
    });
    document.addEventListener('submit', function (event) {
      var form = event.target;
      var match = (form.getAttribute('action') || '').match(/\/corrections\/([A-Za-z0-9_-]+)\/(confirm|remove|refresh|recompile)$/);
      if (!match) return;
      if (match[2] === 'recompile') return; // A new compilation result starts at its top.
      var section = form.closest('.selection-slot');
      var target = section && section.querySelector('[data-navigation-target]');
      var id = target && target.id;
      if (!id) {
        var slot = form.querySelector('[name="slot"]');
        var existing = slot && document.getElementById('slot-' + slot.value);
        target = existing && existing.querySelector('[data-navigation-target]');
        id = target && target.id;
      }
      if (!id) {
        var previous = match[2] === 'refresh' && load(match[1]);
        if (previous && document.getElementById(previous.target)) id = previous.target;
      }
      if (!id) {
        var locations = Array.from(list.querySelectorAll('[data-navigation-target]'));
        locations.sort(function (a, b) { return Math.abs(a.getBoundingClientRect().top) - Math.abs(b.getBoundingClientRect().top); });
        id = locations.length ? locations[0].id : 'correction-review';
      }
      if (match[2] === 'refresh') {
        var navigation = document.createElement('input');
        navigation.type = 'hidden'; navigation.name = 'navigation'; navigation.value = id;
        form.appendChild(navigation);
      }
      var open = {};
      cards.forEach(function (card) { open[card.id] = card.open; });
      try { sessionStorage.setItem(prefix + match[1], JSON.stringify({target: id, open: open})); }
      catch (_) { /* Fragment redirects still work when storage is disabled. */ }
    });
  });
}());
