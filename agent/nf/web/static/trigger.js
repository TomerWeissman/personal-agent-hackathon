// Trigger panel (shared by / and /trigger). POST /api/trigger {preset, friend, text}.
window.Trigger = (function () {
  const FRIENDS = ["Artem", "Megan", "Mathis", "Atai"];
  const PRESETS = [
    { id: "dm_today", ch: "DM", tpl: "It's {friend}'s birthday today" },
    { id: "group", ch: "Group", tpl: "Happy birthday {friend}!!" },
    { id: "dm_late", ch: "DM · 3 days late", tpl: "It was {friend}'s birthday 3 days ago" },
  ];
  let root = null, busy = false, demo = false, poll = null;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  function status(msg, cls) { const el = root && root.querySelector(".tstatus"); if (el) { el.textContent = msg; el.className = "tstatus " + (cls || ""); } }
  function friend() { return root.querySelector("select").value; }
  function relabel() {
    root.querySelectorAll("button[data-preset]").forEach((b) => {
      const p = PRESETS.find((x) => x.id === b.dataset.preset);
      b.querySelector(".tx").textContent = p.tpl.replace("{friend}", friend());
    });
  }
  function refresh() {
    root.querySelectorAll("button,input,select").forEach((el) => { if (el.tagName !== "SELECT") el.disabled = busy || demo; });
    if (demo) status("Demo replay: triggers are off on this page. Open / without ?demo=1 for live runs.", "");
  }
  async function send(preset, text) {
    if (busy || demo) return;
    status("Sending…", "busy");
    try {
      const r = await fetch("/api/trigger", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ preset, friend: friend(), text }) });
      const j = await r.json().catch(() => ({}));
      if (r.ok && j.ok) { status(`Sent as ${j.friend}: "${j.text}". Watch the agent work →`, "ok"); setBusy(true, j.friend); }
      else if (r.status === 409) { setBusy(true, j.friend); }
      else status(j.error || `Error ${r.status}`, "err");
    } catch (e) { status("Network error, try again", "err"); }
  }
  function setBusy(b, who) {
    busy = !!b;
    if (!root) return;
    refresh();
    if (demo) return;
    if (busy) status(`Run in progress${who ? " for " + who : ""}. One run at a time; wait for the receipt.`, "busy");
    else if (!demo) status("Ready. Pick a friend and send a birthday message.", "");
  }
  function setDemo(d) { demo = !!d; if (root) refresh(); if (d && poll) { clearInterval(poll); poll = null; } }
  async function sync() {
    if (demo) return;
    try {
      const j = await (await fetch("/api/state")).json();
      if (j.run_in_progress !== busy) setBusy(j.run_in_progress, j.friend);
    } catch (e) {}
  }
  function mount(el, opts) {
    root = el;
    el.innerHTML = `
      <div><h2>🎂 Trigger a run</h2><div class="tsub">Judges: send a birthday message as a friend. The agent takes it from there.</div></div>
      <div class="row"><label>Friend</label><select>${FRIENDS.map((f) => `<option>${f}</option>`).join("")}</select></div>
      <div class="presets">${PRESETS.map((p) => `<button data-preset="${p.id}"><span class="tx"></span><span class="ch">${esc(p.ch)}</span></button>`).join("")}</div>
      <div class="free"><input maxlength="200" placeholder="Or write your own message…"><button data-free>Send</button></div>
      <div class="tstatus"></div>`;
    el.querySelector("select").addEventListener("change", relabel);
    el.querySelectorAll("button[data-preset]").forEach((b) => b.addEventListener("click", () => send(b.dataset.preset)));
    const inp = el.querySelector("input");
    el.querySelector("button[data-free]").addEventListener("click", () => send("free", inp.value));
    inp.addEventListener("keydown", (e) => { if (e.key === "Enter") send("free", inp.value); });
    relabel(); setBusy(false);
    sync(); poll = setInterval(sync, 4000);
  }
  return { mount, setBusy, setDemo };
})();
