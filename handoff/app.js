import RFB from '/novnc/core/rfb.js';
const $ = id => document.getElementById(id);
const csrf = document.querySelector('meta[name="csrf"]').content;
let rfb = null, busy = false, connected = false;
function clearTyping() { $('remote-text').value = ''; }
function closeKeyboard() {
  clearTyping(); $('remote-text').blur(); $('keyboard-panel').hidden = true;
  $('keyboard').setAttribute('aria-expanded', 'false');
}
function keyboardState() {
  for (const id of ['keyboard', 'send-text', 'next-field', 'backspace', 'enter']) $(id).disabled = !connected || busy;
}
function disconnect() {
  const previous = rfb; rfb = null; connected = false;
  closeKeyboard(); keyboardState();
  if (previous) previous.disconnect();
  $('screen').replaceChildren();
}
function sendText() {
  if (!rfb || !connected || busy) { clearTyping(); return; }
  const text = $('remote-text').value;
  clearTyping();
  // Ordinary VNC key events only: no clipboard, HTTP payload, storage or logging.
  for (const character of text) {
    const codepoint = character.codePointAt(0);
    if (codepoint < 32 || (codepoint >= 127 && codepoint < 160)) continue;
    rfb.sendKey(codepoint <= 255 ? codepoint : 0x01000000 + codepoint);
  }
}
async function status() {
  const response = await fetch('/api/status');
  if (!response.ok) throw new Error(response.status === 401 ? 'Session expired. Reload this page.' : 'Private connection unavailable. Check Tailscale.');
  const data = await response.json();
  $('status').textContent = data.detail;
  $('navigate').disabled = busy || data.mode === 'user_control' || data.mode === 'validating';
  $('open').disabled = busy || data.mode === 'validating';
  $('check').disabled = busy || data.mode === 'validating';
  if (data.mode !== 'user_control' && rfb) disconnect();
  keyboardState();
}
async function action(name) {
  if (busy) return false;
  busy = true; $('error').textContent = '';
  try {
    const response = await fetch('/api/' + name, {method:'POST', headers:{'X-CSRF-Token':csrf}});
    if (!response.ok) throw new Error(await response.text());
    const data = await response.json();
    if (data.detail) $('status').textContent = data.detail;
    return data.ok;
  } catch (error) { $('error').textContent = error.message; return false; }
  finally { busy = false; await status().catch(error => $('error').textContent = error.message); }
}
$('open').onclick = async () => {
  disconnect();
  if (!await action('control')) return;
  rfb = new RFB($('screen'), `${location.origin.replace('https:', 'wss:')}/ws`, {shared:false});
  rfb.scaleViewport = true; rfb.resizeSession = false;
  const connection = rfb;
  rfb.addEventListener('connect', () => { if (rfb === connection) { connected = true; keyboardState(); } });
  rfb.addEventListener('securityfailure', () => $('error').textContent = 'Remote display connection failed.');
  rfb.addEventListener('disconnect', () => {
    if (rfb !== connection) return;
    connected = false; closeKeyboard(); keyboardState();
    $('status').textContent = 'Remote display disconnected. Check access before resuming.';
  });
};
$('close').onclick = async () => { disconnect(); await action('close'); };
$('check').onclick = async () => { disconnect(); await action('check'); };
$('navigate').onclick = async () => { disconnect(); await action('navigate'); };
$('scale').onclick = () => { if (rfb) rfb.scaleViewport = !rfb.scaleViewport; };
$('keyboard').onclick = () => {
  if (!connected || busy) return;
  if (!$('keyboard-panel').hidden) { closeKeyboard(); return; }
  $('keyboard-panel').hidden = false; $('keyboard').setAttribute('aria-expanded', 'true');
  // Focus directly in this tap handler so Android opens its software keyboard.
  $('remote-text').focus();
};
$('send-text').onclick = sendText;
$('remote-text').addEventListener('keydown', event => {
  if (event.key === 'Enter') { event.preventDefault(); sendText(); }
});
for (const [id, keysym, code] of [['next-field', 0xff09, 'Tab'], ['backspace', 0xff08, 'Backspace'], ['enter', 0xff0d, 'Enter']]) {
  $(id).onclick = () => { if (rfb && connected && !busy) rfb.sendKey(keysym, code); };
}
window.addEventListener('pagehide', clearTyping);
document.addEventListener('visibilitychange', () => { if (document.hidden) clearTyping(); });
status().catch(error => $('error').textContent = error.message);
setInterval(() => { if (!busy) status().catch(error => $('error').textContent = error.message); }, 3000);

// One-time order confirmation, opened from the "Place order" push.
const orderToken = new URLSearchParams(location.search).get('order');
if (orderToken) history.replaceState(null, '', location.pathname);
const lei = value => value == null ? '?' : value.toFixed(2).replace('.', ',') + ' lei';
async function buyingStep(step, args) {
  const response = await fetch('/api/step', {method:'POST', headers:{'X-CSRF-Token':csrf, 'Content-Type':'application/json'},
    body: JSON.stringify({step, args})});
  if (!response.ok && response.status !== 423) throw new Error(await response.text());
  return response.json();
}
async function showOrder() {
  if (!orderToken) return;
  const data = await buyingStep('pending_order', {});
  if (!data.ok) { $('error').textContent = data.detail || 'No order is waiting.'; return; }
  const s = data.summary;
  $('order-summary').textContent = `${data.label || 'Product'}: ${lei(s.products)} + delivery and fees ${lei(s.extras)} = ${lei(s.total)}. ` +
    `Delivery: ${s.shipping_method === 'personal' ? 'pickup point' : s.shipping_method}, payment: ${s.payment_method}. ` +
    `Expires in ${Math.max(1, Math.round(data.expires_in / 60))} min.`;
  $('order').hidden = false;
}
$('place-order').onclick = async () => {
  if (busy || !confirm('Place this order now?')) return;
  busy = true; $('place-order').disabled = true; $('error').textContent = '';
  $('order-summary').textContent = 'Placing the order… approve the payment in your bank app if it asks.';
  try {
    const data = await buyingStep('place_order', {token: orderToken});
    const unclear = ['unknown', '3ds_timeout'].includes(data.step);
    $('order-summary').textContent = data.ok ? `Done: ${data.detail}.` : (unclear ? `Result unclear: ${data.detail}.` : `Not placed: ${data.detail}.`);
  } catch (error) { $('error').textContent = error.message; }
  finally { busy = false; await status().catch(error => $('error').textContent = error.message); }
};
showOrder().catch(error => $('error').textContent = error.message);
