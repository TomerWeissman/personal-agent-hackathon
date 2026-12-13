// The landing page's demo chat (/demo-chat, Tomer's mockups 2026-12-13). The chat talks to Builder B's POST
// /api/chat (server-sent events: status, text, checkout, chips, error, done). A "checkout" event puts the real
// widget in the thread: /checkout?link=...&<look>&variant=chat in a same-origin frame, each with its own session.
// The widget reports its state, captions and size by postMessage; this page only listens and never touches a
// frame's DOM. "Behind the scenes" shows the live view (/api/watch) of the checkout that is running: the side
// panel on wide screens, a box under each checkout on a phone. Only the newest checkout is live; older ones are
// retired (inert, their streams closed).
// Safety: chat text is only ever set with textContent; a message that looks like a card number is never sent
// (the card is typed only in the widget, which takes test cards only); every POST carries the CSRF header.
(() => {
  const csrf = document.querySelector('meta[name="ec-csrf"]').content;
  const $ = id => document.getElementById(id);
  const T = $('t'), Q = $('q'), LEFT = $('left');
  const LOOK_KEYS = ['theme', 'accent', 'radius', 'font', 'density', 'fields', 'label', 'brand'];
  const REPLY_TIMEOUT_MS = 45000;
  const history = [];  // the current agent's conversation (a switch starts a new one)
  let agents = [], agent = null;  // from /api/agents: id, name, emoji, greeting, chips, placeholder, closing
  let gen = 0;  // a switch makes a reply still on its way stale
  let replyAbort = null;
  let look = {};
  let busy = false;
  let current = null;  // the newest checkout: { link, checkout_link }
  if (window.top === window) document.body.classList.add('solo');  // opened on its own (a phone's new tab)
  // Phones (one column below 900 px, the landing page's breakpoint): behind the scenes is a box under each checkout.
  const INLINE = matchMedia('(max-width:900px)');

  // A card number never goes into the chat: 13 to 19 digits that pass the Luhn check, outside any link.
  function cardLike(text) {
    const bare = String(text).replace(/https?:\/\/\S+/gi, ' ');
    for (const m of bare.matchAll(/(?:\d[ .-]?){12,18}\d/g)) {
      const digits = m[0].replace(/\D/g, '');
      if (digits.length < 13 || digits.length > 19) continue;
      let sum = 0;
      for (let i = 0; i < digits.length; i++) {
        let d = +digits[digits.length - 1 - i];
        if (i % 2) { d *= 2; if (d > 9) d -= 9; }
        sum += d;
      }
      if (sum % 10 === 0) return true;
    }
    return false;
  }

  // Follow the conversation only when the visitor is already near the bottom; one scroll per frame at most, and
  // instant while a reply streams in (smooth only for whole new messages).
  let scrolling = false;
  const scroll = (smooth = true, force = false) => {
    if (scrolling) return;
    scrolling = true;
    requestAnimationFrame(() => {
      scrolling = false;
      for (const n of [LEFT, T]) {
        if (!force && n.scrollHeight - n.scrollTop - n.clientHeight > 160) continue;  // reading earlier messages: stay put
        n.scrollTo({ top: n.scrollHeight, behavior: smooth ? 'smooth' : 'auto' });
      }
    });
  };
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text) n.textContent = text; return n; };

  function userBubble(text) { T.appendChild(el('div', 'u', text)); scroll(true, true); }

  // A reply from the agent (its emoji, its name) or from Everything Checkout (the mark) when it shows a checkout.
  function botBubble(who = agent) {
    const a = el('div', 'a'), body = el('div');
    body.setAttribute('aria-live', 'polite');  // one live region per reply
    const av = el('span', who ? 'av' : 'av ec', who ? String(who.emoji || '').slice(0, 4) : '');
    av.setAttribute('aria-hidden', 'true');
    a.append(av, body);
    body.appendChild(el('div', 'who', who ? who.name : 'Everything Checkout'));
    T.appendChild(a); scroll();
    return { a, body };
  }

  // A chip is {name, url} (the name shows; "<name>: <url>" is sent) or a plain text (sent as typed).
  function chips(body, list) {
    const row = el('div', 'chips');
    for (const item of (Array.isArray(list) ? list : []).slice(0, 6)) {
      const obj = item && typeof item === 'object';
      if (obj && !/^https:\/\//.test(item.url || '')) continue;
      const shown = String(obj ? item.name : item).slice(0, 60);
      if (!shown) continue;
      const message = obj ? `${shown}: ${item.url}` : shown;
      const b = el('button', 'chip', shown); b.type = 'button';
      b.addEventListener('click', () => {
        if (busy) return;
        for (const c of row.querySelectorAll('.chip')) c.disabled = true;
        send(message, shown);
      });
      row.appendChild(b);
    }
    if (row.childElementCount) { body.appendChild(row); scroll(); }
  }

  // ---- the chat --------------------------------------------------------------------------------------------
  async function send(text, shown) {
    text = String(text || '').trim().slice(0, 2000);
    if (!text || busy) return false;
    userBubble(shown || text);
    if (cardLike(text)) {
      const { body } = botBubble();
      body.appendChild(el('p', 'bad', "Please don't type card numbers in the chat. The checkout has its own card box, and this demo only takes the 4242 test card."));
      return true;
    }
    history.push({ role: 'user', content: text });
    busy = true; $('send').disabled = true;
    const mine = gen;
    const { body } = botBubble();
    let think = el('p', 'think', 'Thinking'); body.appendChild(think);
    let para = null, said = '', failed = false;
    const clearThink = () => { if (think) { think.remove(); think = null; } };
    const handle = (event, data) => {
      if (mine !== gen) return;  // the visitor switched agents: this reply belongs to the old thread
      if (event === 'status') {  // "Searching stores", "Checking products": the thinking line, with its spinner
        if (!think) { think = el('p', 'think'); body.appendChild(think); }
        think.textContent = String(data.text || 'Thinking').slice(0, 120);
        scroll(false, true);  // a 5 to 10 s search: the line stays in sight
      }
      else if (event === 'text') {
        clearThink();
        if (!para) { para = el('p'); body.appendChild(para); }
        para.textContent += String(data.delta || ''); said += String(data.delta || '');
      } else if (event === 'checkout') {
        clearThink(); para = null;
        if (data.look && typeof data.look === 'object') look = data.look;
        widget(body, String(data.link || ''), look, data);
        said += '\n[checkout shown]';
      } else if (event === 'products') { clearThink(); para = null; cards(body, data.items); said += '\n[products shown]'; }
      else if (event === 'chips') { clearThink(); chips(body, data.chips); }  // after no match, an empty reply or a cap
      else if (event === 'error') {
        clearThink(); failed = !said;
        body.appendChild(el('p', 'bad', String(data.message || 'Something went wrong. Try again.').slice(0, 300)));
      }
      scroll(event !== 'text');  // streamed text follows instantly, without a smooth scroll per piece
    };
    const abort = new AbortController();
    replyAbort = abort;
    const timer = setTimeout(() => abort.abort(), REPLY_TIMEOUT_MS);
    let reader = null;
    try {
      const r = await fetch('/api/chat', { method: 'POST', credentials: 'same-origin', signal: abort.signal,
        headers: { 'Content-Type': 'application/json', 'X-EC-CSRF': csrf, 'Accept': 'text/event-stream' },
        body: JSON.stringify({ messages: history.slice(-20), look, current: current || undefined, agent: agent ? agent.id : undefined }) });
      if (!r.ok || !r.body) {
        const data = await r.json().catch(() => ({}));
        throw new Error(r.status === 403 ? 'This chat expired. Reload the page to start again.'
          : data.error || 'The demo is busy right now. Please try again in a minute.');
      }
      reader = r.body.getReader();
      const dec = new TextDecoder();
      let buf = '', finished = false;
      while (!finished) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let cut;
        while ((cut = buf.indexOf('\n\n')) >= 0) {
          const block = buf.slice(0, cut); buf = buf.slice(cut + 2);
          let event = 'message', data = '';
          for (const line of block.split('\n')) {
            if (line.startsWith('event:')) event = line.slice(6).trim();
            else if (line.startsWith('data:')) data += line.slice(5).trim();
          }
          let parsed = {};
          try { parsed = data ? JSON.parse(data) : {}; } catch (e) { continue; }
          if (event === 'done') { finished = true; break; }
          handle(event, parsed);
        }
      }
      if (finished) reader.cancel().catch(() => {});
    } catch (e) {
      clearThink(); failed = !said;
      const why = e.name === 'AbortError' ? 'That took too long. Try again.'
        : /fetch|network/i.test(e.message) ? 'The connection dropped. Try again.' : e.message;
      body.appendChild(el('p', 'bad', why));
      if (reader) reader.cancel().catch(() => {});
    } finally {
      clearTimeout(timer);
      clearThink();
      if (mine === gen) {
        if (said) history.push({ role: 'assistant', content: said.slice(0, 2000) });
        else if (failed || !body.querySelector('p, .prods')) history.pop();  // no reply: dropped, never doubled
      }
      busy = false; $('send').disabled = false;
      scroll();
    }
    return true;
  }

  $('f').addEventListener('submit', async e => {
    e.preventDefault();
    if (busy) return;  // a message typed while a reply is coming stays in the box
    const v = Q.value;
    Q.value = '';
    await send(v);
  });

  // ---- the agent's products: three cards, Buy opens the checkout -------------------------------------------
  const money0 = c => '$' + (c / 100).toFixed(2).replace(/\.00$/, '');
  function cards(body, items) {
    const grid = el('div', 'prods');
    for (const item of (Array.isArray(items) ? items : []).slice(0, 3)) {
      if (!item || !/^https:\/\//.test(item.url || '')) continue;
      const card = el('div', 'p'), pic = el('div', 'img');
      if (/^https:\/\//.test(item.image || '')) {
        const img = el('img'); img.alt = ''; img.loading = 'lazy'; img.referrerPolicy = 'no-referrer'; img.src = item.image;
        img.addEventListener('error', () => img.remove());
        pic.appendChild(img);
      }
      const info = el('div', 'info'), row = el('div', 'row'), buy = el('button', 'buy', 'Buy');
      buy.type = 'button';
      row.append(el('span', 'pr', Number.isFinite(item.price_cents) ? money0(item.price_cents) : ''), buy);
      info.append(el('div', 'n', String(item.title || 'Product').slice(0, 90)), el('div', 's', String(item.store || '').slice(0, 60)));
      const why = String(item.caption || '').trim().slice(0, 60);  // the agent's short reason, e.g. "for strong spring sun"
      if (why) info.appendChild(el('div', 'why', why));
      info.appendChild(row);
      card.append(pic, info);
      buy.addEventListener('click', () => {
        if (busy || grid.classList.contains('chosen')) return;
        // One choice per reply (Tomer, 2026-12-13): this group's Buy buttons go grey, the chosen card is marked.
        grid.classList.add('chosen'); card.classList.add('selected');
        for (const b of grid.querySelectorAll('.buy')) { b.disabled = true; b.setAttribute('aria-disabled', 'true'); }
        buy.textContent = 'Selected';
        const { body: box } = botBubble(null);
        widget(box, item.url, look, { name: item.title, checkout_link: item.checkout_link || '', closing: true,
          group: grid, card, buy });
      });
      grid.appendChild(card);
    }
    if (grid.childElementCount) { body.appendChild(grid); scroll(); }
  }

  // ---- the real widget, inline ---------------------------------------------------------------------------
  const frames = [];  // every checkout shown: { frame, token, view, info }

  function widget(body, link, lk, info) {
    if (!/^https?:\/\//i.test(link)) return;
    let src = null;
    try {  // the server's own /checkout link, used only when it is ours
      const given = new URL(String(info.checkout_link || ''), location.origin);
      if (given.origin === location.origin && given.pathname === '/checkout') src = new URLSearchParams(given.search);
    } catch (e) { src = null; }
    if (!src) {
      src = new URLSearchParams({ link });
      for (const k of LOOK_KEYS) if (lk && lk[k] != null && lk[k] !== '') src.set(k, String(lk[k]).slice(0, 40));
    }
    src.set('variant', 'chat');
    current = { link, checkout_link: '/checkout?' + src.toString() };
    frameFor(body, current.checkout_link, info);
  }

  function frameFor(body, src, info) {
    for (const old of frames) retire(old);  // only the newest checkout stays live
    const frame = el('iframe', 'wf');
    frame.title = 'Checkout for ' + (info.name || 'this product');
    frame.src = src;
    const view = INLINE.matches ? inlineView() : panel;
    const w = { frame, token: '', view, info, live: false };
    frames.push(w);
    body.appendChild(frame);
    if (view !== panel) body.appendChild(view.box);
    scroll();
  }

  function retire(w) {
    if (w.retired) return;
    w.retired = true;
    try { w.frame.contentWindow.postMessage({ type: 'ec-inert' }, location.origin); } catch (e) { /* gone */ }
    w.frame.inert = true; w.frame.classList.add('old');
    if (watch && watch.w === w) closeWatch();
    if (w.view !== panel) w.view.box.classList.remove('live');
  }

  function inlineView() {
    const box = el('div', 'bts'), head = el('button', 'bh'), dot = el('span', 'dot'), toggle = el('s', '', 'Hide ▴');
    head.type = 'button'; head.setAttribute('aria-expanded', 'true');
    head.append(dot, el('b', '', 'Behind the scenes'), toggle);
    const lv = el('div', 'blv'), bar = el('div', 'lvb'), url = el('span', '', 'Opening the store'), screen = el('div', 'bscr');
    const img = el('img'); img.alt = "The store's checkout as the engine sees it"; img.hidden = true;
    const cap = el('span', 'bcap', 'Looking up the product');
    bar.appendChild(url); screen.append(img, cap); lv.append(bar, screen); box.append(head, lv);
    head.addEventListener('click', () => {
      const closed = box.classList.toggle('closed');
      toggle.textContent = closed ? 'Show ▾' : 'Hide ▴'; head.setAttribute('aria-expanded', String(!closed));
    });
    return { box, img, cap, url, idle: null, lv: box };
  }

  // Messages from our own checkout frames only: size, state and captions.
  window.addEventListener('message', e => {
    if (e.origin !== location.origin || !e.data || typeof e.data.type !== 'string') return;
    const w = frames.find(f => f.frame.contentWindow === e.source);
    if (!w || w.retired) return;
    const d = e.data;
    if (typeof d.token === 'string' && d.token) w.token = d.token;
    if (d.type === 'ec-size' && Number.isFinite(d.height)) {
      w.frame.style.height = Math.max(120, Math.min(1200, Math.ceil(d.height) + 2)) + 'px';
      if (!w.revealed) {  // the new checkout comes into view once, with its Pay button (the frame's bottom) showing
        w.revealed = true;
        const calm = matchMedia('(prefers-reduced-motion: reduce)').matches;
        requestAnimationFrame(() => w.frame.scrollIntoView({ block: 'end', behavior: calm ? 'auto' : 'smooth' }));
      }
      scroll(false);  // the thread follows a growing checkout when the visitor is at the bottom
    } else if (d.type === 'ec-caption' && typeof d.text === 'string') {
      if (w === active) caption(d.text.slice(0, 160));
    } else if (d.type === 'ec-state') onState(w, String(d.phase || ''));
  });

  // ---- behind the scenes ---------------------------------------------------------------------------------
  const panel = { box: null, img: $('frame'), cap: $('cap'), url: $('lvurl'), idle: $('idle'), lv: $('lv') };
  const STEPS = [['product', 'Product'], ['checkout', 'Checkout'], ['shipping', 'Shipping & tax'], ['card', 'Card ready'], ['pay', 'Dry run']];
  const money = c => '$' + (c / 100).toFixed(2);
  let active = null, watch = null, started = 0, timer = null;

  const view = () => (active && active.view) || panel;
  function caption(text) { const c = view().cap; c.hidden = !text; c.textContent = text || ''; }
  function steps() {
    const st = $('st'); st.textContent = '';
    for (const [k, label] of STEPS) { const s = el('span', '', label); s.dataset.k = k; st.appendChild(s); }
  }
  function step(k) { const s = $('st').querySelector(`[data-k="${k}"]`); if (s) s.className = 'd'; }
  function tick() {
    const secs = started ? (performance.now() - started) / 1000 : 0;
    $('tm').textContent = started ? secs.toFixed(1) + ' s' : '';
    if (secs > 120) stopClock();
  }
  function startClock() { if (!started) { started = performance.now(); clearInterval(timer); timer = setInterval(tick, 100); } }
  function stopClock() { clearInterval(timer); timer = null; started = 0; tick(); }  // started cleared first: tick() can't recurse

  function onState(w, phase) {
    if (active !== w) { active = w; steps(); stopClock(); }
    const v = w.view;
    if (phase === 'looking') { caption('Looking up the product'); startClock(); }
    else if (phase === 'staging') { step('product'); startClock(); openWatch(w); }
    else if (phase === 'priced') { step('product'); step('checkout'); step('shipping'); step('card'); stopClock(); }
    else if (phase === 'queued') caption('Waiting for the checkout...');
    else if (phase === 'paying') { startClock(); openWatch(w); }
    else if (phase === 'done') {
      step('pay'); stopClock();
      if (w.info.closing && !w.closed && agent && agent.closing) {  // the agent's fixed line, once per checkout
        w.closed = true;
        botBubble().body.appendChild(el('p', '', String(agent.closing).slice(0, 300)));
        // The closing line invites the next request: the input takes the focus (the thread stays). On a touch
        // screen it is only brought into view, so no keyboard jumps up uninvited.
        Q.placeholder = String(agent.placeholder || Q.placeholder).slice(0, 80);
        if (matchMedia('(pointer: coarse)').matches) Q.scrollIntoView({ block: 'nearest' });
        else Q.focus({ preventScroll: true });
      }
    }
    else if (phase === 'error' || phase === 'inert') stopClock();
    if (phase === 'error' && w.info.group && !w.info.reopened) {
      // The store couldn't start this checkout (busy, or it didn't load): the other cards can be bought instead.
      w.info.reopened = true;
      const { group, card, buy } = w.info;
      group.classList.remove('chosen'); card.classList.remove('selected'); card.classList.add('busy');
      for (const b of group.querySelectorAll('.buy')) { if (b !== buy) { b.disabled = false; b.removeAttribute('aria-disabled'); } }
      buy.textContent = 'Busy';
    }
    const running = ['looking', 'staging', 'queued', 'paying'].includes(phase);
    if (v !== panel) v.box.classList.toggle('live', running);
  }

  // One live stream per page: the running checkout's, opened when its staging or its dry run starts.
  function openWatch(w) {
    if (!w.token || w.retired) return;
    if (watch && watch.w === w && watch.open) return;
    closeWatch();
    const source = new EventSource('/api/watch?s=' + encodeURIComponent(w.token));
    watch = { w, source, open: true, url: '' };
    const mine = watch;
    source.addEventListener('frame', e => {
      if (active !== w || mine !== watch) return;
      let d; try { d = JSON.parse(e.data); } catch (x) { return; }
      if (typeof d.jpeg !== 'string' || !/^[A-Za-z0-9+/=]+$/.test(d.jpeg)) return;
      const bytes = Uint8Array.from(atob(d.jpeg), c => c.charCodeAt(0));
      const url = URL.createObjectURL(new Blob([bytes], { type: 'image/jpeg' }));  // one object URL at a time
      const v = w.view;
      v.img.src = url; if (mine.url) URL.revokeObjectURL(mine.url); mine.url = url;
      v.img.hidden = false; if (v.idle) v.idle.hidden = true;
      v.lv.classList.add('on');
      if (typeof d.host === 'string' && d.host) v.url.textContent = d.host;
    });
    const stop = () => { if (mine === watch) closeWatch(); };
    source.addEventListener('end', stop);
    source.addEventListener('unavailable', stop);
    source.onerror = stop;
  }

  function closeWatch() {
    if (!watch) return;
    watch.open = false; watch.source.close();
    if (watch.w && watch.w.view) watch.w.view.lv.classList.remove('on');
    watch = null;  // the last frame stays on screen (its object URL is kept until the next stream replaces it)
  }

  // ---- the agents (Tomer's plan, 2026-12-13): no general chat; each agent has its own greeting and chips ---------
  function resetLive() {
    for (const f of frames) retire(f);
    closeWatch(); stopClock(); active = null; steps();
    panel.img.hidden = true; panel.img.removeAttribute('src'); panel.idle.hidden = false; panel.url.textContent = 'waiting for a product';
    caption('');
  }

  function start(next) {
    if (!next) return;
    gen++;
    if (replyAbort) replyAbort.abort();
    agent = next; history.length = 0; look = {}; current = null;
    T.textContent = ''; resetLive();
    for (const b of document.querySelectorAll('#abar .ag')) {
      const on = b.dataset.id === next.id;
      b.classList.toggle('on', on); b.setAttribute('aria-selected', String(on));
    }
    Q.placeholder = String(next.placeholder || 'Ask for any product, or paste a product link').slice(0, 80);
    const hello = botBubble();
    hello.body.appendChild(el('p', '', String(next.greeting || '').slice(0, 400)));
    chips(hello.body, (Array.isArray(next.chips) ? next.chips : []).map(c => String(c).slice(0, 60)));
    history.push({ role: 'assistant', content: hello.body.querySelector('p').textContent });
    busy = false; $('send').disabled = false;
  }

  function bar(list) {
    const abar = $('abar');
    abar.textContent = '';
    for (const a of list) {
      const b = el('button', 'ag'); b.type = 'button'; b.dataset.id = a.id; b.setAttribute('role', 'tab');
      if (a.emoji) { const e = el('span', 'e', String(a.emoji).slice(0, 4)); e.setAttribute('aria-hidden', 'true'); b.appendChild(e); }
      b.appendChild(el('span', '', String(a.name || a.id).slice(0, 40)));
      b.addEventListener('click', () => { if (!agent || agent.id !== a.id) start(a); });
      abar.appendChild(b);
    }
  }

  fetch('/api/agents', { credentials: 'same-origin', headers: { 'Accept': 'application/json', 'X-EC-CSRF': csrf } })
    .then(r => (r.ok ? r.json() : Promise.reject(new Error('agents'))))
    .then(data => {
      agents = (Array.isArray(data && data.agents) ? data.agents : []).filter(a => a && a.id && a.name);
      if (!agents.length) throw new Error('agents');
      bar(agents);
      start(agents.find(a => a.default) || agents[0]);
    })
    .catch(() => {
      const { body } = botBubble(null);
      body.appendChild(el('p', 'bad', "The demo agents didn't load. Reload the page to try again."));
    });
  steps();
})();
