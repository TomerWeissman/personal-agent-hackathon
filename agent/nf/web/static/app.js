// Never Forget mission control renderer. Consumes events {id,t,kind,...} from SSE /events or the demo player.
(function () {
  const STEPS = [
    { n: 1, label: "Trigger" },
    { n: 2, label: "Read the chat" },
    { n: 3, label: "Gift ideas" },
    { n: 4, label: "Search stores" },
    { n: 5, label: "Tomer picks" },
    { n: 6, label: "Checkout" },
    { n: 7, label: "Paid (test mode)" },
  ];
  const SCALE_MAX = 90;
  const $ = (id) => document.getElementById(id);
  const logEl = $("log");
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const money = (v, cur) => {
    const n = Number(v);
    if (!isFinite(n)) return esc(v);
    const sym = !cur || cur === "USD" ? "$" : cur === "EUR" ? "€" : cur === "GBP" ? "£" : cur + " ";
    return sym + n.toFixed(2).replace(/\.00$/, "");
  };

  let runStart = null, lastRunMarker = 0, current = 0, blockedStep = 0;
  let budget = { target: 40, cap: 75, days_late: 0 };

  // ---------- stepper ----------
  function renderStepper() {
    $("stepper").innerHTML = STEPS.map((s) => {
      let cls = "step";
      if (s.n === blockedStep) cls += " blocked";
      else if (s.n < current || current === 8) cls += " done";
      else if (s.n === current) cls += " active";
      return `<div class="${cls}"><span class="n">${s.n === blockedStep ? "✕" : s.n < current || current === 8 ? "✓" : s.n}</span>${esc(s.label)}</div>`;
    }).join("");
  }
  function setStep(n) { if (n > current) current = n; blockedStep = 0; renderStepper(); }
  function guessStep(ev) {
    const name = String(ev.title || ev.name || ev.step || "").toLowerCase();
    const map = [["trigger", 1], ["chat", 2], ["evidence", 2], ["idea", 3], ["search", 4], ["pick", 5], ["tap", 5], ["checkout", 6], ["receipt", 7], ["paid", 7]];
    for (const [k, n] of map) if (name.includes(k)) return n;
    return 0;
  }

  // ---------- budget meter ----------
  const pct = (v) => Math.max(0, Math.min(100, (Number(v) / SCALE_MAX) * 100));
  function renderBudget() {
    $("bTarget").textContent = money(budget.target);
    $("bCap").textContent = money(budget.cap);
    $("bLate").textContent = `${budget.days_late || 0} day${budget.days_late == 1 ? "" : "s"}`;
    $("zoneOk").style.width = pct(budget.target) + "%";
    $("zoneStretch").style.left = pct(budget.target) + "%";
    $("zoneStretch").style.width = (pct(budget.cap) - pct(budget.target)) + "%";
    $("tickTarget").style.left = pct(budget.target) + "%";
    $("tickCap").style.left = pct(budget.cap) + "%";
  }
  function showPrice(price, ok) {
    const m = $("priceMark");
    m.hidden = false;
    m.className = "price " + (ok ? "ok" : "bad");
    m.style.left = pct(price) + "%";
  }
  function absorbBudget(ev) {
    const b = ev.budget && typeof ev.budget === "object" ? ev.budget : ev;
    let changed = false;
    if (b.target != null && isFinite(+b.target)) { budget.target = +b.target; changed = true; }
    if (b.cap != null && isFinite(+b.cap)) { budget.cap = +b.cap; changed = true; }
    const dl = ev.days_late ?? b.days_late;
    if (dl != null && isFinite(+dl)) { budget.days_late = +dl; changed = true; }
    if (changed) renderBudget();
  }

  // ---------- log ----------
  function ts(ev) {
    if (!ev.t || !runStart) return "";
    const s = Math.max(0, Math.round(ev.t - runStart));
    return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
  }
  function add(ev, cls, badge, html) {
    const li = document.createElement("li");
    li.className = "ev " + cls;
    li.innerHTML = `<span class="ts">${ts(ev)}</span><div class="body">${badge ? `<span class="badge">${esc(badge)}</span>` : ""}${html}</div>`;
    logEl.appendChild(li);
    while (logEl.children.length > 250) logEl.removeChild(logEl.firstChild);
    logEl.scrollTop = logEl.scrollHeight;
    return li;
  }
  function verdictOf(ev) {
    if (typeof ev.allowed === "boolean") return ev.allowed;
    if (typeof ev.ok === "boolean") return ev.ok;
    if (typeof ev.passed === "boolean") return ev.passed;
    const v = String(ev.verdict ?? ev.decision ?? ev.result ?? "").toLowerCase();
    if (!v) return null;
    return /^(ok|pass|passed|allow|allowed|approved|within|true|yes|go)/.test(v);
  }
  function evidenceHtml(e) {
    if (!e || typeof e !== "object") return "";
    const meta = [e.sender, e.date].filter(Boolean).map(esc).join(", ");
    return e.quote ? `<div class="q"><q>${esc(e.quote)}</q> <span class="muted">${meta}</span></div>` : "";
  }

  function newRun(ev) {
    logEl.innerHTML = "";
    runStart = ev.t || Date.now() / 1000;
    current = 0; blockedStep = 0; STEPS[6].label = "Paid (test mode)";
    budget = { target: 40, cap: 75, days_late: 0 };
    $("priceMark").hidden = true;
    renderBudget(); renderStepper();
    Viewers.reset();
    const who = ev.friend || ev.friend_name;
    $("runInfo").textContent = who ? `Run for ${who}` : "Run in progress";
    Trigger.setBusy(true, who);
  }

  function handle(ev) {
    const k = ev.kind;
    if (k === "run" && ev.status === "start") { lastRunMarker = ev.t || 0; newRun(ev); add(ev, "run", "", `New run${ev.friend ? " · " + esc(ev.friend) : ""}${ev.source ? ` <span class="muted">(${esc(ev.source)})</span>` : ""}`); return; }
    if (k === "step" && String(ev.n) === "1" && !((ev.t || 0) - lastRunMarker < 120 && runStart)) newRun(ev);
    if (!runStart) runStart = ev.t;
    absorbBudget(ev);

    switch (k) {
      case "step": {
        const n = +ev.n || guessStep(ev);
        if (n) setStep(n);
        const extra = [ev.friend && n === 1 ? `for <b>${esc(ev.friend)}</b>` : "", ev.text ? `<q>${esc(ev.text)}</q>` : "",
          ev.days_late ? `<span class="muted">${esc(ev.days_late)} days late</span>` : "", ev.store ? `<span class="muted">at ${esc(ev.store)}</span>` : "",
          ev.detail ? esc(ev.detail) : ""].filter(Boolean).join(" ");
        add(ev, "step", n ? `Step ${n}` : "Step", `<b>${esc(ev.title || ev.name || ev.label || "")}</b> ${extra}`);
        if (n === 1 && ev.friend) $("runInfo").textContent = `Run for ${ev.friend}`;
        break;
      }
      case "guard": {
        const ok = verdictOf(ev);
        const price = ev.price ?? ev.total ?? ev.amount;
        if (price != null && ok !== null) showPrice(price, ok);
        if (ok === null) {
          add(ev, "guard-info", "", `<div class="guard ok"><span class="verdict">RULES SET</span><div class="gtext">${esc(ev.msg || ev.reason || "")}</div><div class="gnums">target ${money(budget.target)} · cap ${money(budget.cap)}</div></div>`);
        } else {
          const nums = [price != null ? `price ${money(price)}` : "", `target ${money(budget.target)}`, `cap ${money(budget.cap)}`].filter(Boolean).join(" · ");
          add(ev, "guard-v", "", `<div class="guard ${ok ? "ok" : "bad"}"><span class="verdict">${ok ? "✓ ALLOWED" : "✕ BLOCKED"}</span><div class="gtext">${esc(ev.msg || ev.reason || ev.rule || "")}<div class="gnums">${nums}</div></div></div>`);
        }
        break;
      }
      case "evidence":
        add(ev, "evidence", "Chat", `<q>${esc(ev.quote)}</q> <span class="muted">${esc(ev.sender || "")}${ev.date ? ", " + esc(ev.date) : ""}${ev.signal ? " · " + esc(ev.signal) : ""}</span>`);
        break;
      case "option": {
        const img = ev.image && /^https?:\/\//.test(ev.image) ? `<img src="${esc(ev.image)}" referrerpolicy="no-referrer" onerror="this.outerHTML='<div class=noimg>🎁</div>'">` : `<div class="noimg">🎁</div>`;
        add(ev, "option", "", `<div class="opt">${img}<div style="flex:1;min-width:0"><div class="t">${esc(ev.title)}</div><div class="s">${esc(ev.store || "")}</div>${evidenceHtml(ev.evidence)}</div><div class="p">${money(ev.price, ev.currency)}</div></div>`);
        break;
      }
      case "browser":
        Viewers.update(ev);
        if ((ev.viewer_url || ev.viewer_hidden) && ev.status !== "closed" && !ev.closed)
          add(ev, "browser", "Browser", `Live Notte session opened${vtitle(ev) ? ": <b>" + esc(vtitle(ev)) + "</b>" : ""}`);
        break;
      case "receipt": {
        const o = ev.option || {};
        const held = !/paid/i.test(ev.status || "");
        STEPS[6].label = held ? (/skip/i.test(ev.status || "") ? "Skipped (not paid)" : "Held (over budget)") : "Paid (test mode)";
        if (held) { current = 7; blockedStep = 7; renderStepper(); } else setStep(8);
        if (ev.total != null) showPrice(ev.total, !held && +ev.total <= budget.cap);
        const sub = (+ev.total || 0) - (+ev.shipping || 0) - (+ev.tax || 0);
        const label = held ? (/skip/i.test(ev.status || "") ? "SKIPPED" : "HELD: OVER BUDGET") : "PAID (TEST MODE)";
        add(ev, "receipt-ev", "", `<div class="receipt ${held ? "held" : ""}">
          <div class="rh"><div class="rt">${esc(o.title || "Gift")}</div><div class="stamp">${label}</div></div>
          <table><tr><td class="muted">${esc(o.store || "")}</td><td>${money(o.price ?? sub, o.currency)}</td></tr>
          <tr><td class="muted">Shipping</td><td>${money(ev.shipping || 0)}</td></tr><tr><td class="muted">Tax</td><td>${money(ev.tax || 0)}</td></tr>
          <tr class="total"><td>Total</td><td>${money(ev.total)}</td></tr></table>
          ${evidenceHtml(o.evidence)}
          <div class="fine">Test card 4242 only · agent stopped before the Pay button · hard cap ${money(budget.cap)} ${ev.total != null && +ev.total <= budget.cap ? "respected ✓" : ""}</div></div>`);
        $("runInfo").textContent = held ? "Run finished: card held" : "Run finished: gift bought (test mode)";
        Trigger.setBusy(false);
        break;
      }
      case "error":
        add(ev, "error", "Error", esc(ev.msg || ev.message || JSON.stringify(ev)));
        Trigger.setBusy(false);
        break;
      case "run":
        if (/end|done|fail/.test(ev.status || "")) { Trigger.setBusy(false); add(ev, "run", "", `Run ended${ev.status ? " · " + esc(ev.status) : ""}`); }
        break;
      case "log":
      default: {
        const lvl = String(ev.level || "").toLowerCase();
        const msg = ev.msg ?? ev.message ?? ev.text ?? JSON.stringify(Object.fromEntries(Object.entries(ev).filter(([x]) => !["id", "t", "kind", "_src"].includes(x))));
        add(ev, lvl === "warn" || lvl === "warning" ? "warn" : lvl === "error" ? "error" : "plain", k === "log" ? (lvl === "warn" || lvl === "warning" ? "Note" : "") : k, esc(msg));
      }
    }
  }

  // ---------- viewers ----------
  function vtitle(ev) {
    if (ev.label || ev.title) return ev.label || ev.title;
    if (ev.query) return "Search · " + ev.query;
    if (ev.purpose) return ev.purpose[0].toUpperCase() + ev.purpose.slice(1) + (ev.store ? " · " + ev.store : "");
    return ev.store || "";
  }
  const Viewers = {
    slots: [null, null, null],
    tiles: () => Array.from(document.querySelectorAll(".tile.viewer")),
    reset() { this.slots = [null, null, null]; this.tiles().forEach((t) => this.empty(t)); },
    empty(t) {
      t.className = "tile viewer empty";
      t.innerHTML = `<div class="ph"><div class="big">🖥️</div>Live browser appears here<br><span style="font-size:13px">Notte cloud session · view only</span></div>`;
    },
    update(ev) {
      const sid = ev.session_id || ev.viewer_url;
      if (!sid) return;
      let i = this.slots.findIndex((s) => s && s.sid === sid);
      if (ev.closed || ev.status === "closed" || ev.status === "stopped") {
        if (i >= 0) { this.slots[i].closed = true; this.tiles()[i].classList.add("closed"); this.tiles()[i].querySelector(".vs").textContent = "closed"; }
        return;
      }
      const url = String(ev.viewer_url || "");
      const demo = url.startsWith("demo:");
      const hidden = !demo && !/^https:\/\//.test(url);
      if (hidden && !ev.viewer_hidden) return;
      if (i < 0) i = this.slots.findIndex((s) => !s);
      if (i < 0) i = this.slots.findIndex((s) => s.closed);
      if (i < 0) i = 0;
      this.slots[i] = { sid, closed: false };
      const t = this.tiles()[i];
      const title = vtitle(ev) || "Notte browser";
      t.className = "tile viewer";
      t.innerHTML = `<div class="vhead"><span class="lamp"></span><span class="vt">${esc(title)}</span><span class="vs">live</span></div>
        <div class="vbody">${hidden ? `<div class="locked"><div class="big">🔒</div><b>Live view on the presenter screen</b><span>Browser links carry control tokens, so public pages never receive them.</span></div>` : demo ? Demo.fakeViewer(url.slice(5)) : `<iframe src="${esc(url)}" referrerpolicy="no-referrer" allow="clipboard-read 'none'" tabindex="-1"></iframe>`}
        <div class="blocker" title="View only: the agent drives this browser"><span class="vo">VIEW ONLY</span></div></div>`;
    },
  };

  // ---------- wiring ----------
  window.MC = { handle, Viewers };
  renderStepper(); renderBudget(); Viewers.reset();
  Trigger.mount($("trigTile"), { compact: true });

  const live = $("live"), liveText = $("liveText");
  if (location.pathname.startsWith("/trigger")) document.body.classList.add("public");
  fetch("/api/state").then((r) => r.json()).then((j) => { if (!j.viewer) document.body.classList.add("public"); }).catch(() => {});
  if (new URLSearchParams(location.search).get("demo")) {
    live.className = "live demo"; liveText.textContent = "demo replay";
    Trigger.setDemo(true);
    Demo.play(handle);
  } else {
    const es = new EventSource(location.pathname.startsWith("/trigger") ? "/events?public=1" : "/events");
    let opened = false;
    es.onopen = () => {
      live.className = "live on"; liveText.textContent = "live";
      if (opened) { logEl.innerHTML = ""; runStart = null; current = 0; renderStepper(); } // server replays the current run
      opened = true;
    };
    es.onerror = () => { live.className = "live"; liveText.textContent = "reconnecting"; };
    es.onmessage = (m) => { try { handle(JSON.parse(m.data)); } catch (e) { console.error(e); } };
  }
})();
