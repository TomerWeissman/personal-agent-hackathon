// The demo widget (Tomer's mockup ~/ec/mockups/widget-demo.html, wired to the real engine). Paste a link: the
// store's own product data (price, picture, options in the store's order), then the store's real checkout for
// shipping and tax in the background, then Pay runs a DRY RUN with the test card that stops right before Place
// order. Test cards only, here and on the server. Store data is always set with textContent.
(() => {
  const csrf = document.querySelector('meta[name="ec-csrf"]').content;
  // A page that places the widget in its own layout (body data-mode="landing"): no dragging.
  const LANDING = document.body.dataset.mode === 'landing';
  // The checkout link page (/checkout, html[data-ec-link]) and its chat variant (/checkout?...&variant=chat, opened
  // by the demo chat): the chat variant has its own layout and button states, and reports its state to the chat
  // page by postMessage (our own origin only). The chat page never touches this frame's DOM.
  const LINKPAGE = document.documentElement.hasAttribute('data-ec-link');
  const CHAT = LINKPAGE && new URLSearchParams(location.search).get('variant') === 'chat';
  if (CHAT) document.documentElement.dataset.variant = 'chat';
  const tell = msg => { if (CHAT && window.parent !== window) window.parent.postMessage({ ...msg, token: csrf }, location.origin); };
  const $ = id => document.getElementById(id);
  const money = c => '$' + (c / 100).toFixed(2);
  const secs = ms => (ms / 1000).toFixed(1) + ' s';
  const TEST = new Set(['4242'.repeat(4), '4000056655665556', '5555555555554444', '378282246310005']);
  // Which path ran (the engine's ladder), shown with the timings so Tomer sees it.
  const METHODS = { shopify: 'Shopify fast path', woocommerce: 'WooCommerce fast path', bigcommerce: 'BigCommerce fast path',
    wix: 'Wix fast path', squarespace: 'Squarespace fast path', magento: 'Magento fast path', hosted: 'hosted checkout fast path',
    generic: 'step-by-step walker', legacy: "old engine's walk" };
  const SAMPLE = { em: 'jane@example.com', nm: 'Jane Doe', ad: '500 Market St', ci: 'San Francisco', st: 'CA',
    zp: '94105', cn: '4242 4242 4242 4242', ex: '12 / 30', cv: '123' };
  // result: after a run the button shows the outcome (Tomer, 2026-12-11) until something changes or Run again.
  const S = { product: null, prices: null, run: false, staged: false, gen: 0, timings: {}, result: null };
  let linkTimer = null, stageTimer = null;
  // The live view (Builder B's watch.js): slides open above the Pay row on Pay, closes on a new link.
  const watch = window.EverythingWatch ? window.EverythingWatch.mountWatch($('watch-slot')) : null;
  // The buyer hand-off (EC_HANDOFF=1 only; Builder B's handoff.js): a store's CAPTCHA, shown to this visitor
  // as a picture of just that check, above the Pay row. The slot shows only once a picture or an ending comes.
  let handoff = null;
  function startHandoff() {
    if ($('handoff-slot').dataset.on !== '1') return;
    if (!window.EverythingHandoff) {  // loaded on first use, only when on
      const tag = document.createElement('script'); tag.src = '/handoff.js'; tag.onload = startHandoff;
      document.body.appendChild(tag); return;
    }
    if (!handoff) {
      handoff = window.EverythingHandoff.mountHandoff($('handoff-slot'), {
        streamUrl: '/api/handoff/stream?s=' + encodeURIComponent(csrf), clickUrl: '/api/handoff/click', csrf });
      const img = handoff.panel.querySelector('img');
      new MutationObserver(() => { $('handoff-slot').hidden = img.hidden && !/Thanks|ended/.test(handoff.panel.textContent); })
        .observe(handoff.panel, { attributes: true, subtree: true, childList: true, characterData: true });
    }
    handoff.open();
  }

  const say = (text, kind = '') => {
    const m = $('msg'); m.textContent = '';
    const span = document.createElement('span');
    if (kind === 'wait') span.className = 'dots'; else if (kind) span.className = kind;
    span.textContent = text; m.appendChild(span);
  };

  // One human line for every failure (Tomer, 2026-12-13): capitalised, no engine words.
  const human = text => {
    const t = String(text || '').trim();
    if (!t) return 'Something went wrong. Try again.';
    if (/expired|reload the page/i.test(t)) return 'This checkout expired. Reload the page to start again.';
    return t.charAt(0).toUpperCase() + t.slice(1);
  };
  async function post(path, body, keepalive = false) {
    let r;
    try {
      r = await fetch(path, { method: 'POST', credentials: 'same-origin', keepalive,
        headers: { 'Content-Type': 'application/json', 'X-EC-CSRF': csrf }, body: JSON.stringify(body) });
    } catch (e) { throw new Error('The connection dropped. Try again.'); }  // "Failed to fetch"
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(human(data.error));
    return data;
  }

  const qty = () => Math.max(1, +$('qty').textContent || 1);
  const chosen = () => {
    const out = {};
    for (const sel of document.querySelectorAll('#choices select')) out[sel.dataset.name] = sel.value;
    return out;
  };
  const variant = () => {
    const p = S.product; if (!p) return null;
    if (!p.variants || !p.variants.length) return { price_cents: p.price_cents, available: true };
    const want = chosen();
    return p.variants.find(v => Object.entries(want).every(([k, val]) => (v.options || {})[k] === val)) || null;
  };
  const itemCents = () => { const v = variant(); return v ? v.price_cents * qty() : null; };
  const buyer = () => ({ email: $('em').value.trim(), name: $('nm').value.trim(), line1: $('ad').value.trim(),
    line2: $('ap') ? $('ap').value.trim() : '',  // the Apt field the demo chat adds to its own frames
    city: $('ci').value.trim(), state: $('st').value.trim(), zip: $('zp').value.trim(), country: 'US' });
  const order = () => ({ url: S.product.url, options: chosen(), quantity: qty(), buyer: buyer() });

  let told = '';
  function phase() {
    if (S.inert) return 'inert';
    if (S.failure && !S.run) return 'error';  // the checkout couldn't be staged (a busy store, a load failure)
    if (S.result) return S.result.ok ? 'done' : 'error';
    if (S.run) return S.queued ? 'queued' : S.waiting ? 'staging' : 'paying';
    if (S.linkPending) return 'looking';
    if (S.prices && S.ready) return 'priced';
    return S.stageRequested ? 'staging' : 'idle';
  }
  function render() {
    renderPay();
    const now = phase();
    if (now !== told) {
      told = now;
      const reason = S.failure || (S.result && !S.result.ok ? S.result.reason || '' : '');
      tell({ type: 'ec-state', phase: now, reason });
    }
  }
  function renderPay() {
    const pay = $('pay'); pay.textContent = '';
    pay.className = '';
    $('again').hidden = !S.result || CHAT;
    if (S.result) {
      if (CHAT) {  // the reason shows once, in the message line; the button only says what to do
        pay.className = S.result.ok ? 'ok' : 'warn';
        pay.disabled = S.result.ok;
        pay.textContent = S.result.ok ? 'Done ✓' : 'Try again';
        return;
      }
      pay.disabled = true;
      pay.className = S.result.ok ? 'ok' : 'warn';
      pay.textContent = S.result.label;
      pay.title = S.result.label;
      return;
    }
    pay.title = '';
    const v = variant();
    if (!S.product || !S.product.supported || !v || !v.available) { pay.disabled = true; pay.textContent = 'Pay'; return; }
    $('pp').textContent = money(itemCents());
    pay.disabled = S.run || S.payAfterLookup || !!S.inert;
    if (CHAT) {
      // The button carries the state: loading, paying and queued are explicit flags, not guessed from the text.
      if (S.run && S.queued) { pay.className = 'busy'; pay.textContent = 'Waiting for the checkout...'; return; }
      if (S.run && !S.waiting) { pay.className = 'busy'; pay.textContent = 'Pay ' + money(S.prices.total_cents); return; }
      if (S.prices && S.ready) { pay.textContent = 'Pay ' + money(S.prices.total_cents); return; }
      if (S.stageRequested || S.payAfterLookup || S.run) pay.className = 'loading';
      pay.append('Pay ' + money(itemCents()) + ' ');
      const sm = document.createElement('small'); sm.textContent = '+ shipping & tax'; pay.appendChild(sm);
      return;
    }
    if (S.payAfterLookup || (S.run && S.waiting)) {  // one click: the dry run goes on by itself once the total is in
      const span = document.createElement('span'); span.className = 'dots'; span.textContent = 'Getting shipping and tax';
      pay.appendChild(span); return;
    }
    if (S.prices && S.ready) { pay.textContent = 'Pay ' + money(S.prices.total_cents); return; }  // only once staged
    pay.append('Pay ' + money(itemCents()) + ' ');
    const small = document.createElement('small'); small.textContent = '+ shipping & tax'; pay.appendChild(small);
  }

  function onLink() {
    clearTimeout(linkTimer);
    const url = $('link').value.trim();
    if (!/^https?:\/\/\S+\.\S+/.test(url)) return;
    S.linkPending = true;  // a Pay pressed now waits for this link's lookup, then runs for it
    linkTimer = setTimeout(() => lookup(url), 400);
  }

  async function lookup(url) {
    const gen = ++S.gen;
    S.linkPending = true;
    const payAfter = S.payAfterLookup;  // a Pay pressed after this link was typed goes on with it
    cancelPending();
    S.payAfterLookup = payAfter;
    S.stageRequested = false; S.stageRun = null; S.ready = false; S.method = '';
    S.result = null;
    openWatch('Looking up the product');  // the live view starts with the link (Tomer, 2026-12-11)
    S.product = null; S.prices = null; S.staged = false; render();
    say('Looking up the product', 'wait');
    const t0 = performance.now();
    let data;
    try { data = await post('/api/lookup', { url }); }
    catch (e) { if (gen === S.gen) { S.linkPending = false; S.payAfterLookup = false; render(); say(e.message, 'bad'); } return; }
    if (gen !== S.gen) return;
    S.linkPending = false;
    S.timings = { lookup: performance.now() - t0 };
    showProduct(data.product);
    if (!data.product.supported) {
      S.payAfterLookup = false;
      say('Exact checkout for this kind of store is coming soon. Shopify stores work today.', 'bad');
      render(); return;
    }
    render(); restage(0);
    if (S.payAfterLookup) { S.payAfterLookup = false; pay(); }
  }

  function showProduct(p) {
    S.product = p;
    $('more').hidden = false;
    $('pname').textContent = p.name || 'Product';
    $('pstore').textContent = p.store || '';
    const pic = $('pic');
    if (p.image) { pic.src = p.image; pic.hidden = false; $('nopic').hidden = true; }
    else { pic.removeAttribute('src'); pic.hidden = true; $('nopic').hidden = false; }
    $('qty').textContent = '1';
    $('qtyrow').hidden = !!p.quantity_fixed;
    for (const row of document.querySelectorAll('#choices .ch.opt-row')) row.remove();
    const first = (p.variants || []).find(v => v.available) || (p.variants || [])[0];
    for (const [name, values] of Object.entries(p.options || {})) {
      const row = document.createElement('div'); row.className = 'ch opt-row';
      const label = document.createElement('label'); label.className = 'cl'; label.textContent = name;
      const sel = document.createElement('select'); sel.dataset.name = name;
      sel.id = 'opt-' + Math.random().toString(36).slice(2, 8); label.htmlFor = sel.id;
      for (const value of values) {
        const o = document.createElement('option'); o.value = value; o.textContent = value; sel.appendChild(o);
      }
      if (first && first.options && first.options[name]) sel.value = first.options[name];
      sel.addEventListener('change', () => changed());
      row.append(label, sel); $('choices').appendChild(row);
    }
  }

  function changed() {
    if (S.inert) return;
    cancelPending();
    S.stageRequested = false;
    S.result = null; S.prices = null; S.staged = false; render();
    const v = variant();
    if (!v || !v.available) { say("That choice isn't available", 'bad'); return; }
    restage();
  }

  async function refreshPrice() {
    const gen = S.gen;
    try {
      const data = await post('/api/prestage', order());
      if (gen === S.gen && !S.prices && data.prices && data.prices.total_cents != null) {
        S.prices = data.prices; S.ready = true; render(); say(includes(data.prices));
      }
    } catch (e) { /* the waiting Pay or the next change says what's wrong */ }
  }

  function restage(delay = 1000) {
    clearTimeout(stageTimer);
    if (!S.product || !S.product.supported) return;
    S.prices = null; S.staged = false; S.ready = false; S.stageRequested = true; S.failure = ''; render();
    startHandoff();
    say('Getting shipping and tax', 'wait');
    const gen = S.gen;
    stageTimer = setTimeout(async () => {
      if (gen !== S.gen) return;
      try {
        const data = await post('/api/prestage', order());
        S.staged = true;
        if (data.prices && data.prices.total_cents != null && gen === S.gen) {  // already staged: its price
          S.prices = data.prices; S.ready = true; render(); say(includes(data.prices));
        }
      }
      catch (e) {
        if (gen !== S.gen) return;
        S.stageRequested = false; S.failure = e.message; render();  // shown once, in the message line
        say(e.message, 'bad');
      }
    }, delay);
  }

  // Captions for the chat page's "Behind the scenes", from this widget's own events (plain words, no engine terms).
  function caption(e, host) {
    if (e.type === 'product') { const p = e.product || {}; return p.store ? 'Found it at ' + p.store : 'Found the product'; }
    if (e.type === 'phase' && e.phase === 'staging') return "Opening the store's checkout";
    if (e.type === 'pacing') return "Waiting a few seconds so stores aren't hit too fast";
    if (host.type === 'stage' && host.status === 'done') {
      if (host.name === 'checkout_open') return 'Filling in the email and address';
      if (host.name === 'details_filled') return 'Waiting for shipping and tax';
      if (host.name === 'card_typed') return 'Checking the total';
    }
    if (host.type === 'full_price' && host.total_cents != null)
      return `Shipping ${money(host.shipping_cents || 0)} · tax ${money(host.tax_cents || 0)} · total ${money(host.total_cents)}`;
    if (host.type === 'ready_to_pay') return 'Ready to pay · stopped at the payment step';
    if (host.type === 'outcome') return host.status === 'dry_run_ok'
      ? 'Dry run: stopped before Place order' + (host.total_cents ? ' at ' + money(host.total_cents) : '')
      : 'The run stopped before paying';
    if (host.type === 'error') return "The store's checkout could not be finished";
    return '';
  }

  function onEvent(e) {
    if (S.inert) return;
    const host = e.host || {};
    const words = caption(e, host);
    if (words) tell({ type: 'ec-caption', text: words });
    if (host.type === 'stage' && host.status === 'done') S.timings[host.name] = host.ms;
    // Only the CURRENT staging run counts: its id comes with its "staging" phase; its price shows at once, and
    // a waiting Pay goes on only when that same run is ready (the engine has finished staging it).
    if (e.type === 'phase' && e.phase === 'staging') { S.stageRun = e.run; S.ready = false; }
    if ((e.type === 'ready' || e.type === 'prices') && e.method && (!S.stageRun || e.run === S.stageRun))
      S.method = METHODS[e.method] || e.method;
    if (e.type === 'ready' && (!S.stageRun || e.run === S.stageRun)) {
      if (e.link_ms) S.timings.link_to_ready = e.link_ms;
      S.ready = true;
      render();  // "Pay $total" (and the chat's "priced" state) only now: prices come before ready
      // Ready, but its price event came before a re-paste cleared it (the same order's staging was already on
      // its way, so no new price event comes): ask for the staged price once.
      if (!S.prices && S.product && S.product.supported) refreshPrice();
    }
    if (e.type === 'error' && S.run && S.waiting && e.where === 'prestage') {
      S.pending = null; S.waiting = false; S.run = false; render();
      say(e.message || 'The checkout could not be opened', 'bad'); return;
    }
    if (e.type === 'prices' && (!S.run || S.waiting) && (!S.stageRun || !e.run || e.run === S.stageRun)) {
      const p = e.prices || {};
      if (p.total_cents == null || p.shipping_cents == null) return;
      S.prices = p; if (e.link_ms) S.timings.link_to_price = e.link_ms;
      render();
      say(includes(p) + (S.method ? ` · ${S.method}` : ''));
    }
    if (e.type === 'error' && !S.run) {
      const why = e.message || 'The checkout could not be opened';
      if (e.where === 'prestage') { S.stageRequested = false; S.failure = why; render(); }
      say(why, 'bad');
    }
    if (e.type === 'queued') {
      if (S.run && CHAT) { S.queued = true; render(); }  // the button says "Waiting for the checkout..."
      else say(e.message || 'Starting in a few seconds...', 'wait');
    }
    if (e.type === 'pacing' && !S.prices) say(`Waiting ${e.seconds} s so stores aren't hit too fast`, 'wait');
  }

  // "Includes $7.95 shipping and $3.69 tax", "Includes $5.63 shipping, no tax", "Includes free shipping and $2.16 tax".
  function includes(p) {
    const ship = p.shipping_cents ? money(p.shipping_cents) + ' shipping' : 'free shipping';
    return p.tax_cents ? `Includes ${ship} and ${money(p.tax_cents)} tax` : `Includes ${ship}, no tax`;
  }

  // The live view: one stream per link for this visitor; frames come as soon as the engine opens the store.
  function openWatch(caption) {
    if (!watch) return;
    watch.close();
    watch.open('/api/watch?s=' + encodeURIComponent(csrf));
    const p = watch.panel.querySelector('p');
    if (p) { p.hidden = false; p.textContent = caption; }
  }

  // No frame within 5 s of the run starting: say so instead of waiting (and never a broken picture).
  let liveTimer = null;
  function liveCheck() {
    clearTimeout(liveTimer);
    if (!watch) return;
    liveTimer = setTimeout(() => {
      const img = watch.panel.querySelector('img'), caption = watch.panel.querySelector('p');
      if (watch.isOpen() && img && img.hidden && caption) { caption.hidden = false; caption.textContent = 'Live view unavailable for this run'; }
    }, 5000);
  }

  function shortReason(outcome) {
    if (outcome.status === 'asked') return `total is now ${money(outcome.total_cents)}`;
    const text = String(outcome.message || 'the dry run stopped').replace(/^(stopped|dry run)\s*:\s*/i, '');
    return text.length > 40 ? text.slice(0, 39) + '…' : text;
  }

  // Run again: the dry run used up the store's checkout, so shipping and tax are fetched again first.
  $('again').addEventListener('click', () => { if (S.product && S.product.supported) changed(); });
  for (const id of ['cn', 'ex', 'cv']) $(id).addEventListener('input', () => { if (S.result) changed(); });

  async function waitFull(token) {
    const done = () => S.prices && S.ready;
    let priced = 0;
    const until = Date.now() + 60000;  // at most a minute, by the clock
    for (let i = 0; Date.now() < until && !done() && S.pending === token; i++) {
      await new Promise(r => setTimeout(r, 100));
      // Priced but no "ready" seen (missed or late): every 2 s ask the server whether it is staged.
      if (S.prices && !S.ready && ++priced % 20 === 0) await confirmStaged();
    }
    return S.pending === token && !!done();
  }

  async function confirmStaged() {
    const gen = S.gen;
    try {
      const data = await post('/api/prestage', order());
      if (gen === S.gen && data.prices && data.prices.total_cents != null) { S.prices = data.prices; S.ready = true; }
    } catch (e) { /* keep waiting; the timeout says so */ }
  }

  // A change while Pay waits for the total cancels that pending Pay (Tomer, 2026-12-11).
  function cancelPending() {
    if (!(S.run && S.waiting)) return;
    S.pending = null; S.waiting = false; S.run = false;
    say('Pay cancelled: something changed', 'bad');
  }

  async function pay(ev) {
    if (ev) ev.preventDefault();
    if (S.inert) return;
    if (CHAT && S.result && !S.result.ok) { changed(); return; }  // "Try again": fresh shipping and tax first
    if (S.linkPending) {  // the link was just changed: look it up first, then this Pay goes on for it
      if (!TEST.has($('cn').value.replace(/\D/g, ''))) { say('Demo takes the test card only: 4242 4242 4242 4242.', 'bad'); return; }
      S.payAfterLookup = true; say('Looking up the product, then the dry run goes on by itself', 'wait'); render(); return;
    }
    if (S.run || !S.product) return;
    const number = $('cn').value.replace(/\D/g, '');
    if (!TEST.has(number)) { say('Demo takes the test card only: 4242 4242 4242 4242.', 'bad'); return; }
    const token = {};
    S.pending = token; S.waiting = !(S.prices && S.ready); S.run = true; render();
    startHandoff();
    const caption = watch && watch.panel.querySelector('p');
    if (watch && (!watch.isOpen() || (caption && !caption.hidden && /finished|ended|unavailable/i.test(caption.textContent))))
      openWatch('Waiting for the run');  // the earlier stream ended: a fresh one for this run
    if (S.waiting) {
      if (!S.stageRequested) restage(0);  // never a second pre-stage while one is on its way
      say('Getting shipping and tax, then the dry run goes on by itself', 'wait');
      const ok = await waitFull(token);
      if (S.pending !== token) { render(); return; }  // cancelled by a change
      S.waiting = false;
      if (!ok) { S.run = false; say('The store never showed its total, so nothing was typed', 'bad'); render(); return; }
      render();
    }
    say('Typing the test card and checking the total', 'wait');
    const t0 = performance.now();
    liveCheck();
    let shown = S.prices.total_cents;
    const send = confirmed => post('/api/pay', { ...order(), consent: true, shown_total_cents: shown,
      confirmed_total_cents: confirmed,
      card: { number: $('cn').value, expiry: $('ex').value.replace(/\s/g, ''), cvc: $('cv').value } });
    try {
      let outcome;
      try { ({ outcome } = await send(null)); }
      catch (err) {
        // The server's staged checkout didn't match (it was replaced or not ready): stage once more and go on.
        if (!/wait for the full price/i.test(err.message)) throw err;
        S.waiting = true; restage(0); render();
        say('Getting shipping and tax again', 'wait');
        if (!(await waitFull(token))) { if (S.pending === token) throw new Error('The store never showed its total'); render(); return; }
        S.waiting = false; shown = S.prices.total_cents; render();
        ({ outcome } = await send(null));
      }
      // Demo only (dry run, test card): the store's total moved while the card went in, so the dry run goes
      // on with the new total at once instead of asking. The real-purchase page always asks.
      if (outcome.status === 'asked' && outcome.total_cents) ({ outcome } = await send(outcome.total_cents));
      const t = S.timings, parts = [];
      if (t.link_to_price) parts.push('price ' + secs(t.link_to_price));
      if (t.link_to_ready) parts.push('card ready ' + secs(t.link_to_ready));
      if (t.card_typed) parts.push('card typed ' + secs(t.card_typed));
      parts.push('pay ' + secs(performance.now() - t0));
      if (S.method) parts.push('via ' + S.method);
      S.queued = false;
      S.result = outcome.status === 'dry_run_ok'
        ? { ok: true, label: `Dry run done ✓ ${money(outcome.total_cents)}` }
        : { ok: false, label: 'Stopped: ' + shortReason(outcome), reason: human(outcome.message) };
      if (outcome.status === 'dry_run_ok') {
        $('msg').textContent = '';
        const b = document.createElement('b'); b.className = 'ok'; b.textContent = 'Dry run done';
        $('msg').append(b, `, stopped before Place order at ${money(outcome.total_cents)} · ${parts.join(', ')}`);
      } else if (outcome.status === 'asked') {
        say(`The store's total is now ${money(outcome.total_cents)}, so nothing was pressed. Press Pay to try again.`, 'bad');
      } else say(human(outcome.message || 'The dry run stopped'), 'bad');
    } catch (e) {
      say(e.message, 'bad');
      S.queued = false;
      S.result = { ok: false, label: 'Stopped: ' + shortReason({ message: e.message }), reason: e.message };
    }
    S.run = false; S.prices = null; S.staged = false; S.ready = false; S.stageRequested = false; render();
  }

  // Ship-to panel, drag handle and arrow keys: as in the mockup.
  function shipSum() {
    const v = ['ad', 'ci'].map(k => $(k).value.trim()).filter(Boolean);
    const tail = [$('st').value.trim(), $('zp').value.trim()].filter(Boolean).join(' ');
    if (tail) v.push(tail);
    const el = $('shipsum'); el.textContent = v.length ? v.join(', ') : 'Add address'; el.className = v.length ? '' : 'ph';
  }
  function ship(open) {
    const was = !$('shippanel').hidden;
    $('shippanel').hidden = !open; $('shipbtn').setAttribute('aria-expanded', open);
    if (open) $('ad').focus(); else { shipSum(); if (was) addressChanged(); }
  }
  let addressKey = '';
  function addressChanged() {
    const key = JSON.stringify(buyer());
    if (key !== addressKey) { addressKey = key; if (S.product && S.product.supported) changed(); }
  }
  $('shipbtn').addEventListener('click', () => ship($('shippanel').hidden));
  $('shipdone').addEventListener('click', () => { ship(false); $('shipbtn').focus(); });
  $('shippanel').addEventListener('keydown', e => {
    if (e.key === 'Escape' || e.key === 'Enter') { e.preventDefault(); ship(false); $('shipbtn').focus(); }
  });
  if (!CHAT) document.addEventListener('pointerdown', e => {
    if (!$('shippanel').hidden && !e.target.closest('#shippanel,#shipbtn')) ship(false);
  });
  for (const id of ['em', 'nm']) $(id).addEventListener('change', addressChanged);
  const w = $('w'), h = $('h') || document.createElement('div');
  const FIXED = LANDING || LINKPAGE;  // in a page or a frame: no dragging
  function place(x, y) {
    if (FIXED) return;
    const r = w.getBoundingClientRect();
    w.style.left = Math.max(60 - r.width, Math.min(innerWidth - 60, x)) + 'px';
    w.style.top = Math.max(0, Math.min(innerHeight - 40, y)) + 'px';
  }
  let d = null;
  for (const el of FIXED ? [] : [h, w]) {
    el.addEventListener('pointerdown', e => {
      if (el === w && e.target.closest('input,button,label,select,output,img')) return;
      const r = w.getBoundingClientRect(); d = { dx: e.clientX - r.left, dy: e.clientY - r.top };
      w.setPointerCapture(e.pointerId); w.classList.add('drag');
    });
  }
  w.addEventListener('pointermove', e => { if (d) place(e.clientX - d.dx, e.clientY - d.dy); });
  const end = () => { d = null; w.classList.remove('drag'); };
  w.addEventListener('pointerup', end); w.addEventListener('pointercancel', end);
  h.addEventListener('keydown', e => {
    const k = { ArrowLeft: [-20, 0], ArrowRight: [20, 0], ArrowUp: [0, -20], ArrowDown: [0, 20] }[e.key];
    if (!k) return; e.preventDefault();
    const r = w.getBoundingClientRect(); place(r.left + k[0], r.top + k[1]);
  });
  addEventListener('resize', () => { const r = w.getBoundingClientRect(); place(r.left, r.top); });

  for (const b of document.querySelectorAll('.qb')) b.addEventListener('click', () => {
    const q = Math.min(9, Math.max(1, qty() + +b.dataset.d));
    if (q === qty()) return;
    $('qty').textContent = q; changed();
  });
  $('link').addEventListener('input', onLink);
  // "Report a problem" (local owner demo only): the note goes with the latest run's id and store.
  $('report-open').addEventListener('click', () => { $('report-box').hidden = false; $('report-note').focus(); });
  const sendReport = async () => {
    const note = $('report-note').value.trim();
    if (!note) return;
    try { await post('/api/report', { note }); $('report-said').textContent = 'Thanks, saved.'; $('report-note').value = ''; $('report-box').hidden = true; }
    catch (e) { $('report-said').textContent = e.message; }
  };
  $('report-send').addEventListener('click', sendReport);
  $('report-note').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); sendReport(); } });
  const useLink = url => { $('link').value = url; onLink(); };
  $('random').addEventListener('click', async () => {
    $('random').disabled = true;
    try { useLink((await post('/api/random', {})).url); }
    catch (e) { say(e.message, 'bad'); }
    finally { $('random').disabled = false; }
  });
  $('frm').addEventListener('submit', pay);
  window.addEventListener('pagehide', () => {
    if (!S.run) post('/api/cancel', {}, true).catch(() => {});  // never cancel a dry run in flight
    events.close();
  });

  for (const k in SAMPLE) $(k).value = SAMPLE[k];
  shipSum(); addressKey = JSON.stringify(buyer()); render();
  const events = new EventSource('/api/events?s=' + encodeURIComponent(csrf));
  events.onmessage = e => { let d; try { d = JSON.parse(e.data); } catch (x) { return; } onEvent(d); };
  if (!LANDING && !$('link').value && $('link').dataset.sample) {  // the link page's product: looked up at once
    $('link').value = $('link').dataset.sample;
    onLink();
  }
  if (CHAT) chatLayout();
  // The chat page retires an older checkout when a newer one appears: it stops listening and takes no part.
  window.addEventListener('message', e => {
    if (e.origin !== location.origin || e.source !== window.parent || !e.data || e.data.type !== 'ec-inert') return;
    S.inert = true; clearTimeout(stageTimer); clearTimeout(linkTimer); events.close();
    for (const el of document.querySelectorAll('input,button,select')) el.disabled = true;
    render();
  });
  if (CHAT) {
    new ResizeObserver(() => tell({ type: 'ec-size', height: Math.ceil(w.getBoundingClientRect().height) })).observe(w);
    w.removeAttribute('role');
  }

  // The chat variant's address: always open, on the widget's own cell grid (Address | Apt + City | State + ZIP).
  function chatLayout() {
    const panel = $('shippanel');
    const cell = (input, label) => {
      const c = document.createElement('div'); c.className = 'c';
      const l = document.createElement('label'); l.htmlFor = input.id; l.textContent = label;
      c.append(l, input); return c;
    };
    const row = (...cells) => { const r = document.createElement('div'); r.className = 'r'; r.append(...cells); return r; };
    const apt = document.createElement('input'); apt.id = 'ap'; apt.autocomplete = 'address-line2'; apt.placeholder = 'Apt, suite';
    const [ad, ci, st, zp] = ['ad', 'ci', 'st', 'zp'].map($);
    ad.placeholder = 'Street and number'; ci.placeholder = 'City'; st.placeholder = 'State'; zp.placeholder = 'ZIP';
    st.maxLength = 2; st.autocapitalize = 'characters'; zp.maxLength = 10; zp.inputMode = 'numeric';
    st.addEventListener('input', () => { st.value = st.value.replace(/[^a-z]/gi, '').toUpperCase(); });
    panel.textContent = '';
    panel.append(row(cell(ad, 'Address')), row(cell(apt, 'Apt (optional)'), cell(ci, 'City')), row(cell(st, 'State'), cell(zp, 'ZIP')));
    panel.hidden = false;
    for (const input of [ad, apt, ci, st, zp]) input.addEventListener('change', addressChanged);
  }
  const r = w.getBoundingClientRect();
  const beside = innerWidth >= 1200 ? 16 + 520 : 0;  // the live view sits to the right on wide screens
  place((innerWidth - r.width - beside) / 2, Math.max(40, Math.min(140, (innerHeight - 380) / 2)));
})();
