(() => {
  'use strict';
  // Real totals from didigago.com. Loaded with the page, then refreshed every 30 seconds while it is open.
  // If they can't be read, the screen stays hidden (or keeps the last real numbers).
  const box = document.getElementById('live-count');
  const partners = document.getElementById('partner-live');
  if (!box) return;
  const cells = [...box.querySelectorAll('[data-live]')];
  function refresh() {
    if (document.visibilityState !== 'visible') return;
    fetch('https://didigago.com/api/live', { cache: 'no-store', credentials: 'omit' })
      .then(response => (response.ok ? response.json() : Promise.reject(new Error(response.status))))
      .then(data => {
        if (partners && Number.isInteger(data.bosses)) {
          partners.querySelector('[data-live-partners]').textContent = data.bosses.toLocaleString('en-US');
          partners.querySelector('[data-live-partners-label]').textContent = `${data.bosses === 1 ? 'business' : 'businesses'} we’re fulfilling orders with`;
          partners.hidden = false;
        }
        if (!cells.every(cell => Number.isInteger(data[cell.dataset.live]))) return;
        cells.forEach(cell => { cell.textContent = data[cell.dataset.live].toLocaleString('en-US'); });
        box.hidden = false;
      })
      .catch(() => {});
  }
  refresh();
  setInterval(refresh, 30000);
  document.addEventListener('visibilitychange', refresh);
})();
