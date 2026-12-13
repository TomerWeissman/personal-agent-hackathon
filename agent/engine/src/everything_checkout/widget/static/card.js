// The card box. The only place a card is typed. For the public demo there is no vault (Tomer, 2026-12-11): on
// the widget page's Pay (same origin only) it sends the card with the order straight to /api/pay and hands
// back only the outcome; the widget page never sees the digits. Only processor test cards are accepted, here
// and on the server: this demo never charges anything.
(() => {
  const csrf = document.querySelector('meta[name="ec-csrf"]').content;
  const $ = id => document.getElementById(id);
  const clear = () => { for (const id of ['number', 'expiry', 'cvc']) $(id).value = ''; };
  // Documented processor test numbers (built here so a leak search finds only real leaks).
  const TEST = new Set(['4242'.repeat(4), '4000056655665556', '5555555555554444', '378282246310005']);
  const reply = (msg) => window.parent.postMessage(msg, location.origin);

  window.addEventListener('message', async e => {
    if (e.origin !== location.origin || e.source !== window.parent) return;
    const d = e.data || {};
    if (d.ec === 'clear') { clear(); return; }
    if (d.ec !== 'pay' || !d.body) return;
    let card = { number: $('number').value, expiry: $('expiry').value, cvc: $('cvc').value };
    if (!TEST.has(card.number.replace(/\D/g, ''))) {
      card = null;
      reply({ ec: 'pay-error', message: 'This demo takes only test cards (the 4242 one). Nothing is ever charged.' });
      return;
    }
    try {
      const r = await fetch('/api/pay', { method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-EC-CSRF': csrf },
        body: JSON.stringify({ ...d.body, card }) });
      card = null;
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(data.error || 'the dry run could not start');
      reply({ ec: 'paid', outcome: data.outcome });
    } catch (err) {
      card = null;
      reply({ ec: 'pay-error', message: err.message });
    }
  });
})();
