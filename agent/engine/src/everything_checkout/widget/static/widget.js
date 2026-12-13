// Everything Checkout embed script. On the host page:
//   <script src="https://<widget origin>/widget.js" data-host-key="hk_..." async></script>
//   <div data-everything-checkout data-product-url="https://store.example/products/x"></div>
// or EverythingCheckout.mount(el, {productUrl}), EverythingCheckout.buyLink(url), EverythingCheckout.on(type, fn).
// Events come only from our iframe, only from our origin, and carry no card data (PRD-widget R1, R3).
(() => {
  const script = document.currentScript;
  if (!script || window.EverythingCheckout) return;
  const ORIGIN = new URL(script.src).origin;
  const KEY = script.dataset.hostKey || '';
  const frames = new Set();
  const handlers = {};
  const backlog = []; // events that arrived before anyone listened (replayed by on())

  function mount(container, opts = {}) {
    const frame = document.createElement('iframe');
    let src = ORIGIN + '/w?k=' + encodeURIComponent(KEY);
    if (opts.productUrl) src += '&u=' + encodeURIComponent(opts.productUrl);
    frame.src = src;
    frame.title = 'Checkout';
    frame.style.cssText = 'width:100%;max-width:560px;height:640px;border:0;display:block;color-scheme:normal';
    frame.referrerPolicy = 'strict-origin';
    container.appendChild(frame);
    frames.add(frame);
    return frame;
  }

  function emit(type, data, frame) {
    const listeners = [...(handlers[type] || []), ...(handlers['*'] || [])];
    if (!listeners.length && backlog.length < 100) backlog.push([type, data]);
    for (const fn of listeners) {
      try { fn(data, type); } catch (e) { setTimeout(() => { throw e; }); }
    }
    frame.parentNode && frame.parentNode.dispatchEvent(new CustomEvent('everything-checkout', { detail: { type, data } }));
  }

  window.addEventListener('message', e => {
    if (e.origin !== ORIGIN) return;
    const frame = [...frames].find(f => f.contentWindow === e.source);
    const d = e.data;
    if (!frame || !d || d.ec !== 1 || typeof d.type !== 'string') return;
    if (d.type === 'resize') {
      const h = Number(d.data && d.data.height) || 0;
      frame.style.height = Math.min(2000, Math.max(240, h + 4)) + 'px';
      return;
    }
    emit(d.type, d.data || {}, frame);
  });

  function buyLink(productUrl) {
    const overlay = document.createElement('div');
    overlay.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.45);display:flex;align-items:flex-start;' +
      'justify-content:center;padding:24px 12px;overflow:auto;z-index:2147483000';
    const box = document.createElement('div');
    box.style.cssText = 'background:#fff;border-radius:14px;padding:8px;width:100%;max-width:560px;position:relative';
    const close = document.createElement('button');
    close.type = 'button'; close.textContent = '×'; close.setAttribute('aria-label', 'Close');
    close.style.cssText = 'position:absolute;top:4px;right:8px;border:0;background:none;font-size:24px;cursor:pointer';
    close.onclick = () => overlay.remove();
    box.appendChild(close);
    overlay.appendChild(box);
    document.body.appendChild(overlay);
    return mount(box, { productUrl });
  }

  function on(type, fn) {
    (handlers[type] = handlers[type] || []).push(fn);
    for (const [t, data] of backlog.filter(([t]) => type === '*' || t === type)) {
      try { fn(data, t); } catch (e) { setTimeout(() => { throw e; }); }
    }
  }

  window.EverythingCheckout = { mount, buyLink, on };
  const auto = () => document.querySelectorAll('[data-everything-checkout]').forEach(el => {
    if (!el.dataset.ecMounted) { el.dataset.ecMounted = '1'; mount(el, { productUrl: el.dataset.productUrl }); }
  });
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', auto); else auto();
})();
