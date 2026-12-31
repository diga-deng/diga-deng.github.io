(() => {
  'use strict';
  const root = document.querySelector('[data-world]');
  if (!root) return;
  const base = 'https://diga-visitor-map.leafy-ocean-6866.chatgpt.site';
  const detail = root.hasAttribute('data-details');
  // Optional, first-party browser count. No identifier until the visitor opts in.
  const blocked = navigator.doNotTrack === '1' || window.doNotTrack === '1' || navigator.globalPrivacyControl === true;
  const browserKey = 'diga:visitor-browser:v1';
  const choiceKey = 'diga:visitor-opt-in:v1';
  function browserForMonth() {
    try {
      if (blocked || localStorage.getItem(choiceKey)!=='yes') return;
      const month = new Date().toISOString().slice(0,7);
      let id = localStorage.getItem(browserKey) || '';
      if (!id.startsWith(month + '/') || id.length !== 44) {
        id = month + '/' + crypto.randomUUID();
        localStorage.setItem(browserKey,id);
      }
      return id.slice(8);
    } catch (_) { return; }
  }
  if (detail) {
    const choice = root.querySelector('[data-opt-in]');
    const note = root.querySelector('[data-choice-note]');
    if (choice && note) {
      const unavailable = () => {
        choice.disabled = true;
        choice.checked = false;
        note.textContent = 'This browser has disabled optional counting.';
      };
      try {
        if (blocked) {
          unavailable();
        } else {
          choice.checked = localStorage.getItem(choiceKey)==='yes';
          choice.addEventListener('change',()=>{
            try {
              if (choice.checked) {
                localStorage.setItem(choiceKey,'yes');
                note.textContent = 'Enabled for future homepage visits.';
              } else {
                localStorage.removeItem(choiceKey);
                localStorage.removeItem(browserKey);
                note.textContent = 'Disabled. The local identifier has been removed.';
              }
            } catch (_) { unavailable(); }
          });
        }
      } catch (_) { unavailable(); }
    }
  }
  const placesURL = new URL('visits/snapshot.json', document.currentScript.src);
  const get = sel => root.querySelector(sel);
  const fmt = n => n.toLocaleString('en-US');
  const names = typeof Intl.DisplayNames === 'function' ? new Intl.DisplayNames(['en'], {type: 'region'}) : null;
  const nameOf = c => c === 'XX' ? 'Location unavailable' : (names?.of(c) || c);
  const element = (type, text) => {
    const el = document.createElement(type);
    if (text != null) el.textContent = text;
    return el;
  };
  const number = n => n == null || n === '' ? NaN : Number(n);
  function normalize(data) {
    if (!Array.isArray(data.places)) return;
    const countries = new Map();
    let sum = 0;
    for (const place of data.places) {
      const views = number(place.views ?? place.count ?? place.pageViews);
      if (!Number.isSafeInteger(views) || views <= 0) return;
      const country = /^[A-Z]{2}$/.test(place.country) ? place.country : 'XX';
      const city = String(place.city || '').trim();
      const region = String(place.region || '').trim();
      if (!countries.has(country)) countries.set(country,{country,views:0,places:[]});
      const group = countries.get(country);
      group.views += views;
      sum += views;
      group.places.push({city,region,views,lat:number(place.lat ?? place.latitude),lon:number(place.lon ?? place.lng ?? place.longitude)});
    }
    const total = number(data.pageViews ?? data.totalViews ?? data.total ?? data.views ?? sum);
    if (sum !== total || total < 289) return;
    const groups = [...countries.values()].sort((a,b)=>b.views-a.views);
    return {groups,total,count:groups.filter(g=>g.country!=='XX').length};
  }
  let displayed = 0;
  let live = false;
  function show(data, isLive) {
    const state = normalize(data);
    if (!state || state.total < displayed || (live && !isLive)) return;
    displayed = state.total;
    live = isLive;
    get('[data-views]').textContent = fmt(state.total);
    get('[data-countries]').textContent = fmt(state.count);
    get('[data-stamp]').textContent = isLive ? 'All-time views' : 'Through ' + new Date(data.through+'T12:00:00Z').toLocaleDateString('en-US',{timeZone:'UTC',month:'short',day:'numeric',year:'numeric'});
    const points = get('[data-points]');
    const list = get('[data-list]');
    const pins = new Map();
    // An initial snapshot and the API can finish after someone starts reading.
    // Reuse the actual details and summary nodes, including their open/focus state.
    const existing = new Map();
    const focused = list?.contains(document.activeElement) ? document.activeElement : null;
    if (list) for (const item of list.querySelectorAll('details')) {
      const summary = item.querySelector('summary');
      existing.set(item.dataset.country || summary.querySelector('span').textContent, item);
    }
    let pos = 0;
    for (const g of state.groups) {
      const cities = new Map();
      for (const p of g.places) {
        const key = p.city ? [p.city, p.region].filter(Boolean).join(', ') : (p.region ? p.region + ' · city unavailable' : 'City unavailable');
        cities.set(key,(cities.get(key)||0)+p.views);
        if (!p.city || !(Math.abs(p.lat)<=86 && p.lat>=-64 && Math.abs(p.lon)<=180)) continue;
        const xy = [(180+Math.round(p.lon))*3,(86-Math.round(p.lat))*3];
        const k = xy.join('/');
        if (!pins.has(k)) pins.set(k,{xy,views:0,labels:new Set()});
        const pin = pins.get(k);
        pin.views += p.views;
        pin.labels.add(p.city);
      }
      if (!list) continue;
      const name = nameOf(g.country);
      const item = existing.get(g.country) || existing.get(name) || element('details');
      item.dataset.country = g.country;
      const label = item.querySelector('summary') || element('summary');
      label.replaceChildren(element('span',name),element('b',fmt(g.views)));
      if (!label.parentNode) item.append(label);
      while (label.nextElementSibling) label.nextElementSibling.remove();
      if (g.country !== 'XX') {
        for (const [city,n] of [...cities].sort((a,b)=>b[1]-a[1])) {
          const row = element('div');
          row.append(element('span',city),element('b',fmt(n)));
          item.append(row);
        }
      } else item.append(element('p','These views had no country information.'));
      const before = list.children[pos++] || null;
      if (item !== before) list.insertBefore(item,before);
    }
    if (list) while (list.children.length > pos) list.lastElementChild.remove();
    if (focused?.isConnected && focused !== document.activeElement) focused.focus({preventScroll:true});
    if (pins.size) {
      points.replaceChildren();
      for (const pin of [...pins.values()].sort((a,b)=>b.views-a.views)) {
        const dot = document.createElementNS('http://www.w3.org/2000/svg','circle');
        dot.setAttribute('cx',String(pin.xy[0]));
        dot.setAttribute('cy',String(pin.xy[1]));
        dot.setAttribute('r',String((detail ? 4 : 6) + Math.log2(pin.views)*1.3));
        const title = document.createElementNS(dot.namespaceURI,'title');
        title.textContent = [...pin.labels].join(' · ') + ' — ' + fmt(pin.views) + (pin.views===1?' view':' views');
        dot.append(title);
        points.append(dot);
      }
    }
    const estimate = get('[data-estimate]');
    if (estimate && isLive && Number.isSafeInteger(data.uniqueBrowsers) && data.uniqueBrowsers>0 &&
        /^\d{4}-\d{2}-\d{2}$/.test(data.uniqueSince)) {
      estimate.textContent = fmt(data.uniqueBrowsers) + (data.uniqueBrowsers===1?' opted-in browser':' opted-in browsers') + ' since ' + data.uniqueSince + ' (UTC)';
      estimate.hidden = false;
    }
  }
  async function read(url, isLive) {
    const controller = new AbortController();
    const timer = setTimeout(()=>controller.abort(),7500);
    try {
      const response = await fetch(url,{credentials:'omit',referrerPolicy:'no-referrer',signal:controller.signal,cache:'no-store'});
      if (response.ok) show(await response.json(), isLive);
    } catch (_) { /* The dated map is embedded in the HTML. */ }
    finally {clearTimeout(timer);}
  }
  if (detail) read(placesURL,false);
  const updateMap = () => read(base+'/api/stats',true);
  updateMap();
  if (detail) return;
  // Read-only previews, privacy opt-outs, and the statistics page never count.
  if (location.origin !== 'https://diga-deng.github.io' ||
      navigator.doNotTrack === '1' || window.doNotTrack === '1' ||
      navigator.globalPrivacyControl === true) return;
  const id = crypto.randomUUID();
  const browserId = browserForMonth();
  async function record(attempt = 0) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch(base + '/api/visit', {
        method: 'POST', mode: 'cors', credentials: 'omit', referrerPolicy: 'origin',
        headers: { 'Content-Type': 'text/plain' }, body: JSON.stringify({ id, browserId }),
        signal: controller.signal, keepalive: true
      });
      if (!response.ok) throw new Error('Statistics unavailable');
      updateMap();
    } catch (_) {
      // Reuse the event ID: a timed-out request must not double-count.
      if (attempt === 0) setTimeout(() => record(1), 2000);
    } finally { clearTimeout(timeout); }
  }
  record();
})();

