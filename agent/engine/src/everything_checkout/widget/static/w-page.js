// Inside the widget iframe: forwards host-safe events (already filtered by the server, events.host_event) to
// the embedding page, only after checking that the embedding page's origin is the one this session allows.
(() => {
  const allowed = JSON.parse(document.querySelector('meta[name="ec-host-origins"]').content || '[]');
  const ancestor = (location.ancestorOrigins && location.ancestorOrigins.length)
    ? location.ancestorOrigins[0]
    : (document.referrer ? new URL(document.referrer).origin : '');
  const hostOrigin = window.parent !== window && allowed.includes(ancestor) ? ancestor : null;

  function send(type, data) {
    if (!hostOrigin) return; // a link-out page or an unexpected parent: nothing is posted anywhere
    window.parent.postMessage({ ec: 1, type, data }, hostOrigin);
  }

  const el = document.querySelector('everything-checkout');
  el.addEventListener('ec-event', e => {
    const host = e.detail && e.detail.host;
    if (host && typeof host.type === 'string') send(host.type, host);
  });

  const resize = () => send('resize', { height: Math.ceil(document.documentElement.scrollHeight) });
  new ResizeObserver(resize).observe(document.body);
  send('ready', {});
})();
