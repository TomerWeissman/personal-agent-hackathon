// <everything-checkout>: the whole checkout as one self-contained web component (shadow DOM, no libraries).
// Today the local page hosts it; later any app, store or chat embeds the same element. It talks only to the
// engine's small API: /api/lookup, /api/prestage, /api/pay, /api/cancel and the /api/events stream.
// Store data (names, prices) is always set with textContent, never as HTML.
(() => {
  const DEBOUNCE_MS = 1000;
  const money = c => c == null ? '?' : '$' + (c / 100).toFixed(2);
  const secs = ms => ms == null ? '' : (ms / 1000).toFixed(2) + ' s';

  const CSS = `
    :host { display: block; color: #1b1b1b; }
    .card { background: #fff; border-radius: 14px; padding: 18px; box-shadow: 0 1px 4px rgba(0,0,0,.08); }
    h1 { font-size: 18px; margin: 0 0 4px; } .sub { margin: 0 0 12px; }
    label { display: block; font-size: 12px; color: #555; margin: 8px 0 2px; }
    input, select { width: 100%; box-sizing: border-box; padding: 9px 10px; border: 1px solid #ccc;
      border-radius: 8px; font: inherit; }
    .row { display: flex; gap: 8px; } .row > div { flex: 1; }
    .item { margin: 10px 0; padding: 10px; background: #f6f6f4; border-radius: 8px; }
    .item .name { font-weight: 600; } .muted { color: #777; font-size: 13px; }
    table { width: 100%; border-collapse: collapse; margin-top: 6px; }
    td { padding: 2px 0; } td:last-child { text-align: right; } tr.total td { font-weight: 700; border-top: 1px solid #ddd; }
    button { width: 100%; margin-top: 14px; padding: 13px; border: 0; border-radius: 10px; font: inherit;
      font-weight: 700; background: #1a5cff; color: #fff; cursor: pointer; }
    button[disabled] { background: #9db4ef; cursor: default; }
    button.secondary { background: #e4e4e4; color: #222; }
    .toggle { display: flex; align-items: center; gap: 8px; margin-top: 12px; font-size: 14px; }
    .toggle input { width: auto; }
    .status { margin-top: 10px; min-height: 20px; font-size: 14px; }
    .status.err { color: #b00020; } .status.ok { color: #0a7a32; }
    details { margin-top: 12px; font-size: 13px; } .timings td { font-variant-numeric: tabular-nums; }
    .ask { display: none; gap: 8px; } .ask.on { display: flex; }
    section + section { margin-top: 10px; }
  `;

  const HTML = `
    <div class="card">
      <h1>Let your customers buy anything, directly on your site.</h1>
      <p class="muted sub">Add any product from any online store to your site. Your customers check out without leaving.</p>
      <section>
        <label for="url">Product link</label>
        <input id="url" type="url" placeholder="Paste a product link" autocomplete="off">
        <div class="item" id="item" hidden>
          <div class="name" id="itemName"></div>
          <div class="muted" id="itemMeta"></div>
          <div id="options"></div>
          <table id="summary"></table>
        </div>
      </section>
      <section>
        <div class="row"><div><label for="email">Email</label><input id="email" type="email" autocomplete="email"></div>
          <div><label for="phone">Phone</label><input id="phone" type="tel" autocomplete="tel"></div></div>
        <label for="name">Full name</label><input id="name" autocomplete="name">
        <label for="line1">Address</label><input id="line1" autocomplete="address-line1">
        <label for="line2">Apartment, suite (optional)</label><input id="line2" autocomplete="address-line2">
        <div class="row"><div><label for="city">City</label><input id="city" autocomplete="address-level2"></div>
          <div><label for="state">State</label><input id="state" maxlength="2" placeholder="IL" autocomplete="address-level1"></div>
          <div><label for="zip">ZIP</label><input id="zip" autocomplete="postal-code"></div></div>
      </section>
      <section id="cardsec">
        <label for="number">Card number</label><input id="number" inputmode="numeric" autocomplete="cc-number">
        <div class="row"><div><label for="expiry">Expiry (MM/YY)</label><input id="expiry" autocomplete="cc-exp" placeholder="MM/YY"></div>
          <div><label for="cvc">Security code</label><input id="cvc" inputmode="numeric" autocomplete="cc-csc"></div></div>
      </section>
      <section id="cardboxwrap" hidden><label>Card</label>
        <iframe id="cardbox" title="Card" style="width:100%;height:132px;border:0;display:block"></iframe></section>
      <p class="muted" id="consent" hidden></p>
      <div class="toggle" id="drywrap"><input type="checkbox" id="dry" checked><label for="dry" style="margin:0">Dry run (stop before Place order)</label></div>
      <button id="pay" disabled>Pay</button>
      <div class="ask" id="ask"><button id="yes">Pay</button><button id="no" class="secondary">Don't pay</button></div>
      <div class="status" id="status"></div>
      <details open><summary>Timings</summary><table class="timings" id="timings"></table></details>
    </div>`;

  class EverythingCheckout extends HTMLElement {
    connectedCallback() {
      this.api = this.getAttribute('api') || '';
      this.csrf = this.getAttribute('csrf') || '';
      const root = this.attachShadow({ mode: 'open' }); // isolation comes from our cross-origin iframe
      root.innerHTML = `<style>${CSS}</style>${HTML}`;
      this.$ = id => root.getElementById(id);
      this.product = null; this.prices = null; this.ready = false; this.stagingRun = null;
      this.linkT0 = null; this.timer = null; this.lastUrl = ''; this.paying = false; this.askTotal = null;
      if (this.getAttribute('allow-real') !== '1') {
        this.$('dry').disabled = true;
        this.$('dry').title = 'Real orders are off on this machine';
      }
      // Widget mode (PRD-widget R4, R8): the card lives only in our card box iframe. On Pay the card box sends
      // the card with this order straight to the engine and hands back only the outcome. Dry run is fixed on.
      this.widget = this.hasAttribute('card-box');
      if (this.widget) {
        this.$('cardsec').remove();
        this.$('drywrap').hidden = true;
        this.$('cardboxwrap').hidden = false;
        this.$('cardbox').src = this.getAttribute('card-box');
        this.payWaiters = [];
        window.addEventListener('message', e => {
          if (e.origin !== location.origin || e.source !== this.$('cardbox').contentWindow) return;
          const d = e.data || {};
          if (d.ec === 'paid' || d.ec === 'pay-error') { const w = this.payWaiters.shift(); if (w) w(d); }
        });
      }
      this.$('url').addEventListener('input', () => this.onLink());
      for (const id of ['email', 'phone', 'name', 'line1', 'line2', 'city', 'state', 'zip'])
        this.$(id).addEventListener('input', () => this.schedule());
      this.$('pay').addEventListener('click', () => this.pay());
      this.$('yes').addEventListener('click', () => this.pay(this.askTotal));
      this.$('no').addEventListener('click', () => { this.showAsk(false); this.say('Not paid.'); this.clearCard(); });
      this.events = new EventSource(this.api + '/api/events' + (this.widget ? '?s=' + encodeURIComponent(this.csrf) : ''));
      this.events.onmessage = e => this.onEvent(JSON.parse(e.data));
      window.addEventListener('pagehide', () => this.post('/api/cancel', {}, true));
      this.render();
      const preset = this.getAttribute('product-url');
      if (preset) {
        // Look up only once the event stream is open, so the price event isn't missed.
        let started = false;
        const go = () => { if (started) return; started = true; this.$('url').value = preset; this.onLink(); };
        this.events.addEventListener('open', go, { once: true });
        setTimeout(go, 3000);
      }
    }

    async post(path, body, keepalive = false) {
      const r = await fetch(this.api + path, { method: 'POST', keepalive, credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-EC-CSRF': this.csrf }, body: JSON.stringify(body) });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(data.error || ('HTTP ' + r.status));
      return data;
    }

    say(text, kind = '') { const s = this.$('status'); s.textContent = text; s.className = 'status ' + kind; }

    timing(label, ms) {
      const row = document.createElement('tr');
      const a = document.createElement('td'); a.textContent = label;
      const b = document.createElement('td'); b.textContent = secs(ms);
      row.append(a, b); this.$('timings').append(row);
    }

    async onLink() {
      const url = this.$('url').value.trim();
      if (url === this.lastUrl || !/^https?:\/\/\S+\.\S+/.test(url)) return;
      this.lastUrl = url; this.linkT0 = performance.now();
      this.product = null; this.prices = null; this.ready = false; this.$('timings').textContent = '';
      this.say('Looking up the price...');
      try {
        // With the address already filled in, the engine opens the checkout as soon as the price is in.
        const b = this.buyer();
        const ready = b.email.includes('@') && b.name.includes(' ') && b.line1 && b.city && b.state.length === 2 && b.zip;
        const data = await this.post('/api/lookup', ready ? { url, buyer: b, quantity: 1 } : { url });
        if (url !== this.lastUrl) return;
        this.product = data.product;
        this.timing(`Price lookup (${data.product.lookup || 'store'})`, performance.now() - this.linkT0);
        this.say('');
        this.drawOptions();
        this.schedule();
      } catch (e) { this.say(e.message, 'err'); }
      this.render();
    }

    drawOptions() {
      const box = this.$('options'); box.textContent = '';
      for (const [name, values] of Object.entries(this.product.options || {})) {
        const label = document.createElement('label'); label.textContent = name;
        const select = document.createElement('select'); select.dataset.option = name;
        const blank = document.createElement('option'); blank.value = ''; blank.textContent = 'Choose ' + name;
        select.append(blank);
        for (const v of values) { const o = document.createElement('option'); o.value = v; o.textContent = v; select.append(o); }
        select.addEventListener('change', () => this.schedule());
        box.append(label, select);
      }
    }

    chosen() {
      const out = {};
      for (const s of this.shadowRootSelects()) out[s.dataset.option] = s.value;
      return out;
    }
    shadowRootSelects() { return [...this.$('options').querySelectorAll('select')]; }

    buyer() {
      const v = id => this.$(id).value.trim();
      return { email: v('email'), phone: v('phone'), name: v('name'), line1: v('line1'), line2: v('line2'),
        city: v('city'), state: v('state').toUpperCase(), zip: v('zip'), country: 'US' };
    }

    complete() {
      if (!this.product) return false;
      if (Object.values(this.chosen()).some(x => !x)) return false;
      const b = this.buyer();
      return !!(b.email.includes('@') && b.name.includes(' ') && b.line1 && b.city && b.state.length === 2 && b.zip);
    }

    order() { return { url: this.product.url, options: this.chosen(), quantity: 1, buyer: this.buyer() }; }

    // About 1 s after typing stops, with everything needed: pre-stage in the background.
    schedule() {
      clearTimeout(this.timer);
      this.prices = null; this.ready = false; this.render();
      if (!this.complete()) return;
      this.timer = setTimeout(async () => {
        try { await this.post('/api/prestage', this.order()); this.say('Getting shipping and tax...'); }
        catch (e) { this.say(e.message, 'err'); }
      }, DEBOUNCE_MS);
    }

    onEvent(ev) {
      this.dispatchEvent(new CustomEvent('ec-event', { detail: ev, bubbles: true, composed: true }));
      if (ev.type === 'phase' && ev.phase === 'staging') { this.stagingRun = ev.run; this.prices = null; this.ready = false; }
      if (ev.type === 'stage' && ev.status !== 'start') this.timing(ev.name + (ev.status === 'failed' ? ' (failed)' : ''), ev.ms);
      if (ev.type === 'note') this.timing('note: ' + ev.text, null);
      if (ev.type === 'prices' && (ev.run === this.stagingRun || this.paying)) {
        this.prices = ev.prices;
        if (!this.paying) {
          this.timing('Link to full price', this.linkT0 ? performance.now() - this.linkT0 : ev.link_ms);
          this.say('');
        }
      }
      if (ev.type === 'ready' && ev.run === this.stagingRun) {
        this.ready = true;
        this.timing('Link to card fields ready', this.linkT0 ? performance.now() - this.linkT0 : ev.link_ms);
      }
      if (ev.type === 'error') this.say(ev.message, 'err');
      this.render();
    }

    render() {
      const p = this.product;
      this.$('item').hidden = !p;
      if (p) {
        this.$('itemName').textContent = p.name;
        this.$('itemMeta').textContent = `${p.store} · ${p.price_known === false ? 'price at checkout' : money(p.price_cents)} · ${p.platform}`;
      }
      const t = this.$('summary'); t.textContent = '';
      const line = (a, b, cls) => { const r = document.createElement('tr'); if (cls) r.className = cls;
        const x = document.createElement('td'); x.textContent = a; const y = document.createElement('td'); y.textContent = b;
        r.append(x, y); t.append(r); };
      if (p && this.prices) {
        line('Item', money(this.prices.subtotal_cents ?? p.price_cents));
        line('Shipping', this.prices.shipping_cents === 0 ? 'Free' : money(this.prices.shipping_cents));
        line('Tax', money(this.prices.tax_cents));
        line('Total', money(this.prices.total_cents), 'total');
      }
      const btn = this.$('pay');
      const full = !!(this.prices && this.prices.total_cents != null);
      btn.disabled = !p || !this.complete() || this.paying || (this.widget && !(full && this.ready));
      if (this.widget) {
        const c = this.$('consent');
        c.hidden = !(p && full);
        if (p && full) c.textContent = `Sold by ${p.store}. Total ${money(this.prices.total_cents)}. ` +
          "Everything Checkout places this order with the store for you, on the store's own terms.";
      }
      if (!p) btn.textContent = 'Pay';
      else if (this.prices && this.prices.total_cents != null) btn.textContent = 'Pay ' + money(this.prices.total_cents);
      else btn.textContent = p.price_known === false ? 'Get the price from the checkout' : `Pay ${money(p.price_cents)} + shipping and tax`;
    }

    showAsk(on) { this.$('ask').classList.toggle('on', on); this.$('pay').hidden = on; }
    clearCard() {
      if (this.widget) { this.$('cardbox').contentWindow.postMessage({ ec: 'clear' }, location.origin); return; }
      for (const id of ['number', 'expiry', 'cvc']) this.$(id).value = '';
    }

    payViaCardBox(body) {
      return new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error('the card box did not answer')), 180000);
        this.payWaiters.push(d => { clearTimeout(timer); d.ec === 'paid' ? resolve(d.outcome) : reject(new Error(d.message || 'card error')); });
        this.$('cardbox').contentWindow.postMessage({ ec: 'pay', body }, location.origin);
      });
    }

    async pay(confirmed = null) {
      if (this.paying) return;
      this.paying = true; this.showAsk(false); this.render();
      this.say(this.prices ? 'Paying...' : 'Getting shipping and tax, then paying if the total is close...');
      const body = { ...this.order(), dry_run: this.widget ? true : this.$('dry').checked,
        shown_total_cents: this.prices ? this.prices.total_cents : null, confirmed_total_cents: confirmed };
      if (this.widget) body.consent = true;
      else body.card = { number: this.$('number').value, expiry: this.$('expiry').value, cvc: this.$('cvc').value };
      const t0 = performance.now();
      try {
        const outcome = this.widget ? await this.payViaCardBox(body) : (await this.post('/api/pay', body)).outcome;
        body.card = null;
        this.timing('Pay pressed to outcome', performance.now() - t0);
        if (outcome.status === 'asked') { this.askTotal = outcome.total_cents; this.$('yes').textContent = 'Pay ' + money(outcome.total_cents); this.showAsk(true); }
        else this.clearCard();
        const ok = outcome.status === 'dry_run_ok' || outcome.status === 'placed';
        this.say(outcome.message + (outcome.order_number ? ' #' + outcome.order_number : ''), ok ? 'ok' : outcome.status === 'asked' ? '' : 'err');
      } catch (e) { body.card = null; this.say(e.message, 'err'); }
      this.paying = false; this.prices = null; this.ready = false; this.render();
    }
  }

  customElements.define('everything-checkout', EverythingCheckout);
})();
