// Evaluate with sourceExportSource set to static/source_export.js.
(async function () {
  function check(value, message) { if (!value) throw new Error(message); }
  function environment(fetch) {
    const events = {}, attributes = {}, button = {disabled: false};
    const status = {textContent: ''}, download = {hidden: true}, navigations = [];
    const form = {
      action: '/source-export/origin',
      querySelector: selector => selector === 'button' ? button : selector.includes('status') ? status : download,
      addEventListener: (name, callback) => { events[name] = callback; },
      setAttribute: (key, value) => { attributes[key] = value; },
      removeAttribute: key => { delete attributes[key]; }
    };
    const document = {
      addEventListener: (name, callback) => { events[name] = callback; },
      querySelectorAll: () => [form]
    };
    const window = {location: {href: 'http://localhost/corrections/origin', origin: 'http://localhost',
      assign: url => navigations.push(url)}};
    new Function('document', 'window', 'fetch', 'FormData', sourceExportSource)(document, window, fetch, function () {});
    events.DOMContentLoaded();
    return {button, status, download, attributes, navigations, submit: () => events.submit({preventDefault() {}})};
  }
  const response = (ok, data, contentType = 'application/json') => ({ok, headers: {get: () => contentType}, json: async () => data});
  let resolve, requests = 0, requestOptions;
  const ui = environment((url, options) => {
    requests++;requestOptions = options;
    return new Promise(done => { resolve = done; });
  });
  const pending = ui.submit();
  check(ui.button.disabled && ui.attributes['aria-busy'] === 'true', 'disable submissions immediately');
  check(ui.status.textContent.includes('Generating revised source package'), 'show processing before the request completes');
  await ui.submit();
  check(requests === 1, 'duplicate submit must not start another export');
  check(requestOptions.headers.Accept === 'application/json' && requestOptions.method === 'POST', 'use the guarded POST endpoint');
  resolve(response(true, {download_url: '/source-export/origin/' + 'a'.repeat(32)}));
  await pending;
  check(!ui.button.disabled && !ui.attributes['aria-busy'], 'reenable controls after attachment generation');
  check(ui.navigations.length === 1 && !ui.download.hidden, 'start download and retain a retry link');
  check(ui.status.textContent.includes('ready'), 'announce completion');
  const failure = environment(async () => response(false, {error: 'Source export failed: A file could not be read or written.'}));
  await failure.submit();
  check(failure.status.textContent.includes('file could not be read or written'), 'show the filesystem-specific error');
  check(!failure.button.disabled && failure.download.hidden && !failure.navigations.length, 'error releases controls without download');
  const expired = environment(async () => response(false, {}, 'text/html'));
  await expired.submit();
  check(expired.status.textContent.includes('Refresh this page') && !expired.button.disabled, 'stale authorization allows refresh');
  const network = environment(async () => { throw new Error('Connection interrupted'); });
  await network.submit();
  check(network.status.textContent === 'Connection interrupted' && !network.button.disabled, 'network error releases controls');
  const unsafe = environment(async () => response(true, {download_url: 'https://example.org/private'}));
  await unsafe.submit();
  check(!unsafe.navigations.length && unsafe.download.hidden, 'never redirect to a foreign download origin');
  return 'source export JavaScript checks passed';
}());
