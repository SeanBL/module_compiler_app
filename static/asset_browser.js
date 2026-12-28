/* Bounded row window: total scroll height is independent of mounted nodes. */
(function () {
  'use strict';
  const data = JSON.parse(document.getElementById('asset-data').textContent);
  const context = JSON.parse(document.getElementById('asset-context').textContent);
  const get = id => document.getElementById('asset-' + id);
  const gallery = get('gallery'), space = get('space');
  let filtered = [], generation = 0, selection = 0, active = 0, queue = [], selectedEntry = null;
  const cache = new Map(), pending = new Map();
  let wanted = new Set();
  function request(entry, large, priority = 0) {
    const key = entry.id + ':' + large;
    if (cache.has(key)) return Promise.resolve(cache.get(key));
    if (pending.has(key)) { pending.get(key).priority = priority; return pending.get(key).promise; }
    const job = {entry, large, key, priority, attempts: 0};
    job.promise = new Promise((resolve, reject) => { job.resolve = resolve; job.reject = reject; });
    pending.set(key, job); queue.push(job);
    if (large) pump();
    return job.promise;
  }
  function finish(job, error, result) {
    if (pending.get(job.key) === job) pending.delete(job.key);
    if (error) job.reject(error); else { cache.set(job.key, result); job.resolve(result); }
  }
  function pump() {
    queue.sort((a,b) => Number(b.large)-Number(a.large) || a.priority-b.priority);
    while (active < 3 && queue.length) {
      const job = queue.shift();
      if (!job.large && !wanted.has(job.key)) { finish(job, Error('Deferred')); continue; }
      active++; job.attempts++;
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 15000);
      const body = new URLSearchParams({csrf: context.csrf, revision: context.revision, large: job.large ? '1' : '0'});
      fetch(context.inspect.replace('ENTRY', job.entry.id), {method: 'POST', body, signal: controller.signal})
        .then(async response => { const result = await response.json(); if (!response.ok) throw Error(result.error || 'Unavailable'); finish(job, null, result); })
        .catch(error => {
          if (!job.large && wanted.has(job.key) && job.attempts < 3) queue.push(job);
          else finish(job, error);
        }).finally(() => { clearTimeout(timeout); active--; pump(); });
    }
  }
  async function inspect(entry) {
    const ticket = ++selection;
    get('use').disabled = true; get('large').hidden = true;
    get('selected').textContent = entry.filename + '\n' + (entry.source === 'uploaded' ? 'Uploaded package' : 'Shared library') + (entry.folder && entry.folder !== '.' ? ' / ' + entry.folder : '');
    try {
      const result = await request(entry, true);
      if (ticket !== selection) return;
      const image = get('large'); image.onload = () => { if (ticket === selection) get('use').disabled = false; };
      image.src = result.url; image.hidden = false;
      get('candidate').value = result.candidate;
    } catch (error) { if (ticket === selection) get('selected').textContent = error.message; }
  }
  function render() {
    const epoch = ++generation;
    const size = Number(get('size').value), cell = size + 16, height = size + 84;
    const columns = Math.max(1, Math.floor(gallery.clientWidth / cell));
    const first = Math.max(0, Math.floor(gallery.scrollTop / height) - 2);
    const last = Math.min(Math.ceil(filtered.length / columns), first + Math.ceil(gallery.clientHeight / height) + 5);
    space.style.height = Math.ceil(filtered.length / columns) * height + 'px';
    wanted = new Set(filtered.slice(first * columns, last * columns).map(e => e.id + ':false'));
    queue = queue.filter(job => {
      if (job.large || wanted.has(job.key)) return true;
      finish(job, Error('Deferred')); return false;
    });
    space.replaceChildren();
    for (let i = first * columns; i < Math.min(filtered.length, last * columns); i++) {
      const entry = filtered[i], button = document.createElement('button');
      button.type = 'button'; button.title = entry.relative_path; button.className = 'asset-tile' + (selectedEntry === entry.id ? ' candidate-selected' : ''); button.style.cssText = `position:absolute;left:${i % columns * cell}px;top:${Math.floor(i / columns) * height}px;width:${size}px;height:${height - 8}px`;
      const img = document.createElement('img'); img.width = size; img.height = size; img.alt = entry.filename; img.loading = 'eager';
      const label = document.createElement('span'); label.textContent = entry.filename + '\n' + (entry.source === 'uploaded' ? 'Uploaded package' : 'Shared library') + (entry.folder && entry.folder !== '.' ? ' / ' + entry.folder : '');
      button.append(img, label); space.append(button);
      if (!entry.supported) { label.textContent += ' (unsupported)'; button.disabled = true; continue; }
      button.onclick = () => { selectedEntry = entry.id; space.querySelectorAll('button').forEach(b => b.classList.remove('candidate-selected')); button.classList.add('candidate-selected'); inspect(entry); };
      const caption = label.textContent;
      label.textContent = caption + ' (loading)';
      img.onload = () => { if (epoch === generation) label.textContent = caption; };
      img.onerror = () => { if (epoch === generation) label.textContent = caption + ' (preview unavailable)'; };
      const row = Math.floor(i / columns), visibleStart = Math.floor(gallery.scrollTop / height);
      const visibleEnd = Math.floor((gallery.scrollTop + gallery.clientHeight - 1) / height);
      const priority = row < visibleStart ? visibleStart-row : row > visibleEnd ? row-visibleEnd : 0;
      request(entry, false, priority).then(result => { if (epoch === generation) img.src = result.url; }).catch(() => { if (epoch === generation) label.textContent = caption + ' (preview unavailable)'; });
    }
    pump();
  }
  function filter() {
    const query = get('search').value.toLowerCase(), source = get('source').value, folder = get('folder').value;
    filtered = data.filter(e => (!source || e.source === source) && (!folder || e.folder === folder) && e.relative_path.toLowerCase().includes(query));
    const mode = get('sort').value;
    filtered.sort((a,b) => (mode === 'visual' ? a.visual-b.visual : mode === 'name' ? b.name_score-a.name_score : 0) || (mode === 'folder' ? a.relative_path.localeCompare(b.relative_path) : a.filename.localeCompare(b.filename)) || a.id.localeCompare(b.id));
    get('count').textContent = filtered.length.toLocaleString('en-US') + ' assets' + (filtered.length ? '' : ' — no matching assets'); gallery.scrollTop = 0; render();
  }
  [...new Set(data.map(e => e.folder))].sort().forEach(folder => { const option = document.createElement('option'); option.value = folder; option.textContent = folder; get('folder').append(option); });
  get('sort').value = context.ranked ? 'visual' : context.reference ? 'name' : 'alpha';
  ['search','source','folder','sort'].forEach(id => get(id).addEventListener('input', filter));
  get('size').addEventListener('input', render);
  get('clear').onclick = () => { ['search','source','folder'].forEach(id => get(id).value = ''); filter(); };
  let frame; gallery.addEventListener('scroll', () => { cancelAnimationFrame(frame); frame = requestAnimationFrame(render); });
  new ResizeObserver(render).observe(gallery); filter();
}());
