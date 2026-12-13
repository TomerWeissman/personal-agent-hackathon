"""Never Forget mission control (WS4).

Run (from agent/):  ~/hack/.venv/bin/python -m uvicorn nf.web.app:app --host 0.0.0.0 --port 9100
Agent in another process:  NF_EVENTS_URL=http://127.0.0.1:9100/api/event python -m nf.run --friend Megan

Routes
  GET  /              mission control. Public by default (log, budget, stepper, trigger panel; browser tiles locked).
                      /?key=<NF_VIEW_TOKEN> once -> HttpOnly cookie -> live Notte viewer iframes (projector only).
                      /?demo=1 plays a canned run client-side (no server events needed).
  GET  /trigger       always public (same page, viewers locked, SSE with ?public=1), phone friendly
  GET  /events        SSE (current run's history first, then live). viewer_url only for view-key holders.
  GET  /api/state     {run_in_progress, friend, started_at, cooldown_s, viewer, friends, presets}
  POST /api/trigger   {preset: dm_today|group|dm_late|free, friend, text?} -> trigger_handler(preset, friend, text)
                      rate limit 1/60s per IP (NF_TRIGGER_COOLDOWN), one run at a time (NF_RUN_TIMEOUT=600s safety)
  POST /api/event     agent pushes events (one dict or a list); header X-NF-Token = nf.events.token()
  POST /api/reset     (X-NF-Token) clear history + run lock

Secrets (generated on first use if the env var is absent; never printed):
  NF_EVENTS_TOKEN -> ~/hack-settings/nf_events_token     NF_VIEW_TOKEN -> ~/hack-settings/nf_view_token
Pluggable trigger handler: set_trigger_handler(fn). Default: nf.friends.stage(kind, friend, text) if importable
(run in a worker thread), else the trigger is only logged. A run ends on a receipt, an error, or run{status:end}.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from nf import events

try:
    from dotenv import load_dotenv
    load_dotenv(Path.home() / "hack" / ".env")
except Exception:
    pass

STATIC = Path(__file__).parent / "static"
FRIENDS = ["Artem", "Megan", "Mathis", "Atai"]
PRESETS = {
    "dm_today": "It's {friend}'s birthday today",
    "group": "Happy birthday {friend}!!",
    "dm_late": "It was {friend}'s birthday 3 days ago",
}
COOLDOWN_S = int(os.environ.get("NF_TRIGGER_COOLDOWN", "60"))
RUN_TIMEOUT_S = int(os.environ.get("NF_RUN_TIMEOUT", "600"))
MAX_TEXT = 200

app = FastAPI(title="Never Forget mission control", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
app.mount("/preview", StaticFiles(directory=Path(__file__).with_name("pages"), html=True), name="preview")  # new minimal pages (design review)

_state_lock = threading.Lock()
run_state = {"in_progress": False, "friend": None, "started_at": None}
_last_by_ip: dict[str, float] = {}


# ---- viewer URL access control -----------------------------------------------------------
# Notte's viewer_url is NOT read-only: it embeds router_cdp / router_actions websocket URLs and interact JWTs
# (tested: stripping them breaks the viewer). Treat it like cdp_url:
#   * public clients (no view key) never receive viewer_url: stripped from SSE, never in HTML/JS;
#   * mission control with live browsers needs ?key=<NF_VIEW_TOKEN> once (sets an HttpOnly cookie).
# NF_VIEW_TOKEN: env, else ~/hack-settings/nf_view_token (generated on first start, mode 600).
VIEW_COOKIE = "nf_view"
VIEW_TOKEN_FILE = Path.home() / "hack-settings" / "nf_view_token"


def view_token() -> str:
    t = os.environ.get("NF_VIEW_TOKEN", "").strip()
    if t:
        return t
    try:
        if VIEW_TOKEN_FILE.exists() and VIEW_TOKEN_FILE.read_text().strip():
            return VIEW_TOKEN_FILE.read_text().strip()
        import secrets
        VIEW_TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        t = secrets.token_urlsafe(18)
        VIEW_TOKEN_FILE.write_text(t)
        os.chmod(VIEW_TOKEN_FILE, 0o600)
        return t
    except Exception:
        return ""


VIEW_TOKEN = view_token()


def _eq(a: str, b: str) -> bool:
    import hmac
    return bool(a) and bool(b) and hmac.compare_digest(a.encode(), b.encode())


def can_view(req: Request) -> bool:
    return _eq(req.cookies.get(VIEW_COOKIE, ""), VIEW_TOKEN)


def _viewer_ok(url) -> bool:
    from urllib.parse import urlsplit
    if not isinstance(url, str):
        return False
    p = urlsplit(url)
    return p.scheme == "https" and (p.netloc == "notte.cc" or p.netloc.endswith(".notte.cc"))


def for_client(ev: dict, viewer: bool) -> dict:
    """Copy of ev safe for this client: viewer_url only for key holders, and only Notte https URLs."""
    ev = dict(ev)
    ev.pop("_src", None)
    if "viewer_url" in ev:
        url = ev.pop("viewer_url")
        if viewer and _viewer_ok(url):
            ev["viewer_url"] = url
        elif url:
            ev["viewer_hidden"] = True
    if ev.get("kind") == "browser" and ev.get("closed"):
        ev["status"] = "closed"
    return ev


# ---- trigger handler ----------------------------------------------------------------------
def _default_handler(kind: str, friend: str, text: str):
    try:
        from nf import friends  # WS2
        stage = getattr(friends, "stage")
    except Exception:
        events.emit("log", msg=f"(no friends module yet) trigger logged only: {text}", level="warn")
        return
    fk = FRIENDS_KIND.get(kind, "free_dm")
    res = stage(fk, friend, text if fk.startswith("free") else None)
    events.emit("log", msg=f"Fake friend sent it on Telegram ({(res or {}).get('chat', 'dm')}). Listener should pick it up.")


# panel preset -> nf.friends.stage kind
FRIENDS_KIND = {"dm_today": "dm_today", "group": "group_today", "dm_late": "dm_late3", "free": "free_dm"}

trigger_handler: Callable[[str, str, str], None] = _default_handler


def set_trigger_handler(fn: Callable[[str, str, str], None]):
    global trigger_handler
    trigger_handler = fn


def _is_run_start(ev: dict) -> bool:
    k = ev.get("kind")
    return (k == "run" and ev.get("status") == "start") or (k == "step" and str(ev.get("n")) == "1")


# ---- run lock follows the event stream ----------------------------------------------------
def _track(ev: dict):
    k = ev.get("kind")
    with _state_lock:
        if _is_run_start(ev):
            run_state.update(in_progress=True, friend=ev.get("friend") or run_state["friend"],
                             started_at=run_state["started_at"] or ev.get("t"))
        elif (k == "run" and ev.get("status") in ("end", "done", "failed", "error")) or k in ("receipt", "error"):
            run_state.update(in_progress=False, friend=None, started_at=None)


events.subscribe(_track)


def _expire():
    with _state_lock:
        if run_state["in_progress"] and run_state["started_at"] and time.time() - run_state["started_at"] > RUN_TIMEOUT_S:
            run_state.update(in_progress=False, friend=None, started_at=None)


def _client_ip(req: Request) -> str:
    fwd = req.headers.get("x-forwarded-for", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return req.client.host if req.client else "?"


# ---- pages --------------------------------------------------------------------------------
@app.get("/")
def index(request: Request, key: str = ""):
    if key:
        if _eq(key, VIEW_TOKEN):   # set the cookie, then drop the key from the address bar
            from fastapi.responses import RedirectResponse
            r = RedirectResponse("/", status_code=303)
            r.set_cookie(VIEW_COOKIE, VIEW_TOKEN, httponly=True, samesite="lax", max_age=7 * 86400)
            return r
        return JSONResponse({"ok": False, "error": "bad key"}, status_code=403)
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/trigger")
def trigger_page():
    """Public: trigger panel + log + budget, no live browsers (same page, forced public mode)."""
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/api/state")
def state(request: Request):
    _expire()
    with _state_lock:
        s = dict(run_state)
    return {"run_in_progress": s["in_progress"], "friend": s["friend"], "started_at": s["started_at"],
            "cooldown_s": COOLDOWN_S, "viewer": can_view(request), "friends": FRIENDS, "presets": PRESETS}


# ---- SSE ----------------------------------------------------------------------------------
def _current_run_history() -> list[dict]:
    h = list(events.history)
    start = 0
    for i in range(len(h) - 1, -1, -1):
        if _is_run_start(h[i]):
            start = i
            # include the run/start marker right before a step 1
            if i > 0 and h[i - 1].get("kind") == "run":
                start = i - 1
            break
    return h[start:][-300:]


@app.get("/events")
async def sse(request: Request, public: int = 0):
    viewer = can_view(request) and not public
    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue(maxsize=1000)

    def on_event(ev):
        def put():
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                pass
        loop.call_soon_threadsafe(put)

    unsub = events.subscribe(on_event)   # subscribe first, then snapshot; dedup by id below
    backlog = _current_run_history()

    async def gen():
        try:
            yield "retry: 2000\n\n"
            seen = 0
            for ev in backlog:
                seen = max(seen, ev.get("id", 0))
                yield f"data: {json.dumps(for_client(ev, viewer))}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if ev.get("id", 0) <= seen:
                    continue
                yield f"data: {json.dumps(for_client(ev, viewer))}\n\n"
        finally:
            unsub()

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---- agent push ---------------------------------------------------------------------------
def _authorized(req: Request) -> bool:
    tok = events.token()
    got = req.headers.get("x-nf-token", "")
    return bool(tok) and len(got) == len(tok) and __import__("hmac").compare_digest(got, tok)


@app.post("/api/event")
async def push_event(request: Request):
    if not _authorized(request):
        return JSONResponse({"ok": False, "error": "bad token"}, status_code=401)
    body = await request.json()
    items = body if isinstance(body, list) else [body]
    n = 0
    for it in items[:200]:
        if not isinstance(it, dict) or not it.get("kind"):
            continue
        data = {k: v for k, v in it.items() if k not in ("id", "kind")}
        ev = events.make_event(it["kind"], data)   # re-scrubs debug_url/cdp_url server-side
        ev["_src"] = "push"
        events.publish(ev)
        n += 1
    return {"ok": True, "accepted": n}


@app.post("/api/reset")
async def reset(request: Request):
    if not _authorized(request):
        return JSONResponse({"ok": False, "error": "bad token"}, status_code=401)
    events.clear_history()
    with _state_lock:
        run_state.update(in_progress=False, friend=None, started_at=None)
    return {"ok": True}


# ---- judge trigger ------------------------------------------------------------------------
@app.post("/api/trigger")
async def trigger(request: Request):
    _expire()
    try:
        body = await request.json()
    except Exception:
        body = {}
    preset = str(body.get("preset", "")).strip()
    friend = str(body.get("friend", "")).strip()
    if friend not in FRIENDS:
        return JSONResponse({"ok": False, "error": "pick a friend"}, status_code=400)
    if preset in PRESETS:
        text = PRESETS[preset].format(friend=friend)
    elif preset == "free":
        text = " ".join(str(body.get("text", "")).split())[:MAX_TEXT]
        if len(text) < 3:
            return JSONResponse({"ok": False, "error": "write a message"}, status_code=400)
    else:
        return JSONResponse({"ok": False, "error": "unknown preset"}, status_code=400)

    ip = _client_ip(request)
    now = time.time()
    with _state_lock:
        if run_state["in_progress"]:
            return JSONResponse({"ok": False, "error": "run in progress", "friend": run_state["friend"]},
                                status_code=409)
        wait = COOLDOWN_S - (now - _last_by_ip.get(ip, 0))
        if wait > 0:
            return JSONResponse({"ok": False, "error": f"cooldown: try again in {int(wait)+1}s"},
                                status_code=429)
        _last_by_ip[ip] = now
        run_state.update(in_progress=True, friend=friend, started_at=now)

    channel = "group" if preset == "group" else "DM"
    events.emit("run", status="start", friend=friend, source="panel")
    events.emit("log", msg=f"Judge trigger ({channel}, from {friend}'s side): \"{text}\"", source="panel")

    def work():
        try:
            trigger_handler(preset, friend, text)
        except Exception as e:  # never 500 the judges
            events.emit("error", msg=f"trigger handler failed: {type(e).__name__}: {e}")
            with _state_lock:
                run_state.update(in_progress=False, friend=None, started_at=None)

    threading.Thread(target=work, daemon=True, name="nf-trigger").start()
    return {"ok": True, "text": text, "friend": friend, "preset": preset}


# ---- minimal projector pages: /terminal /browsers /text /rules ------------------------------
PAGES = Path(__file__).with_name("pages")
SENDERS = ["Maya", "Noa", "Daniel", "Lior"]
RULE_KEYS = ("target_on_time", "late_step_per_day", "late_max", "hard_cap")
HARD_CAP_CEILING = 75   # the page can lower the hard cap, never raise it above the plan's $75


def _page(name: str, request: Request, key: str, gated: bool):
    """?key=<view token> sets the cookie and redirects to the clean path; gated pages need the cookie."""
    from fastapi.responses import RedirectResponse
    if key:
        if not _eq(key, VIEW_TOKEN):
            return JSONResponse({"ok": False, "error": "bad key"}, status_code=403)
        r = RedirectResponse(f"/{name}", status_code=303)
        r.set_cookie(VIEW_COOKIE, VIEW_TOKEN, httponly=True, samesite="lax", max_age=7 * 86400)
        return r
    if gated and not can_view(request):
        return JSONResponse({"ok": False, "error": "open once with ?key=<view key>"}, status_code=403)
    return FileResponse(PAGES / f"{name}.html", headers={"Cache-Control": "no-cache"})


@app.get("/terminal")
def terminal_page(request: Request, key: str = ""):
    return _page("terminal", request, key, gated=False)   # public log: viewer_url is stripped


@app.get("/browsers")
def browsers_page(request: Request, key: str = ""):
    return _page("browsers", request, key, gated=True)


@app.get("/text")
def text_page(request: Request, key: str = ""):
    return _page("text", request, key, gated=True)


@app.get("/rules")
def rules_page(request: Request, key: str = ""):
    return _page("rules", request, key, gated=True)


@app.post("/api/text")
async def api_text(request: Request):
    if not can_view(request):
        return JSONResponse({"ok": False, "error": "no view key"}, status_code=403)
    try:
        body = await request.json()
    except Exception:
        body = {}
    sender = str(body.get("sender", "")).strip()
    where = str(body.get("where", "")).strip()
    text = " ".join(str(body.get("text", "")).split())[:MAX_TEXT]
    if sender not in SENDERS:
        return JSONResponse({"ok": False, "error": "unknown sender"}, status_code=400)
    if where not in ("dm", "group"):
        return JSONResponse({"ok": False, "error": "where must be dm or group"}, status_code=400)
    if len(text) < 3:
        return JSONResponse({"ok": False, "error": "write a message"}, status_code=400)
    try:
        from nf import friends
        res = await friends.astage("free_dm" if where == "dm" else "free_group", "", text, sender=sender)
    except Exception as e:
        events.emit("error", msg=f"send text failed: {type(e).__name__}: {e}")
        return JSONResponse({"ok": False, "error": f"{type(e).__name__}: {e}"}, status_code=502)
    events.emit("log", msg=f"text sent: {sender} -> {where}: \"{text}\"", source="text")
    return {"ok": True, "sender": sender, "where": where, "text": text,
            "result": res if isinstance(res, dict) else None}


TEST_CARDS = {"4242424242424242", "4000056655665556", "5555555555554444", "378282246310005"}  # = engine TEST_NUMBERS
BUYER_FIELDS = {"buyer_name": "name", "buyer_line1": "line1", "buyer_city": "city", "buyer_state": "state",
                "buyer_zip": "zip", "buyer_phone": "phone"}


@app.get("/api/rules")
def api_rules_get():
    from nf import guard, checkout
    m = guard.rules()["money"]
    b = checkout.current_buyer()
    n, exp, cvc = checkout.current_card()
    return {**{k: m[k] for k in RULE_KEYS}, **{f: b[k] for f, k in BUYER_FIELDS.items()},
            "card_number": " ".join(n[i:i + 4] for i in range(0, len(n), 4)), "card_exp": exp, "card_cvc": cvc}


@app.post("/api/rules")
async def api_rules_set(request: Request):
    if not can_view(request):
        return JSONResponse({"ok": False, "error": "no view key"}, status_code=403)
    try:
        body = await request.json()
        v = {k: int(body[k]) for k in RULE_KEYS}
    except Exception:
        return JSONResponse({"ok": False, "error": "need whole numbers for " + ", ".join(RULE_KEYS)}, status_code=400)
    if v["target_on_time"] < 1 or v["late_step_per_day"] < 0:
        return JSONResponse({"ok": False, "error": "values must be positive"}, status_code=400)
    if not v["target_on_time"] <= v["late_max"] <= v["hard_cap"]:
        return JSONResponse({"ok": False, "error": "need on_time <= late_max <= hard_cap"}, status_code=400)
    if v["hard_cap"] > HARD_CAP_CEILING:
        return JSONResponse({"ok": False, "error": f"hard_cap can't go above ${HARD_CAP_CEILING}"}, status_code=400)
    num = "".join(ch for ch in str(body.get("card_number", "")) if ch.isdigit())
    exp, cvc = str(body.get("card_exp", "")).strip(), str(body.get("card_cvc", "")).strip()
    if num not in TEST_CARDS:   # real cards are refused here and again by the engine's is_test_card()
        return JSONResponse({"ok": False, "error": "not a test card"}, status_code=400)
    import re as _re
    if not _re.fullmatch(r"(0[1-9]|1[0-2])/\d{2}", exp) or not _re.fullmatch(r"\d{3,4}", cvc):
        return JSONResponse({"ok": False, "error": "expiry MM/YY and a 3-4 digit CVC"}, status_code=400)
    buyer = {k: " ".join(str(body.get(f, "")).split())[:80] for f, k in BUYER_FIELDS.items()}
    if not all(buyer[k] for k in ("name", "line1", "city", "state", "zip")):
        return JSONResponse({"ok": False, "error": "fill in the whole address"}, status_code=400)
    import yaml
    from nf import guard
    guard.OVERRIDE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = guard.OVERRIDE_PATH.with_suffix(".tmp")
    tmp.write_text(yaml.safe_dump({"money": v, "buyer": buyer, "card": {"number": num, "exp": exp, "cvc": cvc}}))
    os.chmod(tmp, 0o600)
    tmp.replace(guard.OVERRIDE_PATH)
    events.emit("guard", msg="rules updated: " + " ".join(f"{k}=${v[k]}" for k in RULE_KEYS), source="rules")
    return {"ok": True, **v, "card": num[:4] + "…" + num[-4:]}
