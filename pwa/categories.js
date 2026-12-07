const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const types = {computer: 'Mini PC', vacuum_cleaner: 'Vacuum cleaner', smartphone: 'Smartphone'};

export function installCategories({getJSON, onChange, onUnauthorized}) {
  let data = null, editing = null, removing = null, pending = false, request = 0;
  const amount = value => new Intl.NumberFormat('ro-RO', {maximumFractionDigits: 2}).format(value);
  function status(message) {
    $('category-status').textContent = message;
    $('category-status').hidden = !message;
  }
  function render() {
    $('add-category').disabled = !data || pending;
    $('save-category').disabled = !data || pending;
    if (!data) {
      $('category-list').innerHTML = '<p class="empty">Categories are unavailable. Connect and use Refresh to manage your watchlist.</p>';
      return;
    }
    $('category-list').innerHTML = data.categories.map(c => {
      const filters = [types[c.product_type], c.brand, c.model,
        c.minimum_installed_ram_gb ? `At least ${c.minimum_installed_ram_gb} GB RAM` : '',
        c.exclude_accessories ? 'Accessories excluded' : '', c.foldable ? 'Foldables only' : ''].filter(Boolean);
      return `<article class="scan-card category-card"><div class="category-card-top"><h3>${esc(c.label)}</h3><span class="badge ${c.enabled ? 'good' : ''}">${c.enabled ? 'Monitoring' : 'Paused'}</span></div><p class="category-budget">Up to ${amount(c.max_price_ron ?? data.default_budget)} RON${c.max_price_ron === null ? ' · default budget' : ''}</p><p>${esc(filters.join(' · ') || 'All products in this category')}</p><div class="category-links">${c.category_urls.map(url => `<p>${esc(url)}</p>`).join('')}</div><div class="category-actions"><button data-category-edit="${esc(c.id)}" ${pending ? 'disabled' : ''}>Edit</button><button data-category-toggle="${esc(c.id)}" ${pending ? 'disabled' : ''}>${c.enabled ? 'Pause' : 'Resume'}</button><button class="remove-link" data-category-remove="${esc(c.id)}" ${pending ? 'disabled' : ''}>Remove</button></div></article>`;
    }).join('') || '<p class="empty">Your watchlist is empty. Add an eMAG category to start watching its prices.</p>';
  }
  async function refresh() {
    const current = ++request;
    try {
      const latest = await getJSON('/api/categories');
      if (current === request) { data = latest; render(); }
    } catch (error) {
      if (current === request) { data = null; render(); }
      throw error;
    }
  }
  function setPending(value) {
    pending = value;
    for (const id of ['close-category', 'cancel-category', 'cancel-remove-category', 'confirm-remove-category']) $(id).disabled = value;
    render();
  }
  function filterFields() {
    const kind = $('watch-type').value;
    $('ram-field').hidden = kind !== 'computer';
    $('barebones-field').hidden = kind !== 'computer';
    $('foldable-field').hidden = kind !== 'smartphone';
  }
  function openEditor(category = null) {
    if (!data || pending) return;
    editing = {id: category?.id || null, revision: data.revision};
    $('category-form').reset();
    $('category-title').textContent = category ? 'Edit category' : 'Add category';
    $('watch-name').value = category?.label || '';
    $('watch-urls').value = category?.category_urls.join('\n') || '';
    $('watch-budget').value = category?.max_price_ron ?? '';
    $('watch-budget').placeholder = amount(data.default_budget);
    $('default-budget-help').textContent = `Leave empty to use the default ${amount(data.default_budget)} RON budget.`;
    $('watch-enabled').checked = category?.enabled ?? true;
    $('watch-type').value = category?.product_type || '';
    $('watch-brand').value = category?.brand || '';
    $('watch-model').value = category?.model || '';
    $('watch-ram').value = category?.minimum_installed_ram_gb ?? '';
    $('watch-accessories').checked = category?.exclude_accessories ?? false;
    $('watch-barebones').checked = category?.allow_barebones ?? false;
    $('watch-foldable').checked = category?.foldable ?? false;
    $('category-error').hidden = true;
    $('category-form').querySelector('details').open = Boolean(category?.product_type || category?.brand || category?.model || category?.exclude_accessories);
    filterFields();
    $('category-dialog').showModal();
    $('watch-name').focus();
  }
  async function mutate(id, changes, revision, method = 'POST') {
    // An in-flight read must not replace a newer mutation response.
    request++;
    const response = await fetch('/api/categories' + (id ? '/' + encodeURIComponent(id) : ''), {
      method, headers: {'Content-Type': 'application/json', 'X-Price-Watch': '1'},
      body: JSON.stringify({revision, ...changes}), signal: AbortSignal.timeout(15000)
    });
    const result = await response.json();
    if (response.status === 401) onUnauthorized();
    if (!response.ok) {
      if (response.status === 409) {
        await refresh();
        throw new Error('Categories changed on another device. Close this form, then reopen it to use the latest settings.');
      }
      throw new Error(result.error || 'Could not save this category.');
    }
    request++;
    data = result;
    render();
    return result;
  }
  $('add-category').addEventListener('click', () => openEditor());
  for (const id of ['close-category', 'cancel-category']) $(id).addEventListener('click', () => $('category-dialog').close());
  $('cancel-remove-category').addEventListener('click', () => $('remove-category-dialog').close());
  for (const id of ['category-dialog', 'remove-category-dialog']) $(id).addEventListener('cancel', event => { if (pending) event.preventDefault(); });
  $('watch-type').addEventListener('change', filterFields);
  $('category-form').addEventListener('submit', async event => {
    event.preventDefault();
    if (!data || !editing || pending) return;
    setPending(true);
    $('category-error').hidden = true;
    const kind = $('watch-type').value;
    const changes = {label: $('watch-name').value.trim(), category_urls: $('watch-urls').value.split(/\r?\n/).map(s => s.trim()).filter(Boolean),
      max_price_ron: $('watch-budget').value === '' ? null : Number($('watch-budget').value), enabled: $('watch-enabled').checked,
      product_type: kind, brand: $('watch-brand').value.trim(), model: $('watch-model').value.trim(),
      minimum_installed_ram_gb: kind === 'computer' && $('watch-ram').value !== '' ? Number($('watch-ram').value) : null,
      exclude_accessories: $('watch-accessories').checked, allow_barebones: kind === 'computer' && $('watch-barebones').checked,
      foldable: kind === 'smartphone' && $('watch-foldable').checked};
    try {
      await mutate(editing.id, changes, editing.revision);
      $('category-dialog').close();
      status('Category saved. The next scan will use these settings.');
      onChange();
    } catch (error) {
      $('category-error').textContent = error.name === 'TimeoutError' || error instanceof TypeError ? 'Could not confirm the save. Close this form and refresh categories before trying again.' : error.message;
      $('category-error').hidden = false;
    } finally { setPending(false); }
  });
  $('category-list').addEventListener('click', async event => {
    const button = event.target.closest('button');
    if (!button || !data || pending) return;
    const id = button.dataset.categoryEdit || button.dataset.categoryToggle || button.dataset.categoryRemove;
    const category = data.categories.find(c => c.id === id);
    if (!category) return;
    if (button.dataset.categoryEdit) return openEditor(category);
    if (button.dataset.categoryRemove) {
      removing = {id, revision: data.revision};
      $('remove-category-description').textContent = category.label;
      $('remove-category-error').hidden = true;
      $('remove-category-dialog').showModal();
      return;
    }
    const revision = data.revision;
    setPending(true);
    try {
      await mutate(id, {enabled: !category.enabled}, revision);
      status(category.enabled ? 'Category paused. A scan already in progress may finish.' : 'Category resumed. It will be included in the next scan.');
      onChange();
    } catch (error) { status(error.message || 'Could not change monitoring. Refresh and try again.'); }
    finally { setPending(false); }
  });
  $('confirm-remove-category').addEventListener('click', async () => {
    if (!data || !removing || pending) return;
    setPending(true);
    try {
      await mutate(removing.id, {}, removing.revision, 'DELETE');
      $('remove-category-dialog').close();
      status('Category removed. Collected prices remain in Explore products.');
      onChange();
    } catch (error) {
      $('remove-category-error').textContent = error.message || 'Could not remove this category. Refresh and try again.';
      $('remove-category-error').hidden = false;
    } finally { setPending(false); }
  });
  return {refresh, busy: () => pending || $('category-dialog').open || $('remove-category-dialog').open,
    clear() {
      request++; data = null; editing = null; removing = null;
      $('category-form').reset();
      $('category-dialog').close(); $('remove-category-dialog').close();
      status(''); render();
    }};
}
