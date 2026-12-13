// The real-purchase page's client. Talks only to /buy/api/* (session cookie + this page's CSRF header).
// Store data is set as text only (never HTML). The card is read from its fields only on Pay, sent once, and
// the fields are cleared after a real order. No live view on this page.
(() => {
  const $ = (id) => document.getElementById(id);
  const CSRF = document.querySelector('meta[name="ec-csrf"]').content;
  // The buyer hand-off (docs/PRD-buyer-handoff.md R12), only when the server turned it on (EC_BUY_HANDOFF=1):
  // a picture of just the store's CAPTCHA, clicks only, before the card. After a sign-in wall or an unsolved
  // CAPTCHA the server may give the store's own checkout link (never once a card was typed or Place order pressed).
  const HANDOFF = (document.querySelector('meta[name="ec-handoff"]') || {}).content === '1';
  let H = null;
  function loadHandoff() {
    if (!HANDOFF) return;
    const s = document.createElement('script'); s.src = '/buy/static/handoff.js';
    s.onload = () => { H = window.EverythingHandoff.mountHandoff($('handoff'),
      { streamUrl: '/buy/api/handoff/stream', clickUrl: '/buy/api/handoff/click', csrf: CSRF }); };
    document.head.appendChild(s);
  }
  function hideLink() { $('storelink').hidden = true; $('storehref').removeAttribute('href'); }
  async function storeLink() {
    if (!HANDOFF) return;
    try {
      const l = (await api('store-link')).link;
      if (!l || !/^https:\/\//.test(l.url)) return;
      $('storehref').href = l.url; $('storenote').textContent = l.note || ''; $('storelink').hidden = false;
    } catch (e) { /* none */ }
  }
  const S = { product: null, fingerprint: '', full: null, asked: null, busy: false, timer: 0 };
  const money = (c) => (c == null ? '…' : '$' + (c / 100).toFixed(2));
  const say = (text, kind) => { const m = $('msg'); m.textContent = ''; const s = document.createElement('span');
    if (kind) s.className = kind; s.textContent = text; m.appendChild(s); };

  async function api(path, body) {
    const res = await fetch('/buy/api/' + path, body === undefined ? { credentials: 'same-origin' } : {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-EC-CSRF': CSRF }, body: JSON.stringify(body) });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || ('error ' + res.status));
    return data;
  }

  const buyer = () => ({ email: $('email').value.trim(), name: $('name').value.trim(), phone: $('phone').value.trim(),
    line1: $('line1').value.trim(), line2: $('line2').value.trim(), city: $('city').value.trim(),
    state: $('state').value.trim().toUpperCase(), zip: $('zip').value.trim() });
  const options = () => { const o = {}; for (const s of document.querySelectorAll('#options select')) o[s.name] = s.value; return o; };
  const order = () => ({ url: $('link').value.trim(), options: options(), quantity: 1, buyer: buyer() });
  const complete = () => { const b = buyer(); return S.product && b.email && b.name && b.line1 && b.city && b.state && b.zip; };

  function render() {
    $('lines').hidden = !S.product;
    if (S.product) $('litem').textContent = money(S.product.price_cents);
    const p = S.full || {};
    $('lship').textContent = S.full ? money(p.shipping_cents) : '…';
    $('ltax').textContent = S.full ? money(p.tax_cents) : '…';
    $('ltotal').textContent = S.full ? money(p.total_cents) : '…';
    const real = !$('dry').checked;
    $('pay').disabled = S.busy || !complete();
    $('pay').textContent = (real ? 'Pay ' : 'Dry run ') + (S.full ? money(S.full.total_cents) : '');
    // Tomer, 2026-12-11: an early press commits the full payment when it arrives; say so before the click.
    $('early').hidden = !(real && !S.full && complete());
  }

  function showProduct(p) {
    S.product = p; $('product').hidden = false;
    $('pname').textContent = p.name; $('pstore').textContent = p.store; $('pprice').textContent = money(p.price_cents);
    const img = (p.images && p.images[0]) || p.image || '';
    if (/^https:\/\//.test(img)) $('pimg').src = img; else $('pimg').removeAttribute('src');
    const box = $('options'); box.textContent = '';
    for (const [name, values] of Object.entries(p.options || {})) {
      const label = document.createElement('label'); label.textContent = name;
      const sel = document.createElement('select'); sel.name = name;
      for (const v of values) { const o = document.createElement('option'); o.value = v; o.textContent = v; sel.appendChild(o); }
      sel.addEventListener('change', soon); box.append(label, sel);
    }
  }

  async function lookup() {
    S.product = null; S.full = null; $('product').hidden = true; render();
    if (!/^https:\/\/\S+\.\S+/.test($('link').value.trim())) return;
    say('Looking up the item');
    try { showProduct((await api('lookup', { url: $('link').value.trim() })).product); say(''); soon(); }
    catch (e) { say(e.message, 'bad'); }
    render();
  }

  function soon() { clearTimeout(S.timer); S.full = null; hideLink(); render(); S.timer = setTimeout(prestage, 1000); }
  async function prestage() {
    if (!complete()) return;
    say('Getting shipping and tax');
    try { S.fingerprint = (await api('prestage', order())).fingerprint; } catch (e) { say(e.message, 'bad'); }
  }

  function events() {
    const src = new EventSource('/buy/api/events');
    src.onmessage = (m) => {
      let e; try { e = JSON.parse(m.data); } catch (x) { return; }
      if (e.type === 'prices' && e.method) { S.full = e.prices; say('Full price in'); render(); }
      if (e.type === 'error') { say(e.message || 'stopped', 'bad'); if (e.where === 'prestage') storeLink(); }
      if (e.type === 'handoff' && e.state === 'open' && H && (S.busy || S.fingerprint)) H.open();  // only a tab that asked for a run
    };
  }

  async function pay(confirmed) {
    const real = !$('dry').checked;
    const card = { number: $('cn').value, expiry: $('exp').value, cvc: $('cvc').value };
    const body = Object.assign(order(), { card, shown_total_cents: S.full ? S.full.total_cents : null });
    if (real && !S.full && confirmed == null) body.early = true;
    if (confirmed != null) body.confirmed_total_cents = confirmed;
    S.busy = true; $('yes').hidden = true; hideLink(); render();
    say(real ? (body.early ? 'Waiting for the full price, then placing the order. Don\'t close this page.'
      : 'Placing the order. Don\'t close this page.') : 'Dry run');
    try {
      const out = (await api(real ? 'pay-real' : 'pay', body)).outcome;
      if (out.status === 'asked') { S.asked = out.total_cents; $('yes').hidden = false;
        $('yes').textContent = 'Pay ' + money(out.total_cents); say(out.message); }
      else say(out.status + ': ' + out.message + (out.order_number ? ' (order ' + out.order_number + ')' : ''),
        out.status === 'placed' || out.status === 'dry_run_ok' ? 'ok' : 'bad');
      if (out.status === 'stopped' && !out.pressed) storeLink();
    } catch (e) { say(e.message, 'bad'); }
    finally { if (real) { $('cn').value = ''; $('exp').value = ''; $('cvc').value = ''; } S.busy = false; render(); }
  }

  async function last() {
    try { const l = (await api('last')).last;
      if (l && l.outcome !== 'refused') say('Last real order: ' + l.outcome + ' at ' + (l.store || '?') + ', ' + money(l.total_cents)
        + (l.order_number ? ' (order ' + l.order_number + ')' : ''));
    } catch (e) { /* signed out */ }
  }

  $('link').addEventListener('input', () => { clearTimeout(S.timer); S.timer = setTimeout(lookup, 400); });
  for (const id of ['email', 'name', 'line1', 'line2', 'city', 'state', 'zip', 'phone']) $(id).addEventListener('input', soon);
  for (const id of ['cn', 'exp', 'cvc']) $(id).addEventListener('input', render);
  $('dry').addEventListener('change', render);
  $('pay').addEventListener('click', () => pay(null));
  $('yes').addEventListener('click', () => pay(S.asked));
  loadHandoff(); events(); last(); render();
})();
