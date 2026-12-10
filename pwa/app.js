import { installUpdates } from '/pwa-update.js';
import { installCategories } from '/categories.js';
import { installBuying } from '/buy.js';
'use strict';
const $ = id => document.getElementById(id);
const state = {device: null, offline: false, catalog: null, health: null, tab: 'browse', limit: 24, legacyShortlist: [], history: null, historyRequest: 0, refreshRequest: 0};
const formatter = new Intl.NumberFormat('ro-RO', {maximumFractionDigits: 2, minimumFractionDigits: 2});
const money = (n, currency = 'RON') => `${formatter.format(n)} ${currency}`;
const stamp = value => value ? new Date(value).toLocaleString('en-GB', {timeZone: state.catalog?.timezone || 'Europe/Bucharest', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit'}) : 'Unavailable';
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const ago = value => {
  if (!value) return 'Unavailable';
  const minutes = Math.max(0, Math.floor((Date.now() - new Date(value).getTime()) / 60000));
  return minutes < 1 ? 'Just now' : minutes < 60 ? `${minutes}m ago` : minutes < 1440 ? `${Math.floor(minutes / 60)}h ago` : `${Math.floor(minutes / 1440)}d ago`;
};
function storageKey(name) { return `price-watch-${name}:${state.device}`; }
function notice(message) { $('notice').textContent = message; $('notice').hidden = !message; }
function watchLabel(id) { return state.catalog.watches.find(w => w.id === id)?.label || 'Other observations'; }
function externalURL(raw) {
  try { const url = new URL(raw); return url.protocol === 'https:' && ['emag.ro', 'www.emag.ro'].includes(url.hostname) && !url.username && !url.password ? url.href : null; } catch { return null; }
}
function renderProducts() {
  if (!state.catalog) return;
  const term = $('search').value.toLocaleLowerCase();
  const category = $('category').value;
  const hiddenIds = new Set(state.catalog.hidden || []);
  const showHidden = $('show-hidden').checked;
  const inAutobuy = $('in-autobuy').checked;
  let products = state.catalog.products.filter(p =>
    (showHidden || !hiddenIds.has(p.product_id)) &&
    (!inAutobuy || buying.targetFor(p.product_id)) &&
    (!category || p.watches.includes(category)) &&
    (!$('verified').checked || (category ? p.verified_watches.includes(category) : p.verified_watches.length)) &&
    `${p.name} ${p.seller || ''}`.toLocaleLowerCase().includes(term));
  const sort = $('sort').value;
  if (sort === 'price') products.sort((a, b) => a.price - b.price);
  if (sort === 'drop') products.sort((a, b) => (b.drop_percent ?? -Infinity) - (a.drop_percent ?? -Infinity));
  if (sort === 'name') products.sort((a, b) => (a.name || '').localeCompare(b.name || ''));
  $('result-count').textContent = `${products.length} products`;
  $('browse-count').textContent = state.catalog.products.filter(p => !hiddenIds.has(p.product_id)).length;
  const hiddenCount = state.catalog.products.filter(p => hiddenIds.has(p.product_id)).length;
  $('show-hidden-field').hidden = !hiddenCount;
  $('hidden-count').textContent = hiddenCount;
  $('products').innerHTML = products.slice(0, state.limit).map(p => {
    const isHidden = hiddenIds.has(p.product_id);
    const listing = p.source === 'listing';
    const url = externalURL(p.url);
    return `<article class="product${isHidden ? ' is-hidden' : ''}"><div class="product-top"><span class="product-symbol" aria-hidden="true">${p.watches.some(w => /dyson/.test(w)) ? '⌁' : p.watches.some(w => /mini/.test(w)) ? '▤' : '↘'}</span></div><div class="product-body"><div class="category-label">${esc(p.watches.map(watchLabel).join(' · ') || 'Other observations')}</div><h3>${esc(p.name || p.product_id)}</h3><div class="seller">${listing ? 'Category listing · seller unconfirmed' : esc(p.seller || 'Seller unconfirmed')}</div><div class="price-line"><span class="price">${formatter.format(p.price)} <span class="currency">${esc(p.currency)}</span></span>${p.drop_percent > 0 ? `<span class="drop">↘ ${p.drop_percent.toFixed(1)}%</span>` : ''}</div><p class="baseline">${p.baseline ? `Earlier low ${money(p.baseline, esc(p.currency))}` : 'No earlier comparable price'} · ${esc(ago(p.observed))}</p><div class="badges"><span class="badge ${listing ? '' : 'good'}">${listing ? 'Listing price' : 'Product observation'}</span>${p.verified_watches.length ? '<span class="badge good">Verified match</span>' : '<span class="badge">Eligibility unverified / stale</span>'}${!listing ? `<span class="badge">${esc(p.stock === 'InStock' ? 'In stock when checked' : p.stock === 'OutOfStock' ? 'Out of stock when checked' : p.stock || 'Stock unknown')}</span>` : ''}</div></div><div class="product-bottom"><button data-history="${esc(p.product_id)}" aria-label="Price history: ${esc(p.name)}">◷ History</button>${url && /\/pd\//.test(url) ? `<button class="autobuy-product${buying.targetFor(p.product_id) ? ' on' : ''}" data-autobuy="${esc(p.product_id)}" aria-label="${buying.targetFor(p.product_id) ? 'Edit Auto-buy for' : 'Add to Auto-buy'}: ${esc(p.name)}">${buying.targetFor(p.product_id) ? '✓ Auto-buy' : '+ Auto-buy'}</button>` : ''}<button class="hide-product" data-hide="${esc(p.product_id)}" data-hidden="${isHidden}" aria-label="${isHidden ? 'Show again in Explore' : 'Hide from Explore'}: ${esc(p.name)}">${isHidden ? 'Show again' : 'Hide'}</button>${url ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer" aria-label="View on eMAG: ${esc(p.name)}">eMAG ↗</a>` : ''}</div></article>`;
  }).join('') || '<p class="empty">No products here yet. Try a different filter.</p>';
  $('more').hidden = products.length <= state.limit;
}
function renderOverview() {
  const data = state.catalog;
  $('total').textContent = data.products.length;
  $('matches').textContent = state.offline ? '—' : data.products.filter(p => p.verified_watches.length).length;
  $('drops').textContent = data.products.filter(p => p.drop_percent > 0).length;
  $('updated').textContent = ago(data.latest_observation);
  $('updated-date').textContent = stamp(data.latest_observation);
  if (data.schedule === 'hourly') {
    $('schedule-label').textContent = 'Ongoing monitoring';
    $('event-date').textContent = 'Every hour';
    $('event-countdown').textContent = `At :00 · ${data.timezone}`;
  } else {
  const date = new Date(`${data.event_date}T00:00:00`);
  $('event-date').textContent = date.toLocaleDateString('en-GB', {day: 'numeric', month: 'long'});
  const parts = new Intl.DateTimeFormat('en', {timeZone: data.timezone, year: 'numeric', month: '2-digit', day: '2-digit'}).formatToParts(new Date());
  const part = key => parts.find(p => p.type === key).value;
  const localDay = `${part('year')}-${part('month')}-${part('day')}`;
  const days = Math.round((Date.parse(data.event_date) - Date.parse(localDay)) / 86400000);
  $('event-countdown').textContent = days > 0 ? `${days} days to keep watching` : days === 0 ? 'Event day · watch closely' : 'Event finished · history retained';
  }
  const selected = $('category').value;
  $('category').innerHTML = '<option value="">All categories</option>' + data.watches.map(w => `<option value="${esc(w.id)}">${esc(w.label)}${w.enabled === false ? ' (paused)' : ''}</option>`).join('');
  $('category').value = selected;
}
function renderHealth() {
  const data = state.health;
  if (!data) { $('health-content').innerHTML = '<p class="empty">Monitor health is unavailable. Refresh when connected.</p>'; return; }
  const s = data.services;
  const status = (value, yes = 'Active', no = 'Inactive') => value === null || value === undefined ? 'Unavailable' : value ? yes : no;
  const browserNames = {idle: 'Ready', needs_attention: 'Needs attention', validating: 'Validating access', user_control: 'Under manual control', unknown: 'Unavailable'};
  const cards = [['Browser access', browserNames[data.browser] || 'Unavailable'], ['Connection tunnel', status(s.connection, 'Connected', 'Disconnected')], ['Hourly schedule', status(s.hourly_schedule, 'Enabled', 'Stopped')], ['Current hourly scan', status(s.scan_running, 'Running', 'Idle')]];
  $('health-dot').textContent = data.browser === 'idle' && s.connection ? '●' : '○';
  $('health-content').innerHTML = `<div class="service-grid">${cards.map(([label, value]) => `<div class="service-card"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`).join('')}</div><p class="muted">Health checked ${esc(stamp(data.checked_at))} · Event-day service: ${esc(status(s.event_monitor))}</p><div class="scan-grid">${data.categories.map(c => {
    const issues = [];
    if (!c.finished_utc) issues.push('No reported scan in the past 24 hours');
    if (c.access_blocked) issues.push('Access validation required');
    if (c.failure_kind === 'connection') issues.push('Connection interrupted');
    if (c.status === 'failed') issues.push('Scan failed');
    if (c.listing_coverage_complete === false) issues.push('Listing coverage incomplete');
    if (c.pending_product_details) issues.push(`${c.pending_product_details} product checks pending`);
    const unreadable = (c.unreadable_product_count || 0) + (c.unreadable_products_deferred || 0);
    if (unreadable) issues.push(`${unreadable} unreadable product pages`);
    return `<article class="scan-card"><h3>${esc(c.label)}</h3><p>${esc(stamp(c.finished_utc))}</p><span class="badge ${issues.length ? '' : 'good'}">${issues.length ? 'Attention / partial data' : 'Scan complete'}</span><div class="scan-values">${[['Listings', c.unique_products_discovered], ['Matches', c.filter_matches], ['Unverified', c.filter_unverified], ['New', c.new_listings], ['Changed', c.changed_listings], ['Pending checks', c.pending_product_details]].map(([label, val]) => `<div><strong>${val ?? '—'}</strong><span>${label}</span></div>`).join('')}</div><p class="${issues.length ? 'warning' : ''}">${esc(issues.join(' · ') || 'Complete listing coverage, with no reported errors.')}</p></article>`;
  }).join('')}</div>${!data.metrics_available ? '<p class="notice">Some journal metrics are unavailable. Missing counts do not mean zero.</p>' : ''}`;
}
async function getJSON(path) {
  const response = await fetch(path, {cache: 'no-store', signal: AbortSignal.timeout(45000)});
  if (!response.ok) { const error = new Error('Data unavailable'); error.status = response.status; throw error; }
  return response.json();
}
const categories = installCategories({getJSON, onChange: refresh, onUnauthorized: showGate});
const buying = installBuying({getJSON, onUnauthorized: showGate, onChange: () => renderProducts()});
async function refresh() {
  if (!state.device) return;
  const request = ++state.refreshRequest;
  $('refresh').disabled = true;
  $('refresh').textContent = '↻ Updating…';
  const results = await Promise.allSettled([getJSON('/api/catalog'), getJSON('/api/health'), categories.refresh(), buying.refresh()]);
  if (request !== state.refreshRequest) return;
  const [catalog, health] = results;
  if (results.some(r => r.status === 'rejected' && r.reason.status === 401)) return showGate();
  if (catalog.status === 'fulfilled') {
    state.offline = false;
    $('verified').disabled = false;
    state.catalog = catalog.value;
    state.health = health.status === 'fulfilled' ? health.value : null;
    try { localStorage.setItem(storageKey('snapshot'), JSON.stringify({catalog: state.catalog, health: state.health})); } catch {}
    notice(health.status === 'rejected' ? 'Prices loaded. Monitor health is temporarily unavailable.' : '');
    $('connection').textContent = `Connected · refreshed ${stamp(state.catalog.generated_at)}`;
  } else {
    state.offline = true;
    $('verified').checked = false;
    $('verified').disabled = true;
    if (!state.catalog) {
      try { const snapshot = JSON.parse(localStorage.getItem(storageKey('snapshot'))); state.catalog = snapshot?.catalog; state.health = snapshot?.health; } catch {}
    }
    // A saved classification describes the earlier snapshot, never current eligibility.
    if (state.catalog) state.catalog = {...state.catalog, products: state.catalog.products.map(p => ({...p, verified_watches: []}))};
    notice(state.catalog ? `Offline / unavailable · saved snapshot from ${stamp(state.catalog.generated_at)}. Prices and health may have changed; current eligibility is unavailable.` : 'Cannot read the monitor data. Check that the dashboard server is running and its database is accessible.');
    $('connection').textContent = 'Offline / data unavailable';
    if (!state.catalog) $('products').innerHTML = '<p class="empty">Collected prices are unavailable. Use Refresh to retry.</p>';
  }
  if (state.catalog) { renderOverview(); renderProducts(); offerShortlist(); }
  renderHealth();
  $('refresh').disabled = false;
  $('refresh').textContent = '↻ Refresh';
}
function seriesKey(row) { return JSON.stringify([row.source, row.seller, row.currency, row.condition]); }
function drawHistory() {
  const observations = state.history.observations.filter(r => seriesKey(r) === $('series').value).reverse();
  if (!observations.length) return;
  const prices = observations.map(r => r.price), min = Math.min(...prices), max = Math.max(...prices);
  const times = observations.map(r => Date.parse(r.observed));
  const start = times[0], end = times[times.length - 1];
  const point = (r, i) => [58 + (end === start ? .5 : (times[i] - start) / (end - start)) * 520, 150 - (max === min ? .5 : (r.price - min) / (max - min)) * 110];
  const coords = observations.map(point);
  // SVG coordinates come only from numbers. Labels are escaped before insertion.
  $('chart').innerHTML = `<svg viewBox="0 0 620 200" role="img" aria-label="Observed price over time. Exact readings in the table below."><path class="grid-line" d="M58 40H578 M58 150H578" fill="none"/><text x="4" y="44">${esc(formatter.format(max))}</text><text x="4" y="154">${esc(formatter.format(min))}</text><polyline points="${coords.map(p => p.join(',')).join(' ')}" class="series" fill="none" stroke-width="2.5"/>${coords.map(([x,y], i) => `<circle cx="${x}" cy="${y}" r="3"><title>${esc(stamp(observations[i].observed))}: ${esc(money(observations[i].price, observations[i].currency))}</title></circle>`).join('')}<text x="58" y="185">${esc(stamp(observations[0].observed))}</text><text x="578" y="185" text-anchor="end">${esc(stamp(observations.at(-1).observed))}</text></svg>`;
  $('history-summary').textContent = `Observed low: ${money(min, observations[0].currency)} · ${observations.length} readings`;
  $('history-rows').innerHTML = observations.slice().reverse().map(r => `<tr><td>${esc(stamp(r.observed))}</td><td>${esc(money(r.price, r.currency))}</td><td>${esc(r.stock || 'Unknown / listing')}</td></tr>`).join('');
  $('history-note').textContent = `${state.history.truncated ? 'Showing the latest 2,000 observations across all series. ' : ''}Each series keeps source, seller, currency, and condition separate. All dates use ${state.catalog.timezone}.`;
}
async function openHistory(product) {
  const request = ++state.historyRequest;
  const item = state.catalog.products.find(p => p.product_id === product);
  $('detail-name').textContent = item.name || product;
  $('detail-description').textContent = 'Loading collected observations…';
  $('series').innerHTML = '';
  $('chart').replaceChildren(); $('history-rows').replaceChildren();
  $('history-summary').textContent = ''; $('history-note').textContent = '';
  state.history = null;
  $('detail').showModal();
  try {
    const data = await getJSON(`/api/history?product=${encodeURIComponent(product)}`);
    if (request !== state.historyRequest) return;
    state.history = data;
    const series = [...new Map(data.observations.map(r => [seriesKey(r), r])).entries()];
    $('series').innerHTML = series.map(([key, r]) => `<option value="${esc(key)}">${esc([r.source === 'listing' ? 'Listing' : 'Product', r.seller || 'Seller unknown', r.currency, r.condition || 'Condition unknown'].join(' · '))}</option>`).join('');
    $('detail-description').textContent = data.observations.length ? 'A record of what was actually observed, including unchanged prices.' : 'No observations available for this product.';
    drawHistory();
  } catch { if (request === state.historyRequest) $('detail-description').textContent = 'History is unavailable while disconnected. Reconnect and open this product again.'; }
}
$('products').addEventListener('click', event => {
  const history = event.target.closest('[data-history]');
  if (history) openHistory(history.dataset.history);
  const autobuy = event.target.closest('[data-autobuy]');
  if (autobuy) {
    const product = state.catalog.products.find(p => p.product_id === autobuy.dataset.autobuy);
    if (product) buying.openFor({product_id: product.product_id, name: product.name, price: product.price, product_url: externalURL(product.url)});
  }
  const hide = event.target.closest('[data-hide]');
  if (hide) setHidden(hide.dataset.hide, hide.dataset.hidden !== 'true');
});
function offerShortlist() {
  const known = state.catalog ? state.legacyShortlist.map(id => state.catalog.products.find(p => p.product_id === id)).filter(p => p && externalURL(p.url)?.includes('/pd/')) : [];
  $('shortlist-offer').hidden = !known.length;
  if (known.length) $('shortlist-offer-text').textContent = `The shortlist is now part of Auto-buy. Add your ${known.length} starred product${known.length === 1 ? '' : 's'} to the Wishlist?`;
  return known;
}
function forgetShortlist() {
  state.legacyShortlist = [];
  try { localStorage.removeItem(storageKey('shortlist')); } catch {}
  $('shortlist-offer').hidden = true;
}
$('shortlist-add').addEventListener('click', async () => {
  const products = offerShortlist();
  $('shortlist-add').disabled = true;
  try {
    await buying.addToWishlist(products.map(p => ({label: (p.name || p.product_id).slice(0, 80), product_url: externalURL(p.url)})));
    forgetShortlist();
    notice(`Added ${products.length} product${products.length === 1 ? '' : 's'} to the Auto-buy Wishlist.`);
    renderProducts();
  } catch (error) { notice(error.message || 'Could not add them now. Try again when connected.'); }
  finally { $('shortlist-add').disabled = false; }
});
$('shortlist-discard').addEventListener('click', forgetShortlist);
let undoTimer;
async function setHidden(id, hidden, undo = true) {
  const product = state.catalog?.products.find(p => p.product_id === id);
  try {
    const response = await fetch('/api/hidden', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Price-Watch': '1'},
      body: JSON.stringify({product_id: id, hidden, name: product?.name || ''}), signal: AbortSignal.timeout(15000)});
    if (response.status === 401) return showGate();
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    state.catalog.hidden = data.hidden;
    try { localStorage.setItem(storageKey('snapshot'), JSON.stringify({catalog: state.catalog, health: state.health})); } catch {}
    renderProducts();
    if (!undo) { $('undo-toast').hidden = true; return; }
    $('undo-message').textContent = hidden ? 'Hidden from Explore.' : 'Back in Explore.';
    $('undo-action').onclick = () => setHidden(id, !hidden, false);
    $('undo-toast').hidden = false;
    clearTimeout(undoTimer); undoTimer = setTimeout(() => { $('undo-toast').hidden = true; }, 6000);
  } catch { notice('Could not change this product while offline. Try again when connected.'); }
}
// Only the tab bar's buttons: the dashboard carries data-view, never data-tab, so a click elsewhere cannot switch tabs.
document.querySelectorAll('.tabs [data-tab]').forEach(button => button.addEventListener('click', () => {
  state.tab = button.dataset.tab; state.limit = 24;
  $('dashboard').dataset.view = state.tab;
  document.querySelectorAll('.tabs [data-tab]').forEach(b => { b.classList.toggle('active', b === button); b.setAttribute('aria-current', b === button ? 'page' : 'false'); });
  $('browse-view').hidden = state.tab !== 'browse';
  $('health-view').hidden = state.tab !== 'health';
  $('categories-view').hidden = state.tab !== 'categories';
  $('buy-view').hidden = state.tab !== 'buy';
  renderProducts(); renderHealth();
}));
['search', 'category', 'sort', 'verified', 'show-hidden', 'in-autobuy'].forEach(id => $(id).addEventListener(id === 'search' ? 'input' : 'change', () => { state.limit = 24; renderProducts(); }));
$('more').addEventListener('click', () => { state.limit += 24; renderProducts(); });
$('refresh').addEventListener('click', refresh);
$('series').addEventListener('change', drawHistory);
$('close-detail').addEventListener('click', () => $('detail').close());
$('detail').addEventListener('close', () => { state.historyRequest++; });
window.addEventListener('online', refresh);
window.addEventListener('offline', refresh);
let installPrompt;
window.addEventListener('beforeinstallprompt', event => { event.preventDefault(); installPrompt = event; $('install').hidden = false; });
$('install').addEventListener('click', async () => { if (!installPrompt) return; await installPrompt.prompt(); installPrompt = null; $('install').hidden = true; });
window.addEventListener('appinstalled', () => { $('install').hidden = true; });
let toastTimer;
installUpdates({appName: 'Pândar', isBusy: () => $('detail').open || categories.busy() || buying.busy() || document.activeElement === $('invite-code') && Boolean($('invite-code').value), toast: message => {
  $('update-toast').textContent = message; $('update-toast').hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { $('update-toast').hidden = true; }, 4000);
}});

function showGate() {
  state.refreshRequest++;
  categories.clear();
  buying.clear();
  try {
    localStorage.removeItem(storageKey('snapshot'));
    localStorage.removeItem('price-watch-device');
    localStorage.removeItem('price-watch-snapshot');
  } catch {}
  state.device = null; state.catalog = null; state.health = null; state.legacyShortlist = [];
  $('products').replaceChildren(); $('health-content').replaceChildren();
  $('chart').replaceChildren(); $('history-rows').replaceChildren(); $('detail-name').textContent = ''; state.history = null;
  if ($('detail').open) $('detail').close();
  $('dashboard').hidden = true; $('refresh').hidden = true; $('access-view').hidden = false;
}
async function showDashboard(device) {
  state.device = device;
  try {
    localStorage.setItem('price-watch-device', device);
    // The shortlist was retired in favour of the Auto-buy wishlist; starred products are offered once.
    state.legacyShortlist = JSON.parse(localStorage.getItem(storageKey('shortlist')) || '[]');
    localStorage.removeItem('price-watch-snapshot');
  } catch {}
  $('access-view').hidden = true; $('dashboard').hidden = false; $('refresh').hidden = false;
  await refresh();
}
async function boot() {
  const params = new URLSearchParams(location.search);
  const code = params.get('code') || params.get('invite');
  if (code) {
    $('invite-code').value = code;
    try { sessionStorage.setItem('price-watch-invite', code); } catch {}
    params.delete('code'); params.delete('invite');
    history.replaceState(null, '', location.pathname + (params.size ? '?' + params : '') + location.hash);
  } else {
    try { $('invite-code').value = sessionStorage.getItem('price-watch-invite') || ''; } catch {}
  }
  $('copy-invite').hidden = !$('invite-code').value;
  try {
    const session = await getJSON('/api/session');
    await showDashboard(session.device_id);
  } catch (error) {
    let savedDevice;
    try { savedDevice = localStorage.getItem('price-watch-device'); } catch {}
    if (!error.status && savedDevice) await showDashboard(savedDevice);
    else showGate();
  }
}
$('activate-form').addEventListener('submit', async event => {
  event.preventDefault(); $('activate-submit').disabled = true; $('activate-error').hidden = true;
  try {
    const response = await fetch('/api/invites/redeem', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({code: $('invite-code').value.trim()})});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Activation failed');
    try { sessionStorage.removeItem('price-watch-invite'); } catch {}
    $('invite-code').value = '';
    await showDashboard(data.device_id);
  } catch (error) { $('activate-error').textContent = error.message; $('activate-error').hidden = false; }
  finally { $('activate-submit').disabled = false; }
});
$('copy-invite').addEventListener('click', async () => {
  try { await navigator.clipboard.writeText($('invite-code').value); $('copy-invite').textContent = 'Code copied'; }
  catch { $('invite-code').select(); }
});
boot();
setInterval(() => { if (!document.hidden) refresh(); }, 60000);
