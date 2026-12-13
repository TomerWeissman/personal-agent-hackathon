"""Never Forget orchestrator: one run = trigger -> evidence -> ideas -> search -> pick -> checkout -> receipt.

Uses each workstream's module when it exists and a clearly labelled STUB when it doesn't yet,
so the full flow can be tested end to end early and gets more real as modules land.

Usage (from agent/):
  python -m nf.run --friend Megan                 # on-time birthday, auto-picks option 1 if no bot yet
  python -m nf.run --friend Artem --days-late 3   # late: budget grows +$5/day up to $60
  python -m nf.run --friend Mathis --pick 2       # choose option 2 without the bot
  python -m nf.run --friend Megan --bot           # send cards to Tomer and wait for his tap (needs nf.bot)
"""
from __future__ import annotations
import argparse, importlib, json, os, sys, datetime as dt
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path.home() / "hack" / ".env")

from nf import tracing, guard
from nf.events import emit
from nf.types import Trigger, Evidence, Option, Receipt, Budget, to_dict

EVIDENCE_DIR = Path.home() / "hack-settings" / "evidence"


def _mod(name: str):
    """Import nf.<name> if a workstream has shipped it, else None."""
    try:
        return importlib.import_module(f"nf.{name}")
    except Exception as e:  # missing or half-written module: fall back to a stub
        if not isinstance(e, ModuleNotFoundError):
            emit("log", level="warn", msg=f"nf.{name} present but failed to import ({type(e).__name__}); using stub")
        return None


def step(n: int, title: str, **data):
    emit("step", n=n, title=title, **data)


# ---------- steps (real module first, stub second) ----------

def get_evidence(trigger: Trigger) -> list[Evidence]:
    m = None if os.environ.get("NF_EVIDENCE_OFFLINE") else _mod("evidence")  # offline: never open Telethon here
    if m and hasattr(m, "evidence"):
        try:
            ev = m.evidence(trigger)
            if ev:
                return ev
        except Exception as e:
            emit("log", level="warn", msg=f"evidence() failed ({type(e).__name__}: {e}); using saved evidence")
    f = EVIDENCE_DIR / f"{trigger.friend_name.lower()}.json"
    if not f.exists():
        raise SystemExit(f"no evidence for {trigger.friend_name}: run `python -m nf.evidence {trigger.friend_name}` first")
    data = json.loads(f.read_text())
    return [Evidence.from_dict(s) for s in data["signals"] if s.get("verified")][:5]


def get_ideas(friend: str, evidence: list[Evidence], budget: Budget) -> list[dict]:
    m = _mod("ideas")
    if m and hasattr(m, "ideas"):
        return m.ideas(friend, evidence, budget)
    emit("log", level="warn", msg="STUB ideas: nf.ideas not shipped yet")
    return [{"query": e.gift_angle, "category": "general", "max_price": budget.target, "evidence": e}
            for e in evidence[:3]]


def get_options(ideas: list[dict], budget: Budget) -> list[Option]:
    m = _mod("search")
    if m and hasattr(m, "search"):
        return m.search(ideas, budget, emit)
    emit("log", level="warn", msg="STUB search: nf.search not shipped yet (placeholder products)")
    out = []
    for i, idea in enumerate(ideas[:3]):
        ev = idea["evidence"] if isinstance(idea["evidence"], Evidence) else Evidence.from_dict(idea["evidence"])
        out.append(Option(title=f"[STUB] {idea['query'][:60]}", price=round(budget.target - 6 + 4 * i, 2),
                          currency="USD", store="stub-store", url="https://example.com",
                          image="https://picsum.photos/seed/nf%d/600/400" % i, evidence=ev))
    return out


def pick_option(options: list[Option], args) -> Option:
    if args.bot:
        m = _mod("bot")
        if m and hasattr(m, "send_options_and_wait"):
            return m.send_options_and_wait(options)
        emit("log", level="warn", msg="nf.bot.send_options_and_wait not shipped yet; falling back to --pick")
    i = max(1, min(args.pick, len(options))) - 1
    emit("log", msg=f"Tomer picks option {i + 1}: {options[i].title}")
    return options[i]


def override_ideas(text: str, friend: str, budget: Budget) -> list[dict]:
    """Tomer said "no, actually buy him X": turn X into 3 searches (budget and cap still apply)."""
    cats = []
    try:
        from nf.search import load_stores
        cats = sorted(load_stores().keys())
    except Exception:
        pass
    item, queries, cat = text, [text] * 3, "general"
    try:
        from openai import OpenAI
        r = OpenAI().chat.completions.create(model="gpt-4.1-mini", temperature=0, response_format={"type": "json_object"},
            messages=[{"role": "system", "content":
                "Tomer overrides a birthday gift choice with a free-text message. Extract the item he wants and write 3 short, "
                f"different store search queries for it (each under ${budget.target:.0f}). Pick the best category from {cats} or 'general'. "
                'JSON: {"item": str, "queries": [str, str, str], "category": str}'},
                {"role": "user", "content": text}])
        d = json.loads(r.choices[0].message.content)
        item, queries, cat = d.get("item") or text, (d.get("queries") or [text])[:3], d.get("category") or "general"
    except Exception as e:
        emit("log", level="warn", msg=f"override parse fell back to raw text ({type(e).__name__})")
    ev = Evidence(quote=text, date=dt.date.today().isoformat(), sender="Tomer", kind="override", msg_id=0,
                  gift_angle=f"Tomer asked for {item}")
    emit("log", msg=f"Override from Tomer: buy {friend} {item}. Searching again, same budget ${budget.target:.0f} / cap ${budget.cap:.0f}")
    return [{"query": q, "category": cat, "max_price": budget.target, "evidence": ev} for q in queries]


