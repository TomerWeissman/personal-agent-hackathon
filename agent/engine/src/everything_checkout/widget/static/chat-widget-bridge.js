// The in-chat checkout (widget/mcp_widget.py): the demo widget inside a chat reply, as an MCP Apps view.
// 1. MCP Apps handshake with the host over postMessage (JSON-RPC 2.0): ui/initialize, then
//    ui/notifications/initialized; the host then sends ui/notifications/tool-result (we wait for it).
// 2. The tool result's structuredContent holds the product link and the look (validated by our server).
// 3. A demo session from our own server (POST /api/chat-session, straight from this browser), then the demo
//    widget's own script runs against our endpoints (lookup, prestage, pay) with that session.
// The card is typed only here and goes only in the body of POST /api/pay. Nothing here sends it anywhere.
(() => {
  const BASE = document.documentElement.dataset.base || '';
  const VERSION = '2026-01-26';
  let nextId = 1, started = false;
  const pending = new Map();

  function send(message) { window.parent.postMessage(message, '*'); }
  function request(method, params) {
    const id = nextId++;
    send({ jsonrpc: '2.0', id, method, params });
    return new Promise(resolve => { pending.set(id, resolve); setTimeout(() => resolve(null), 4000); });
  }
  function notify(method, params) { send({ jsonrpc: '2.0', method, params }); }

  window.addEventListener('message', event => {
    if (event.source !== window.parent) return;
    const m = event.data;
    if (!m || m.jsonrpc !== '2.0') return;
    if (m.id != null && pending.has(m.id)) { pending.get(m.id)(m.result || null); pending.delete(m.id); return; }
    if (m.method === 'ui/notifications/tool-result') start((m.params || {}).structuredContent);
    if (m.id != null && m.method === 'ui/resource-teardown') send({ jsonrpc: '2.0', id: m.id, result: {} });
  });

  const say = text => { const m = document.getElementById('msg'); if (m) m.textContent = text; };
  const HEX = /^[0-9a-f]{6}$/, WORDS = /^[\w .,!?&'+\-$€£:()#]{1,24}$/u;

  function applyLook(look) {
    const root = document.documentElement;
    const pick = (value, allowed) => (allowed.includes(value) ? value : '');
    const theme = pick(look.theme, ['light', 'dark']), font = pick(look.font, ['inter', 'system', 'serif', 'mono']);
    const density = pick(look.density, ['comfortable', 'compact']);
    if (theme) root.dataset.theme = theme;
    if (font) root.dataset.font = font;
    if (density) root.dataset.density = density;
    if (HEX.test(look.accent || '')) {
      root.dataset.ecAccent = '1';
      root.style.setProperty('--accent', '#' + look.accent);
      root.style.setProperty('--accent-ink', look.accent_ink === '#141414' ? '#141414' : '#ffffff');
    }
    const radius = Number(look.radius);
    if (Number.isInteger(radius) && radius >= 0 && radius <= 16) root.style.setProperty('--radius', radius + 'px');
    const meta = document.querySelector('meta[name="ec-look"]');
    if (meta) {
      if (WORDS.test(look.label || '')) meta.dataset.label = look.label;
      if (WORDS.test(look.brand || '')) meta.dataset.brand = look.brand;
    }
  }

  function runScript(id) {
    const source = document.getElementById(id);
    const tag = document.createElement('script');
    tag.textContent = source.textContent;
    document.body.appendChild(tag);
  }

  async function start(data) {
    if (started || !data) return;
    if (data.error) { say(data.error); return; }
    if (typeof data.product_url !== 'string' || !/^https:\/\//.test(data.product_url)) return;
    started = true;
    applyLook(data.look || {});
    say('Opening the checkout');
    let token = '';
    try {
      const r = await fetch(BASE + '/api/chat-session', { method: 'POST', credentials: 'omit',
        headers: { 'Content-Type': 'application/json' }, body: '{}' });
      token = (await r.json()).token || '';
    } catch (e) { /* said below */ }
    if (!token) { started = false; say('The checkout could not be reached. Try again in a minute.'); return; }
    document.querySelector('meta[name="ec-csrf"]').content = token;
    document.getElementById('link').dataset.sample = data.product_url;  // the widget looks it up on open
    runScript('ec-widget-js');
    runScript('ec-look-js');
  }

  // Tell the host our height, so the reply fits the widget.
  const resize = () => notify('ui/notifications/size-changed', {
    width: document.documentElement.scrollWidth, height: document.documentElement.scrollHeight });
  if (window.ResizeObserver) new ResizeObserver(resize).observe(document.documentElement);

  (async () => {
    await request('ui/initialize', { protocolVersion: VERSION, appInfo: { name: 'everything-checkout', version: '1' },
      appCapabilities: { availableDisplayModes: ['inline'] } });
    notify('ui/notifications/initialized', {});
    resize();
    // ChatGPT's compatibility alias, if the host set it before the notifications came.
    const openai = window.openai;
    if (openai && openai.toolOutput) start(openai.toolOutput);
  })();
})();
