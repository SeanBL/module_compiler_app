document.addEventListener('DOMContentLoaded', function () {
  document.querySelectorAll('form[data-source-export]').forEach(function (form) {
    const button = form.querySelector('button');
    const status = form.querySelector('[data-source-export-status]');
    const download = form.querySelector('[data-source-export-download]');
    let pending = false;
    form.addEventListener('submit', async function (event) {
      event.preventDefault();
      if (pending) return;
      pending = true;
      button.disabled = true;
      form.setAttribute('aria-busy', 'true');
      download.hidden = true;
      status.textContent = 'Generating revised source package. Please wait…';
      try {
        const response = await fetch(form.action, {
          method: 'POST', body: new FormData(form), headers: {Accept: 'application/json'}
        });
        if (!(response.headers.get('Content-Type') || '').includes('application/json')) {
          throw new Error('Source export could not complete. Refresh this page and try again.');
        }
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || 'Source export could not complete. Refresh this page and try again.');
        // Only the opaque, same-origin download URL is exposed to the browser.
        const url = new URL(result.download_url, window.location.href);
        if (url.origin !== window.location.origin || !url.pathname.startsWith('/source-export/')) {
          throw new Error('The download could not be opened. Refresh this page and try again.');
        }
        download.href = url.href;
        download.hidden = false;
        status.textContent = 'Revised source package ready. Starting download.';
        window.location.assign(url.href);
      } catch (error) {
        status.textContent = error.message || 'Source export could not complete. Try again.';
      } finally {
        pending = false;
        button.disabled = false;
        form.removeAttribute('aria-busy');
      }
    });
  });
});
