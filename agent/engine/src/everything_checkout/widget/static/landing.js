// The landing page around the demo widget (Tomer's mockups ~/ec/mockups/landing-desktop.html and
// landing-phone.html): the hero sits a little above the middle of the screen on wide screens (--lift), the two
// buttons open their drawers, and the request-access form posts the email to /api/early-access. Opening the
// demo drawer starts nothing: runs start only from the widget (a pasted link, a random store, or Pay).
(() => {
  const full = document.getElementById('full');
  const hero = full.querySelector('.hero2');
  const csrf = document.querySelector('meta[name="ec-csrf"]').content;

  function fit() {
    if (innerWidth <= 900) { hero.style.removeProperty('--lift'); return; }
    const title = hero.querySelector('h1'), ctas = hero.querySelector('.ctas');
    const tall = ctas.getBoundingClientRect().bottom - title.getBoundingClientRect().top;
    const top = hero.getBoundingClientRect().top + scrollY;
    hero.style.setProperty('--lift', Math.max(30, innerHeight * 0.45 - tall / 2 - top) + 'px');
  }
  fit(); addEventListener('resize', fit); addEventListener('load', fit);

  // The hero moves to its new place by transform only (measure, switch, glide back to zero: no layout per frame).
  function glide(change) {
    const before = hero.getBoundingClientRect().top;
    change();
    const shift = before - hero.getBoundingClientRect().top;
    if (Math.abs(shift) < 1 || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    hero.style.willChange = 'transform'; hero.style.transition = 'none'; hero.style.transform = `translateY(${shift}px)`;
    hero.getBoundingClientRect();
    hero.style.transition = 'transform .26s ease-out'; hero.style.transform = '';
    const done = () => { hero.style.willChange = ''; hero.style.transition = ''; };
    hero.addEventListener('transitionend', done, { once: true }); setTimeout(done, 400);
  }

  function panel(name) {
    const was = full.classList.contains(name);
    glide(() => {
      full.classList.remove('open', 'req');
      if (!was) full.classList.add(name);
    });
    for (const a of document.querySelectorAll('[data-p]')) a.setAttribute('aria-expanded', 'false');
    if (was) return;
    if (name === 'open') { const f = document.getElementById('demoframe'); if (f && !f.src) f.src = f.dataset.src; }  // loaded on first open only
    document.querySelector(`[data-p="${name}"]`).setAttribute('aria-expanded', 'true');
    const target = { open: 'demo' }[name];
    if (target) setTimeout(() => document.getElementById(target).scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 500);
    else setTimeout(() => document.getElementById('rqe').focus({ preventScroll: true }), 450);
  }
  // Phones (below 900 px, Tomer 2026-12-13): "Try the demo" is a plain link that opens /demo-chat full screen in a
  // new tab; wider screens open the drawer with the chat and behind the scenes side by side.
  const phone = matchMedia('(max-width:900px)');
  for (const a of document.querySelectorAll('[data-p]')) a.addEventListener('click', e => {
    if (a.dataset.p === 'open' && phone.matches) return;  // the link's own target=_blank does it
    e.preventDefault(); panel(a.dataset.p);
  });
  // The demo chat loads in the background once the page is idle (wide screens only, where the drawer is used), so
  // "Try the demo" opens at once. Loading it contacts no store and asks the chat nothing; it fetches /api/picks.
  const preload = () => { const f = document.getElementById('demoframe'); if (f && !f.src && !phone.matches) f.src = f.dataset.src; };
  if ('requestIdleCallback' in window) requestIdleCallback(preload, { timeout: 3000 }); else setTimeout(preload, 1500);
  const fromHash = { '#demo': 'open', '#request': 'req' }[location.hash];
  if (fromHash && !(fromHash === 'open' && phone.matches)) panel(fromHash);

  const form = document.getElementById('request'), email = document.getElementById('rqe');
  const err = document.getElementById('rqerr'), go = document.getElementById('rqgo');
  form.addEventListener('submit', async e => {
    e.preventDefault();
    err.textContent = '';
    if (!email.checkValidity() || !email.value.trim()) { err.textContent = 'Please enter a valid email.'; email.focus(); return; }
    go.disabled = true;
    try {
      const r = await fetch('/api/early-access', { method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-EC-CSRF': csrf }, body: JSON.stringify({ email: email.value.trim(), website: (document.getElementById('rqw') || {}).value || '' }) });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(data.error || 'Something went wrong. Please try again.');
      form.classList.add('sent');
    } catch (x) { err.textContent = /fetch|network/i.test(x.message) ? 'The connection dropped. Try again.' : x.message; }
    finally { go.disabled = false; }
  });
})();
