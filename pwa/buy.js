const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const modes = {notify: 'Alert', cart: 'Add to cart', confirm: 'Confirm to order'};
const actions = {notified: 'Alert sent', carted: 'Added to cart', cart_failed: 'Could not add to cart',
  prepare_failed: 'Checkout check failed', awaiting_confirmation: 'Waiting for your confirmation', resealed_notified: 'Resealed alert',
  wishlist_notified: 'Wishlist alert', voucher_notified: 'Voucher alert'};
const outcomes = {eligible: 'at your price', notified: 'alert sent', carted: 'added to cart', cart_failed: 'could not add to cart',
  already_carted: 'already in cart', already_notified: 'alert already sent', awaiting_confirmation: 'waiting for your confirmation',
  prepare_failed: 'checkout check failed', 'above limit': 'above your price', 'out of stock': 'out of stock',
  'seller not allowed': 'other seller', 'unreadable page': 'page unreadable', 'wishlist alert sent': 'at your price, alert sent',
  'above unit limit': 'above your unit price', 'unit price not shown': 'no unit price on the page'};

export function installBuying({getJSON, onUnauthorized, onChange = () => {}}) {
  let data = null, editing = null, pending = false, request = 0;
  const amount = value => new Intl.NumberFormat('ro-RO', {minimumFractionDigits: 2, maximumFractionDigits: 2}).format(value);
  const when = value => value ? new Intl.DateTimeFormat('ro-RO', {dateStyle: 'short', timeStyle: 'short', timeZone: 'Europe/Bucharest'}).format(new Date(value)) : '';
  // Form times are Romanian wall-clock times without an offset.
  const wall = value => value ? value.replace('T', ' ').slice(0, 16) : '';
  function status(message) { $('buy-status').textContent = message; $('buy-status').hidden = !message; }
  // One status per product, mapped onto the stored enabled / interval_minutes / slow_check fields.
  const statusOf = t => !t.enabled ? (t.slow_check ? 'wishlist' : 'paused') : t.interval_minutes ? String(t.interval_minutes) : 'fast';
  const statusFields = (status, slow) => status === 'wishlist' ? {enabled: false, slow_check: true}
    : status === 'paused' ? {enabled: false, slow_check: false}
    : {enabled: true, slow_check: slow ?? true, interval_minutes: status === 'fast' ? null : Number(status)};
  const statusHelp = {fast: 'Checked about every 30 seconds while the window is open. For campaigns.',
    wishlist: 'Checked every 6 hours. Records prices and alerts you at your price; never adds to the cart.',
    paused: 'Not checked. Keeps your settings and price history.'};
  function stateOf(t) {
    if (data.paused) return ['All paused', ''];
    if (!t.enabled) return [t.slow_check ? 'Wishlist' : 'Paused', ''];
    if (t.phase === 'scheduled') return [`Starts ${wall(t.armed_from)}`, ''];
    if (t.phase === 'ended') return ['Ended', ''];
    const r = latest(t);
    if (r && r.price != null && t.max_price_ron != null && r.price <= t.max_price_ron && unitOk(t, r)) return ['✓ At your price', 'solid'];
    return [t.interval_minutes ? 'Buying · passive' : 'Buying · campaign', 'good'];
  }
  function lastCheck(t) {
    const s = data.status;
    const result = s?.results?.find(r => r.target === t.id);
    if (!result) return '';
    const resealed = (result.resealed || []).map(r => `${amount(r.price)} RON resealed`).join(', ');
    const price = result.price != null ? `${amount(result.price)} RON, ` : '';
    return `Last check ${when(s.updated)}: ${price}${outcomes[result.outcome] || result.outcome}${resealed ? ' · ' + resealed : ''}`;
  }
  // A unit limit counts too: "at your price" only when every limit you set is met.
  const unitOk = (t, r) => t.max_unit_price_ron == null || (r.unit_price != null && r.unit_price <= t.max_unit_price_ron);
  function latest(t) {
    // The newest reading: the campaign check while buying fast, the slow check otherwise.
    const fast = isFast(t) ? data.status?.results?.find(r => r.target === t.id) : null;
    return fast || t.last_slow_check || null;
  }
  function priceBlock(t) {
    const r = latest(t);
    if (!r || r.price == null) return '';
    if (t.max_price_ron == null) return `<div class="buy-price"><span class="now">${amount(r.price)} lei</span><span class="chip ok">New-low alerts</span></div>`;
    const gap = r.price - t.max_price_ron;
    // The tighter of the two limits decides how full the bar is.
    const ratios = [t.max_price_ron / r.price];
    if (t.max_unit_price_ron != null && r.unit_price) ratios.push(t.max_unit_price_ron / r.unit_price);
    const fill = Math.max(4, Math.min(100, Math.min(...ratios) * 100));
    const inCart = ['carted', 'already_carted', 'awaiting_confirmation'].includes(r.outcome);
    const unitGap = t.max_unit_price_ron != null && r.unit_price != null ? r.unit_price - t.max_unit_price_ron : null;
    const chip = inCart ? '<span class="chip ok">✓ In your cart</span>'
      : gap > 0 ? `<span class="chip">${amount(gap)} lei above</span>`
      : unitGap > 0 ? `<span class="chip">${amount(unitGap)} lei per ${esc(r.unit_name || 'unit')} above</span>`
      : unitOk(t, r) ? '<span class="chip ok">✓ At your price</span>' : '<span class="chip">Unit price not shown</span>';
    return `<div class="buy-price"><span class="now">${amount(r.price)} lei</span>${chip}</div><div class="meter" role="img" aria-label="Your limit is ${Math.round(fill)}% of the current price"><i data-fill="${fill.toFixed(1)}"></i></div>`;
  }
  const isFast = t => t.armed_now && t.enabled && !t.interval_minutes && !data.paused;
  const paceName = minutes => ({60: 'every hour', 180: 'every 3 hours', 360: 'every 6 hours', 720: 'every 12 hours'}[minutes] || `every ${Math.round(minutes / 60)} hours`);
  function promotionLines(t) {
    const r = latest(t);
    if (!r) return '';
    const lines = [];
    const unit = r.unit_name || 'unit';
    if (r.unit_price != null) {
      const limit = t.max_unit_price_ron != null ? ` (limit ${amount(t.max_unit_price_ron)})` : '';
      lines.push(`${amount(r.unit_price)} lei per ${unit}${limit}`);
    }
    for (const v of r.vouchers || []) {
      const off = v.percent != null ? `${v.up_to ? 'up to ' : ''}−${v.percent}%` : v.amount != null ? `−${amount(v.amount)} lei` : 'Voucher';
      const name = `${off}${v.threshold ? ` over ${amount(v.threshold)} lei` : ''}`;
      const e = v.estimate;
      lines.push(e ? `${name}: ${e.packs} × ${amount(e.total / e.packs)} → ${amount(e.paid)} lei · ${amount(e.per_pack)} per pack`
        + (e.per_unit != null ? ` · ${amount(e.per_unit)} per ${unit}` : '') : `${name} (not calculated)`);
    }
    return lines.map(line => `<p class="muted voucher-line">${esc(line)}</p>`).join('');
  }
  function slowLine(t) {
    const passive = t.armed_now && t.enabled && t.interval_minutes;
    if (!passive && !t.slow_check) return 'Not checked.';
    const s = t.last_slow_check;
    const next = t.next_slow_check ? ` · next check ${when(t.next_slow_check)}` : '';
    const what = passive ? `Checked ${paceName(t.interval_minutes)}` : 'Wishlist check';
    if (!s) return `${what}: first check within a few minutes.`;
    const resealed = (s.resealed || []).map(r => `${amount(r.price)} RON resealed`).join(', ');
    const price = s.price != null ? `${amount(s.price)} RON, ` : '';
    // Without a limit there is no "your price": an eligible reading is simply recorded.
    const result = t.max_price_ron == null && s.outcome === 'eligible' ? 'recorded' : outcomes[s.outcome] || s.outcome;
    return `${passive ? 'Last check' : 'Wishlist check'} ${when(s.checked)}: ${price}${result}${resealed ? ' · ' + resealed : ''}${next}`;
  }
  function render() {
    $('add-buy').disabled = $('edit-checkout').disabled = !data || pending;
    $('arm-all').disabled = $('disarm-all').disabled = !data || pending || !data.targets.length;
    $('save-buy').disabled = $('save-checkout').disabled = !data || pending;
    if (!data) {
      $('buy-list').innerHTML = '<p class="empty">Auto-buy is unavailable. Connect and use Refresh.</p>';
      $('buy-state').replaceChildren(); $('buy-events').replaceChildren(); $('checkout-summary').replaceChildren();
      $('buy-count').textContent = '';
      return;
    }
    const armedCount = data.targets.filter(t => t.armed_now && t.enabled && !data.paused).length;
    $('buy-count').textContent = armedCount || '';
    const s = data.status;
    const fresh = s && Date.now() - new Date(s.updated) < 5 * 60 * 1000;
    const pulse = !s ? 'No report from the checker yet.' : s.waiting_for_browser ? 'Waiting for you to check access in the private browser.'
      : !fresh ? `The checker last reported ${when(s.updated)}. Check Monitor health.`
      : `${armedCount} buying · last report ${when(s.updated)}`;
    $('buy-state').innerHTML = `<div class="buy-pulse ${data.paused ? 'off' : ''}"><strong>${data.paused ? 'Buying is paused' : 'Buying is on'}</strong><span>${esc(pulse)}</span></div>` +
      `<button id="toggle-pause" class="${data.paused ? 'primary' : 'danger'}" ${pending ? 'disabled' : ''}>${data.paused ? 'Resume buying' : 'Pause all buying'}</button>`;
    $('buy-list').innerHTML = (data.problems.length ? `<p class="warning">${esc(data.problems.join(' '))}</p>` : '') + data.targets.map(t => {
      const [label, tone] = stateOf(t);
      const window = [t.armed_from && `from ${wall(t.armed_from)}`, t.armed_until && `until ${wall(t.armed_until)}`].filter(Boolean).join(' ');
      const resealedLimit = t.resealed_max_price_ron ?? t.max_price_ron;
      const resealed = t.resealed && resealedLimit != null ? ` · resealed up to ${amount(resealedLimit)} RON` : '';
      return `<article class="scan-card category-card"><div class="category-card-top"><h3>${esc(t.label)}</h3><span class="badge ${tone}">${esc(label)}</span></div>` +
        `<p class="category-budget">${t.enabled ? `${esc(modes[t.mode])} · ${t.interval_minutes ? esc(paceName(t.interval_minutes)) : 'every ~30 s'}` : 'Alert only'} · ${t.max_price_ron == null ? 'any new low' : `new up to ${amount(t.max_price_ron)} RON`}${resealed}</p>` +
        `<p>${t.emag_only ? 'Sold by eMAG' : 'Any seller'}${window ? ' · ' + esc(window) : ''}</p>` +
        priceBlock(t) + promotionLines(t) +
        `<p class="muted">${esc(isFast(t) ? lastCheck(t) : slowLine(t))}</p>` +
        `<div class="category-links"><p><a href="${esc(t.product_url)}" target="_blank" rel="noopener noreferrer">Open on eMAG ↗</a></p></div>` +
        `<div class="category-actions"><button data-buy-edit="${esc(t.id)}" ${pending ? 'disabled' : ''}>Edit</button>` +
        `<button data-buy-toggle="${esc(t.id)}" ${pending ? 'disabled' : ''}>${t.enabled ? 'Stop buying' : 'Buy'}</button>` +
        `<button class="remove-link" data-buy-remove="${esc(t.id)}" ${pending ? 'disabled' : ''}>Remove</button></div></article>`;
    }).join('') || '<p class="empty">Nothing here yet. Add a product and the price you’d pay, or use Auto-buy on an Explore card.</p>';
    // The page's CSP blocks inline style attributes; widths are set through the DOM instead.
    $('buy-list').querySelectorAll('[data-fill]').forEach(bar => { bar.style.width = bar.dataset.fill + '%'; });
    const c = data.checkout;
    const rows = [['Delivery', {personal: 'Pickup point', courier: 'Courier'}[c.shipping_method] || 'Any'],
      ['Pickup point', c.pickup_point || 'Any'], ['Payment', {card: 'Card online', numerar: 'Cash on delivery'}[c.payment_method] || 'Any'],
      ['Card', c.card_last4 ? `•••• ${c.card_last4}` : 'Any'], ['Delivery and fees', `up to ${amount(c.max_extra_ron ?? 25)} RON`]];
    $('checkout-summary').innerHTML = `<dl class="buy-facts">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('')}</dl>`;
    const names = Object.fromEntries(data.targets.map(t => [t.id, t.label]));
    $('buy-events').innerHTML = data.events.length ? `<ul class="buy-events">${data.events.slice(0, 15).map(e =>
      `<li><span class="muted">${esc(when(e.created))}</span> <strong>${esc(actions[e.action] || e.action)}</strong> · ${esc(names[e.target_id] || e.target_id.replace(/-/g, ' '))}` +
      `${e.price != null ? ` · ${amount(e.price)} RON` : ''}${e.detail && !/^\d+$/.test(e.detail) && e.action !== 'voucher_notified' ? `<br><small class="muted">${esc(e.detail)}</small>` : ''}</li>`).join('')}</ul>`
      : '<p class="muted">Nothing yet.</p>';
  }
  async function refresh() {
    const current = ++request;
    try {
      const latest = await getJSON('/api/buy');
      if (current === request) { data = latest; render(); }
    } catch (error) {
      if (current === request) { data = null; render(); }
      throw error;
    }
  }
  function setPending(value) { pending = value; render(); }
  async function mutate(path, changes, method = 'POST') {
    request++;
    const response = await fetch(path, {method, headers: {'Content-Type': 'application/json', 'X-Price-Watch': '1'},
      body: JSON.stringify({revision: data.revision, ...changes}), signal: AbortSignal.timeout(15000)});
    const result = await response.json();
    if (response.status === 401) onUnauthorized();
    if (!response.ok) {
      if (response.status === 409) await refresh();
      throw new Error(result.error || 'Could not save.');
    }
    request++;
    data = result;
    render();
    onChange();
    return result;
  }
  function openEditor(target = null, suggestion = null, startBuying = false) {
    if (!data || pending) return;
    editing = {id: target?.id || null};
    $('buy-form').reset();
    $('buy-title').textContent = startBuying ? 'Start buying' : target ? 'Edit product' : 'Add product';
    $('buy-price-hint').textContent = suggestion?.price ? `Now ${amount(suggestion.price)} RON.` : '';
    $('buy-name').value = target?.label || '';
    $('buy-url').value = target?.product_url || '';
    $('buy-mode').value = target?.mode || 'confirm';
    $('buy-price').value = target?.max_price_ron ?? '';
    $('buy-emag').checked = target?.emag_only ?? true;
    $('buy-resealed').checked = target?.resealed ?? false;
    $('buy-resealed-price').value = target?.resealed_max_price_ron ?? '';
    $('buy-from').value = target?.armed_from?.slice(0, 16) || '';
    $('buy-until').value = target?.armed_until?.slice(0, 16) || '';
    editing.slow = target?.slow_check;
    $('buy-unit-price').value = target?.max_unit_price_ron ?? '';
    $('buy-vouchers').checked = target?.vouchers ?? false;
    $('buy-repeat').value = target?.repeat_after_days ?? '';
    // Starting to buy from a card: the entry's own pace if it has one, otherwise passive hourly checks, shown before saving.
    $('buy-run').value = startBuying ? String(target.interval_minutes || 60) : target ? statusOf(target) : suggestion ? '60' : 'fast';
    statusChanged();
    if (suggestion && !target) {
      $('buy-name').value = suggestion.label;
      $('buy-url').value = suggestion.product_url;
      $('buy-mode').value = 'cart';
    }
    $('buy-resealed-field').hidden = !$('buy-resealed').checked;
    $('buy-error').hidden = true;
    $('buy-dialog').showModal();
    $('buy-name').focus();
  }
  $('add-buy').addEventListener('click', () => openEditor());
  for (const id of ['close-buy', 'cancel-buy']) $(id).addEventListener('click', () => $('buy-dialog').close());
  for (const id of ['close-checkout', 'cancel-checkout']) $(id).addEventListener('click', () => $('checkout-dialog').close());
  for (const id of ['buy-dialog', 'checkout-dialog']) $(id).addEventListener('cancel', event => { if (pending) event.preventDefault(); });
  function statusChanged() {
    const status = $('buy-run').value;
    const buying = !['wishlist', 'paused'].includes(status);
    $('buy-mode-field').hidden = !buying;
    $('buy-price').required = buying;
    $('buy-price-label').textContent = buying ? 'Maximum price, new (RON)' : 'Maximum price, new (RON) · optional';
    $('buy-window-field').hidden = !buying;
    $('buy-run-help').textContent = statusHelp[status]
      || `Checked ${paceName(Number(status))}: passive monitoring that still acts at your price.`;
  }
  $('buy-run').addEventListener('change', statusChanged);
  $('buy-resealed').addEventListener('change', () => { $('buy-resealed-field').hidden = !$('buy-resealed').checked; });
  $('buy-form').addEventListener('submit', async event => {
    event.preventDefault();
    if (!data || !editing || pending) return;
    setPending(true);
    $('buy-error').hidden = true;
    const changes = {label: $('buy-name').value.trim(), product_url: $('buy-url').value.trim(), mode: $('buy-mode').value,
      max_price_ron: $('buy-price').value === '' ? '' : Number($('buy-price').value), emag_only: $('buy-emag').checked, resealed: $('buy-resealed').checked,
      resealed_max_price_ron: $('buy-resealed').checked && $('buy-resealed-price').value !== '' ? Number($('buy-resealed-price').value) : null,
      armed_from: $('buy-from').value, armed_until: $('buy-until').value, ...statusFields($('buy-run').value, editing.slow),
      max_unit_price_ron: $('buy-unit-price').value === '' ? '' : Number($('buy-unit-price').value), vouchers: $('buy-vouchers').checked,
      repeat_after_days: $('buy-repeat').value === '' ? '' : Number($('buy-repeat').value)};
    try {
      await mutate('/api/buy/targets' + (editing.id ? '/' + encodeURIComponent(editing.id) : ''), changes);
      $('buy-dialog').close();
      status('Saved. The checker picks it up within a minute.');
    } catch (error) {
      $('buy-error').textContent = error.name === 'TimeoutError' || error instanceof TypeError ? 'Could not confirm the save. Close this form and refresh.' : error.message;
      $('buy-error').hidden = false;
    } finally { setPending(false); }
  });
  $('edit-checkout').addEventListener('click', () => {
    if (!data || pending) return;
    // The page's CSP blocks inline style attributes; widths are set through the DOM instead.
    $('buy-list').querySelectorAll('[data-fill]').forEach(bar => { bar.style.width = bar.dataset.fill + '%'; });
    const c = data.checkout;
    $('co-shipping').value = c.shipping_method || '';
    $('co-point').value = c.pickup_point || '';
    $('co-payment').value = c.payment_method || '';
    $('co-card').value = c.card_last4 || '';
    $('co-extra').value = c.max_extra_ron ?? '';
    $('checkout-error').hidden = true;
    $('checkout-dialog').showModal();
  });
  $('checkout-form').addEventListener('submit', async event => {
    event.preventDefault();
    if (!data || pending) return;
    setPending(true);
    $('checkout-error').hidden = true;
    const checkout = {shipping_method: $('co-shipping').value, pickup_point: $('co-point').value.trim(), payment_method: $('co-payment').value,
      card_last4: $('co-card').value.trim(), max_extra_ron: $('co-extra').value === '' ? '' : Number($('co-extra').value)};
    try {
      await mutate('/api/buy/settings', {checkout});
      $('checkout-dialog').close();
      status('Checkout expectations saved.');
    } catch (error) {
      $('checkout-error').textContent = error.message;
      $('checkout-error').hidden = false;
    } finally { setPending(false); }
  });
  $('buy-view').addEventListener('click', async event => {
    const button = event.target.closest('button');
    if (!button || !data || pending) return;
    if (button.id === 'arm-all' || button.id === 'disarm-all') {
      const arm = button.id === 'arm-all';
      if (arm && !confirm('Start buying every product? Each acts in its own mode at its own pace (campaign products about every 30 seconds), within its time window.')) return;
      setPending(true);
      try { await mutate('/api/buy/settings', {all_enabled: arm}); status(arm ? 'All products are buying.' : 'All products are on the wishlist.'); }
      catch (error) { status(error.message); } finally { setPending(false); }
      return;
    }
    if (button.id === 'toggle-pause') {
      if (!data.paused && !confirm('Pause all buying? Checks, cart additions and order prompts stop until you resume.')) return;
      setPending(true);
      try { await mutate('/api/buy/settings', {paused: !data.paused}); status(data.paused ? 'All buying paused.' : 'Buying resumed.'); }
      catch (error) { status(error.message); } finally { setPending(false); }
      return;
    }
    const id = button.dataset.buyEdit || button.dataset.buyToggle || button.dataset.buyRemove;
    const target = data.targets.find(t => t.id === id);
    if (!target) return;
    if (button.dataset.buyEdit) return openEditor(target);
    // Buy opens the form, so the pace, mode and limits are visible before anything changes. Stop buying stays one tap.
    if (button.dataset.buyToggle && !target.enabled) return openEditor(target, null, true);
    if (button.dataset.buyRemove && !confirm(`Remove ${target.label}? Its activity stays in the log.`)) return;
    setPending(true);
    try {
      if (button.dataset.buyRemove) await mutate('/api/buy/targets/' + encodeURIComponent(id), {}, 'DELETE');
      else await mutate('/api/buy/targets/' + encodeURIComponent(id), {enabled: !target.enabled});
      status(button.dataset.buyRemove ? 'Product removed.' : target.enabled ? (target.slow_check ? 'Moved to the wishlist.' : 'Paused.') : 'Buying at your price.');
    } catch (error) { status(error.message); } finally { setPending(false); }
  });
  return {refresh, busy: () => pending || $('buy-dialog').open || $('checkout-dialog').open,
    // Explore's Auto-buy button: the existing entry for this product, or a pre-filled new one.
    targetFor: productId => data?.targets.find(t => t.product_id === productId) || null,
    // Retired shortlist: starred products become Wishlist entries without a price limit (new-low alerts).
    async addToWishlist(products) {
      if (!data) throw new Error('Auto-buy is unavailable. Connect and try again.');
      for (const product of products) {
        if (data.targets.some(t => t.product_url === product.product_url)) continue;
        await mutate('/api/buy/targets', {...product, mode: 'notify', emag_only: true, enabled: false, slow_check: true});
      }
    },
    openFor(product) {
      const existing = data?.targets.find(t => t.product_id === product.product_id);
      openEditor(existing, existing ? null : {label: (product.name || product.product_id).slice(0, 80),
        product_url: product.product_url, price: product.price});
    },
    clear() { request++; data = null; editing = null; $('buy-dialog').close(); $('checkout-dialog').close(); status(''); render(); }};
}
