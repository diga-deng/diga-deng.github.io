(() => {
  'use strict';
  // Real totals from didigago.com, loaded with the page. If they can't be read, nothing is shown.
  const box = document.getElementById('live-count');
  if (!box) return;
  fetch('https://didigago.com/api/live', { cache: 'no-store', credentials: 'omit' })
    .then(response => (response.ok ? response.json() : Promise.reject(new Error(response.status))))
    .then(data => {
      const cells = [...box.querySelectorAll('[data-live]')];
      if (!cells.every(cell => Number.isInteger(data[cell.dataset.live]))) return;
      cells.forEach(cell => { cell.textContent = data[cell.dataset.live].toLocaleString('en-US'); });
      box.hidden = false;
    })
    .catch(() => {});
})();
