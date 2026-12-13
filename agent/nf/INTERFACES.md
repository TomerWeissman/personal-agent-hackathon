# Never Forget: module contracts (manager-owned; ask the manager before changing)

All code in `agent/nf/` (package `nf`), Python 3.12, venv `~/hack/.venv`. Run from `agent/`: `python -m nf.<module>`.
Keys: `load_dotenv(Path.home()/"hack"/".env")`; never print values. Private data (chats, evidence, session) lives in `~/hack-settings/`, never in the repo.

## Shared types (nf/types.py, owner WS3, create first)
```python
@dataclass class Trigger:   friend_name: str; source: str  # "dm"|"group"|"real"|"panel"
                            text: str; birthday: date; days_late: int; chat_id: int | None
@dataclass class Evidence:  quote: str; date: str; sender: str; kind: str; msg_id: int; gift_angle: str
@dataclass class Budget:    target: float; cap: float      # from rules.yaml + days_late
@dataclass class Option:    title: str; price: float; currency: str; store: str; url: str; image: str
                            evidence: Evidence; notte_session_id: str | None
@dataclass class Receipt:   option: Option; total: float; shipping: float; tax: float; status: str  # "paid_test_mode"|"held_over_budget"|"skipped"
                            proof: dict  # page state read after card fill
```

## Modules and owners
| Module | Owner | Function |
|---|---|---|
| `rules.yaml`, `guard.py` | WS3 | `budget_for(days_late)->Budget`; `check_price(price, budget)->Verdict`; every check is a traceroot span with inputs + verdict |
| `tracing.py` | WS3 | `init()`, `span(name, **attrs)` context manager over traceroot; one trace per run (`never_forget.run`) |
| `ideas.py` | WS3 | `ideas(friend, evidence: list[Evidence], budget) -> list[dict(query, category, max_price, evidence)]` (3) |
| `search.py` | WS3 | `search(ideas, budget, emit) -> list[Option]` (3 Notte sessions in parallel, curated stores first) |
| `checkout.py` (+ `agent/engine`) | WS1 | `checkout(option, budget, emit) -> Receipt`: Notte CDP, dry run to payment, read totals, fix loop, fill test card, STOP before Pay |
| `stores.yaml` | WS1 (WS3 reads) | curated stores by category, pre-tested |
| `listener.py`, `screen.py`, `parse.py` | WS2 | Telethon read-only; birthday screen (small model); `parse(text, chat) -> Trigger | None` |
| `evidence.py` | WS2 | `evidence(trigger) -> list[Evidence]` (v2: friend's own words, >=4 words, previous msg as context, verbatim check) |
| `bot.py` | WS2 | python-telegram-bot: option cards, taps, "buy him X" override, receipts; only process polling the agent bot |
| `friends.py` | WS2 | fake-friend bots (Maya, Noa, Daniel, Lior; Sam absent if TG_BOT_SAM empty) send staged triggers |
| `events.py`, `web/` | WS4 | `emit(kind, **data)` -> SSE stream; mission control page (log + live Notte viewers + click blocker) + trigger panel |
| `run.py` | manager | orchestrator wiring the above |
| `evals/`, `bench/` | WS5 | Eval 1 trigger parsing v1/v2, Eval 2 grounding, bench task `buy-birthday-gift-from-chat` |

`emit` signature everywhere: `emit(kind: str, **data)`; kinds: `log`, `step`, `browser` (`session_id`, `viewer_url`), `option`, `guard`, `receipt`, `error`. Until WS4 lands, use `nf.events.emit` stub that prints JSON lines.

## Hard rules (all workstreams)
- Never press Pay / Place order / Complete purchase. Test card only (4242 4242 4242 4242). Stop at the filled card form.
- Never send a Telegram message as Tomer. Only WS2 opens the Telethon session (one client at a time, or it gets logged out). Only WS2 polls the agent bot.
- Never expose Notte `debug_url` / `cdp_url` publicly; only viewer URLs go to the page.
- Ports: 9100-9199 only, check free first (`ss -ltn`). Heavy steps: `nice -n 15`.
- Isolation rules in `~/hack/repo/CLAUDE.md` apply in full (no ~/ec, no other processes/ports/services, no global config).
- Don't `git commit`; the manager commits. Touch only files your workstream owns.
- Status: append one line every ~30 min to `~/hack/ws/WSn.md`: `HH:MM PT | done | doing | blocked`.
