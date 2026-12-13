// The buyer hand-off in the demo's live view panel (docs/PRD-buyer-handoff.md): while the engine waits on a
// store's CAPTCHA, the panel shows a picture of just the CAPTCHA and sends the visitor's clicks (as fractions of
// the picture, with its sequence number). Clicks only: no keys. The server checks every click again on the page.
//
//   <script src="handoff.js"></script>, then:
//   const h = EverythingHandoff.mountHandoff(slot, { streamUrl, clickUrl, csrf });
//   h.open();   // when the run says a check needs the buyer (or always during a run: the stream waits)
//   h.close();
(() => {
  const STYLE = `
.ech{margin:0 12px;border:1px solid var(--line,#e6e4df);border-radius:10px;overflow:hidden;background:#fff}
.ech[hidden]{display:none}
.ech p{margin:8px 10px;font-size:14px;color:var(--ink,#141414)}
.ech img{display:block;max-width:100%;height:auto;margin:0 auto 8px;cursor:pointer;border:1px solid #eee}
.ech img[hidden]{display:none}`;

  function el(tag, text) { const node = document.createElement(tag); if (text) node.textContent = text; return node; }

  function mountHandoff(slot, options) {
    const doc = slot.ownerDocument;
    if (!doc.getElementById('ech-style')) {
      const style = el('style'); style.id = 'ech-style'; style.textContent = STYLE; doc.head.appendChild(style);
    }
    const panel = el('div'); panel.className = 'ech'; panel.hidden = true;
    panel.setAttribute('role', 'region'); panel.setAttribute('aria-label', 'Check that needs you');
    const note = el('p', 'Please solve this check to continue. Only the check is shown; nothing else is clicked.');
    const img = el('img'); img.alt = 'The store’s check'; img.hidden = true;
    const status = el('p', 'Waiting for the store’s check');
    panel.append(note, img, status); slot.appendChild(panel);
    const Source = options.EventSource || window.EventSource;
    const post = options.fetch || window.fetch.bind(window);
    let source = null, current = null;

    function close() { if (source) { source.close(); source = null; } panel.hidden = true; current = null; }

    function open() {
      close(); panel.hidden = false; img.hidden = true; status.textContent = 'Waiting for the store’s check';
      source = new Source(options.streamUrl);
      source.addEventListener('picture', (event) => {
        let data; try { data = JSON.parse(event.data); } catch (e) { return; }
        if (typeof data.jpeg !== 'string' || !/^[A-Za-z0-9+/=]+$/.test(data.jpeg)) return;
        current = { id: String(data.id || ''), seq: Number(data.seq) };
        img.src = 'data:image/jpeg;base64,' + data.jpeg; img.hidden = false;
        status.textContent = 'Click in the picture as you would on the store’s page.';
      });
      source.addEventListener('end', (event) => {
        let result = ''; try { result = JSON.parse(event.data).result || ''; } catch (e) { /* none */ }
        if (source) { source.close(); source = null; }
        img.hidden = true; current = null;
        if (result === 'none') { panel.hidden = true; return; }
        status.textContent = result === 'solved' ? 'Thanks, the store accepted it. Continuing.'
          : 'The check ended (' + result + '). The store’s own checkout link will follow.';
      });
    }

    img.addEventListener('click', (event) => {
      if (!current) return;
      const r = img.getBoundingClientRect();
      const fx = (event.clientX - r.left) / r.width, fy = (event.clientY - r.top) / r.height;
      post(options.clickUrl, { method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-EC-CSRF': options.csrf },
        body: JSON.stringify({ id: current.id, seq: current.seq, fx, fy }) }).catch(() => {});
    });

    doc.defaultView.addEventListener('pagehide', close);
    return { open, close, panel };
  }

  window.EverythingHandoff = { mountHandoff };
})();
