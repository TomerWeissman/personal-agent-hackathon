// The live watch view of the PUBLIC DEMO widget (INBOX 2026-12-11T18:10Z, 18:12Z; ~/ec/mockups/widget-demo.html).
// A panel right above the Pay row that slides open (height animation) when Pay is pressed and slides closed when
// a new product link is entered. It shows the engine's browser on the store's checkout, streamed by the server
// (engine/screencast.py) over server-sent events to this visitor only. Frames are drawn into one <img> and
// replaced by the next; nothing is stored. No libraries; no innerHTML with server data (the host is set as text).
//
//   <script src="watch.js"></script>, then: const { mountWatch } = window.EverythingWatch;
//   const watch = mountWatch(document.getElementById('watch-slot'));
//   watch.open('/api/watch?run=' + runId);      // on Pay
//   watch.close();                               // on a new product link (and on page leave)
//
// Page CSP needs img-src data: (the frames are data: URLs). The demo page only: never on the real-purchase page
// or on sites that embed the widget; the server refuses there too (WatchPolicy).

const STYLE = `
.ecw-watch{margin:0 12px;border:1px solid transparent;border-radius:10px;overflow:hidden;max-height:0;opacity:0;
  transition:max-height .45s ease,opacity .3s ease,margin .45s ease}
.ecw-watch.open{max-height:420px;opacity:1;margin-top:10px;border-color:var(--line,#e6e4df)}
.ecw-bar{display:flex;align-items:center;gap:5px;padding:6px 10px;background:#f3f2ee;font-size:12px;
  color:var(--muted,#77756f)}
.ecw-bar i{width:8px;height:8px;border-radius:50%;background:#dcdad4}
.ecw-bar span{margin-left:6px;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ecw-bar b{color:#c0392b;font-size:11px;letter-spacing:.06em}
.ecw-bar b.off{color:var(--muted,#77756f)}
.ecw-screen{position:relative;background:#fff;min-height:150px;display:flex;align-items:center;justify-content:center}
.ecw-screen img{display:block;width:100%;height:auto}
.ecw-screen img[hidden]{display:none}
.ecw-screen p{position:absolute;left:14px;bottom:10px;margin:0;font-size:13px;color:var(--ink,#141414);
  background:rgba(255,255,255,.85);padding:2px 6px;border-radius:6px}
@media (prefers-reduced-motion:reduce){.ecw-watch{transition:none}}
`;

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text) node.textContent = text;
  return node;
}

function mountWatch(slot, options = {}) {
  const doc = slot.ownerDocument;
  if (!doc.getElementById('ecw-watch-style')) {
    const style = el('style');
    style.id = 'ecw-watch-style';
    style.textContent = STYLE;
    doc.head.appendChild(style);
  }
  const panel = el('div', 'ecw-watch');
  panel.setAttribute('aria-hidden', 'true');
  panel.setAttribute('role', 'region');
  panel.setAttribute('aria-label', 'Live view of the store checkout');
  const bar = el('div', 'ecw-bar');
  bar.append(el('i'), el('i'), el('i'));
  const host = el('span', '', 'Waiting for the store');
  const live = el('b', 'off', 'LIVE');
  bar.append(host, live);
  const screen = el('div', 'ecw-screen');
  const img = el('img');
  img.alt = 'The store checkout as the engine sees it';
  img.hidden = true;
  const caption = el('p', '', 'Waiting for the run');
  screen.append(img, caption);
  panel.append(bar, screen);
  slot.appendChild(panel);

  let source = null;
  const EventSourceImpl = options.EventSource || window.EventSource;

  function stopStream() {
    if (source) {
      source.close();
      source = null;
    }
    live.classList.add('off');
  }

  function open(url) {
    stopStream();
    img.hidden = true;
    img.removeAttribute('src');
    caption.hidden = false;
    caption.textContent = 'Waiting for the run';
    host.textContent = 'Opening the store';
    panel.classList.add('open');
    panel.setAttribute('aria-hidden', 'false');
    source = new EventSourceImpl(url);
    source.addEventListener('frame', (event) => {
      let data;
      try {
        data = JSON.parse(event.data);
      } catch (e) {
        return;
      }
      if (typeof data.jpeg !== 'string' || !/^[A-Za-z0-9+/=]+$/.test(data.jpeg)) return;
      img.src = 'data:image/jpeg;base64,' + data.jpeg;  // replaces the last frame; nothing kept
      img.hidden = false;
      caption.hidden = true;
      if (typeof data.host === 'string' && data.host) host.textContent = data.host;
      live.classList.remove('off');
    });
    source.addEventListener('unavailable', () => {
      stopStream();
      img.hidden = true;
      img.removeAttribute('src');
      caption.hidden = false;
      caption.textContent = 'Live view unavailable for this run';
    });
    source.addEventListener('end', () => {
      stopStream();
      caption.hidden = false;
      caption.textContent = 'Run finished';
    });
    source.onerror = () => {
      stopStream();
      caption.hidden = false;
      caption.textContent = 'Live view ended';
    };
  }

  function close() {
    stopStream();
    panel.classList.remove('open');
    panel.setAttribute('aria-hidden', 'true');
    img.hidden = true;
    img.removeAttribute('src');
  }

  doc.defaultView.addEventListener('pagehide', close);
  return { open, close, panel, isOpen: () => panel.classList.contains('open') };
}

if (typeof window !== 'undefined') window.EverythingWatch = { mountWatch };
