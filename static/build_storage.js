/* Inventory runs only on explicit disclosure, never during ordinary page rendering. */
document.addEventListener('DOMContentLoaded', function () {
  const details = document.getElementById('build-storage');
  if (!details) return;
  let loaded = false;
  details.addEventListener('toggle', async function () {
    if (!details.open || loaded) return;
    loaded = true;
    const host = document.getElementById('build-storage-content');
    try {
      const response = await fetch('/storage');
      if (!response.ok) throw Error('Unavailable');
      const parsed = new DOMParser().parseFromString(await response.text(), 'text/html');
      host.replaceChildren(...Array.from(parsed.querySelector('section.card').childNodes));
    } catch (_) { loaded = false; } // Keep the ordinary storage-page link available.
  });
});