def do_checkout(option: Option, budget: Budget) -> Receipt:
    m = _mod("checkout")
    if m and hasattr(m, "checkout"):
        return m.checkout(option, budget, emit)
    emit("log", level="warn", msg="STUB checkout: nf.checkout not shipped yet (no browser opened)")
    v = guard.check_price(option.price, budget, what="stub total")
    status = "paid_test_mode" if v.allowed else "held_over_budget"
    return Receipt(option=option, total=option.price, shipping=0.0, tax=0.0, status=status, proof={"stub": True})


def send_receipt(receipt: Receipt, args):
    if args.bot:
        m = _mod("bot")
        if m and hasattr(m, "send_receipt"):
            return m.send_receipt(receipt)


# ---------- run ----------

def run(trigger: Trigger, args) -> Receipt:
    import socket
    host = socket.gethostname()
    runtime = os.environ.get("NF_RUNTIME") or ("smol machine hack-agent" if host.startswith("machine-") else host)
    with tracing.run(friend=trigger.friend_name, source=trigger.source, days_late=trigger.days_late,
                     runtime=runtime, browser="Notte cloud") as root:
        step(1, "Trigger", friend=trigger.friend_name, text=trigger.text, days_late=trigger.days_late, source=trigger.source)

        with tracing.span("budget", days_late=trigger.days_late) as s:
            budget = guard.budget_for(trigger.days_late)
            s.output(to_dict(budget))
        emit("guard", rule="budget", target=budget.target, cap=budget.cap,
             msg=f"Budget ${budget.target:.0f} ({trigger.days_late} days late), hard cap ${budget.cap:.0f}")

        def prep():
            step(2, "Reading the chat", friend=trigger.friend_name)
            with tracing.span("evidence", kind="tool", friend=trigger.friend_name) as s:
                ev = get_evidence(trigger)
                s.output([to_dict(e) for e in ev])
            for e in ev[:5]:
                emit("evidence", quote=e.quote, date=e.date, sender=e.sender, signal=e.kind)
            opts = []
            if os.environ.get("NF_PIPELINE", "fast") != "search" and _mod("candidates"):
                # many web candidates -> quick store check on each -> judge -> best 3 for birthday fit
                step(3, "Finding gifts on the web")
                try:
                    opts = _mod("candidates").find(trigger.friend_name, ev, budget, emit, step)
                except Exception as e:
                    emit("log", level="warn", msg=f"candidate search failed ({type(e).__name__}: {str(e)[:120]}); using store search")
            return ev, opts

        # The work starts now; the "want to buy them a gift?" question runs alongside (its wait costs nothing).
        from concurrent.futures import ThreadPoolExecutor
        _ex = ThreadPoolExecutor(max_workers=1)
        fut = tracing.submit(_ex, prep)
        if getattr(args, "ask", False) and args.bot and _mod("bot"):
            if not _mod("bot").ask_buy_gift(trigger.friend_name, trigger.days_late):
                emit("log", msg=f"Tomer said no to a gift for {trigger.friend_name}")
                root.output({"status": "declined"})
                _ex.shutdown(wait=False)
                return None
        evidence, options = fut.result()
        _ex.shutdown(wait=False)
        if not options:
            step(3, "Gift ideas")
            with tracing.span("ideas", kind="llm", n_evidence=len(evidence)) as s:
                ideas = get_ideas(trigger.friend_name, evidence, budget)
                s.output([{k: (to_dict(v) if isinstance(v, Evidence) else v) for k, v in i.items()} for i in ideas])

            step(4, "Searching stores")
            with tracing.span("search", kind="tool", n_ideas=len(ideas)) as s:
                options = get_options(ideas, budget)
                s.output([to_dict(o) for o in options])
        if not options:
            emit("error", msg="No options within budget; telling Tomer")
            root.output({"status": "skipped", "reason": "no options"})
            return None
        for o in options:
            d = to_dict(o); d["evidence"] = {**d["evidence"], "signal": d["evidence"].pop("kind", "")}
            emit("option", **d)

        step(5, "Waiting for Tomer's pick")
        chosen = None
        notes: list[str] = []   # things Tomer adds about the friend before buying ("actually he likes coffee mugs")
        for round_ in range(3):  # up to 2 overrides ("no, actually buy him X")
            try:
                with tracing.span("pick", n_options=len(options), round=round_) as s:
                    chosen = pick_option(options, args)
                    s.output(to_dict(chosen))
                break
            except Exception as e:
                if type(e).__name__ != "Override":
                    raise
                notes.append(e.text)
                with tracing.span("override", kind="tool", text=e.text, notes=notes) as s:
                    options = []
                    if os.environ.get("NF_PIPELINE", "fast") != "search" and _mod("candidates"):
                        # Tomer's note joins everything we know about the friend: same fast search, his note first
                        emit("log", msg=f"Tomer added: \"{e.text}\". Searching again with that in mind "
                                        f"(budget ${budget.target:.0f}, cap ${budget.cap:.0f})")
                        note_ev = Evidence(quote=e.text, date=dt.date.today().isoformat(), sender="Tomer", kind="likes",
                                           msg_id=0, gift_angle="what Tomer just said about them")
                        try:
                            options = _mod("candidates").find(trigger.friend_name, [note_ev] + list(evidence), budget,
                                                              emit, step, notes=notes)
                        except Exception as ex:
                            import traceback
                            tb = traceback.extract_tb(ex.__traceback__)[-1]
                            emit("log", level="warn", msg=f"search with Tomer's note failed ({type(ex).__name__}: {str(ex)[:120]} "
                                                          f"at {tb.filename.rsplit('/', 1)[-1]}:{tb.lineno})")
                    if not options:
                        ideas = override_ideas(e.text, trigger.friend_name, budget)
                        options = get_options(ideas, budget)
                    s.output([to_dict(o) for o in options])
                if not options:
                    emit("error", msg=f"Nothing within budget for '{e.text}'")
                    if args.bot and _mod("bot"):
                        _mod("bot").send_text(f"Couldn't find '{e.text}' within ${budget.target:.0f} (cap ${budget.cap:.0f}). Skipping.")
                    root.output({"status": "skipped", "reason": "override found nothing"})
                    return None
                for o in options:
                    d = to_dict(o); d["evidence"] = {**d["evidence"], "signal": d["evidence"].pop("kind", "")}
                    emit("option", **d)
        if chosen is None:
            emit("error", msg="Too many overrides; stopping")
            return None

        step(6, "Checkout", store=chosen.store)
        left = [o for o in options if o is not chosen]
        for attempt in range(3):
            with tracing.span("checkout", kind="tool", url=chosen.url, price=chosen.price, cap=budget.cap, attempt=attempt) as s:
                receipt = do_checkout(chosen, budget)
                s.output(to_dict(receipt))
            # a shop whose checkout didn't go through: say so and let Tomer pick one of the other cards
            try:                                      # store memory: a checkout that failed counts against the shop
                from nf import store_memory
                store_memory.learn(chosen.url, receipt.status in ("paid_test_mode", "held_over_budget"),
                                   "checkout: " + str((receipt.proof or {}).get("reason", receipt.status)))
            except Exception:
                pass
            if receipt.status in ("paid_test_mode", "held_over_budget") or not (args.bot and left and _mod("bot")):
                break
            emit("log", level="warn", msg=f"{chosen.store} checkout didn't go through ({(receipt.proof or {}).get('reason', receipt.status)}); offering the others")
            try:
                chosen = _mod("bot").send_options_and_wait(
                    left, header=f"{chosen.store}'s checkout didn't go through. Pick another one:")
            except Exception as e:
                emit("log", level="warn", msg=f"no second pick ({type(e).__name__})")
                break
            left = [o for o in left if o is not chosen]
            step(6, "Checkout", store=chosen.store)

        step(7, "Receipt")
        d = to_dict(receipt); d["option"]["evidence"]["signal"] = d["option"]["evidence"].pop("kind", "")
        emit("receipt", **d)
        send_receipt(receipt, args)
        root.output({"status": receipt.status, "total": receipt.total})
        return receipt


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--friend", required=True)
    p.add_argument("--days-late", type=int, default=0)
    p.add_argument("--source", default="panel")
    p.add_argument("--text", default=None)
    p.add_argument("--pick", type=int, default=1)
    p.add_argument("--bot", action="store_true", help="send cards to Tomer and wait for his tap")
    args = p.parse_args(argv)
    today = dt.date.today()
    trigger = Trigger(friend_name=args.friend, source=args.source,
                      text=args.text or (f"It's {args.friend}'s birthday today" if not args.days_late
                                         else f"It was {args.friend}'s birthday {args.days_late} days ago"),
                      birthday=today - dt.timedelta(days=args.days_late), days_late=args.days_late)
    tracing.init()
    try:
        r = run(trigger, args)
    finally:
        tracing.flush()
    print(json.dumps(to_dict(r) if r else {"status": "skipped"}, default=str, indent=1))


if __name__ == "__main__":
    main()
