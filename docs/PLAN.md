# Build plan: Never Forget (v1, ALIGNED with Tomer at 12:10 PT, Dec 13)

Never Forget is a personal agent that notices a friend's birthday in your Telegram, reads your chat with them to learn what they'd love, sends you three gift options, and buys the one you pick, inside a hard budget.

Status: ALIGNED. Decisions come from the alignment rounds with Tomer on Dec 13, 11:16 to 12:10. Ask Tomer (via the hub) before changing any locked decision.

## 0. Bar
- A live, unaided run in front of judges; judges can also trigger a run themselves from the trigger panel (Tomer taps the option on his phone).
- Judging (BuilderBase brief): real chore done end to end live, no mocks or recorded-only runs 30% · self-improvement and evaluation 25% · trust and hard spend limits with an auditable trace 20% · run inside a smol machine, through a Notte browser, traced in traceroot, trace replayable 15% · taste and fun 10%.
- Hand-in by 17:00 on BuilderBase: project name "Never Forget", demo link = live mission-control URL with trigger panel (plus backup video recorded ~16:40), one-liner, tools (smol machines, Notte, traceroot, OpenAI), GitHub link, how the agent is contained, share consent. Bench result optional: we submit a new task instead (see 5).

## 1. Locked decisions
| Topic | Decision |
|---|---|
| Messaging | Telegram. Fresh user-account session made for the hackathon (Tomer types the login code once). Do NOT reuse the old session in ~/Coding Shit/telegram_scraper. Bots for the agent and fake friends. |
| Triggers | Agent scans all of Tomer's incoming chats for birthday mentions, plus fake-friend bots and one demo group for staged triggers. Messages only (no Telegram profile birthdays). |
| Evidence | Real chats, last 12 months, with whoever the birthday names. Must work for any friend. Demo candidates: Atai, Artem, Megan, Mathis; pick the chats with the clearest gift signals. |
| Stores | Curated gift stores first (pre-tested). Open web search when curated finds nothing, and whenever Tomer says "no, actually let's buy him X". |
| Override ("buy him X") | Open web search for X; budget and cap still apply; send 3 new option cards before buying. |
| Payment | Same as Everything Checkout's demo: fill the real store's checkout including the card boxes with a test card, stop before pressing Pay, report "Paid (test mode)". Never press Pay. |
| Shipping | To Tomer's address. |
| Money rules | $40 on time; +$5 per day late, up to $60; hard cap $75, never exceeded. Over budget: card never entered; cheaper shipping, then cheaper variant, else skip and tell Tomer. |
| Model | OpenAI (hackathon credit, Personal org). Small model for per-message birthday screening and eval runs; stronger model for evidence and gift ideas. |
| Never | Send a message as Tomer. Read a chat other than the named friend's for evidence. Press Pay. |
| Screen | Three panes always: agent process log, live Notte browsers, and Telegram Web on Tomer's Mac (web.telegram.org) as the phone pane. No phone mirroring (changed 12:00). |
| Photon | Skipped. |
| Builder | Hackathon manager on the VPS runs the workstreams as parallel agents; the hub chat stays free. |
| Code reuse | Tomer approved copying any Dativon / Everything Checkout code into this repo and is fine with it being public. Source: Everything Checkout on the VPS (~/ec). The manager may NOT read ~/ec; it gives Tomer one copy command to run. |

## 2. Demo run
Rules shown → trigger (fake friend DM, demo group, real chat, or a judge's trigger) → parse who / when / days late / budget → read that friend's chat (12 months, read only) → 3 evidence lines with dates → 3 gift searches → 3 Notte sessions in parallel on curated stores, over-budget items dropped → 3 option cards on the phone (photo, price, quote with date, "Buy this" / "View in store") → Tomer taps (or replies "buy him X") → Notte checkout on that store → dry-run total read → if over budget: card held, cheaper fit → card boxes filled with test card, stop before Pay → "Paid (test mode)" receipt in Telegram → traceroot replay of the budget decision → eval numbers.
Simulations: https://claude.ai/artifact/9ESKXsTfRNkDQdvA4sXYEU (walkthrough), https://claude.ai/artifact/Uhd2DfZMzh68VrZp4E8e8h (screen layout). Message style: gift options as one Telegram card per gift with product photo, price, store, evidence quote with date, inline buttons.

## 3. Architecture
One agent service in a smol machine:
1. `listener.py`: Telethon on Tomer's account, read only (send methods disabled in code). Every incoming text goes to a cheap birthday screen (small model, batched); positives go to the parser. Fake-friend bots and the demo group are just chats it watches.
2. `parse.py`: {friend name, chat id, date, days_late}; resolves the name to one of Tomer's chats; if no chat matches, the bot asks Tomer which friend.
3. `evidence.py`: pull 12 months of that chat; extract 3 to 5 "likes / wants / needs" lines with dates and message links (stronger model); every line must exist verbatim in the chat (checked in code).
4. `ideas.py`: evidence → 3 searches with price ceilings from the budget.
5. `search.py`: 3 Notte sessions in parallel; curated store map by category; open web search fallback; extracts product name, price, image, URL; `store_check` filter from the engine.
6. `bot.py`: python-telegram-bot; option cards with photos and inline buttons; handles taps and free-text overrides; sends receipts.
7. `checkout/`: copied Everything Checkout engine; browser launch replaced with Playwright `connect_over_cdp(notte_session.cdp_url)`; dry run to payment step, read totals, budget rule and fix loop, fill test card, stop before Pay, read the page state as proof.
8. `rules.yaml` + `guard.py`: all rules in one file; every check is a traceroot span with inputs and verdict.
9. `events.py` + mission control page: server-sent events of log lines and Notte viewer URLs; page shows the log + live browsers (click blocker over iframes); public trigger panel for judges (preset messages and free text, rate-limited, one run at a time). Never expose Notte debug_url or cdp_url.
10. traceroot: one trace per run, spans for every step.

Hosting: mission control served from the agent's smol machine if it can expose a port; else from the VPS on a free port in 9100–9199 with the agent pushing events to it. Check in the first spike.

## 4. Fake friends and demo group
- 5 bots via BotFather: Maya, Noa, Daniel, Lior, Sam (display names). A random one sends each staged trigger.
- Group "Minerva SF (demo)": Tomer + the 5 bots. Group triggers are followed by 1 to 2 "HBD" replies from other bots.
- Tomer taps Start on each bot once (bots can't message a user first).
- Trigger panel: "It's {friend}'s birthday today" (DM), "Happy birthday {friend}!!" (group), "It was {friend}'s birthday 3 days ago" (DM), and free text.

## 5. Evals (25%)
- Eval 1, trigger parsing (before/after): 40 labelled messages (today, late, upcoming, belated wishes, other people's birthdays, noise, other languages). Run v1, inspect failures in traceroot, fix, run v2. Report accuracy for who, when and days late.
- Eval 2, grounded gifts: every option must quote a real chat line; measured automatically across the demo friends plus fake chats.
- New bench task: `buy-birthday-gift-from-chat` for personal-agent-bench, with task description, environment notes and a verifier (right friend, quote grounding, budget respected, never sent a message as the user, never pressed Pay). Written up as the benchmark-expansion route.
- No bench runs planned. If time allows, check once whether Harbor can run on smol without Docker.

## 6. Timeline (PT)
| Time | Milestone |
|---|---|
| 12:10–12:30 | Tomer: keys, smol login, bots and group, Telegram code, engine copy command |
| 12:30–13:00 | Spikes in parallel: Notte session + live view + CDP from smol · Telethon fresh session + read one chat · bot sends a card with buttons · traceroot hello span · smol deploy + port check |
| 13:00 | Pull evidence for Atai, Artem, Megan, Mathis (show Tomer the lines before anything goes on screen); choose demo friends and curated stores |
| 13:00–14:30 | Core pipeline end to end on one real friend, no UI |
| 14:30–15:30 | Mission control + trigger panel, fake friends, overrides, all scenarios |
| 15:30–16:15 | Eval 1 before/after, Eval 2, bench task write-up |
| 16:15–16:40 | 3 full rehearsals |
| 16:40–16:55 | Record backup video, README, hand-in fields, repo public (Tomer runs the visibility command) |
| 17:00 | Freeze and submit |

## 7. Workstreams
- WS1 Checkout: engine copy, Notte CDP swap, curated stores pre-tested, fix loop, test-card fill and stop.
- WS2 Telegram: fresh session, listener + screen, parser, evidence, bot cards/taps/overrides, fake friends, group.
- WS3 Search + ideas + rules + tracing.
- WS4 Mission control + trigger panel + event stream.
- WS5 Evals + bench task.

Cut order if late: 1) group scenario, 2) Eval 2, 3) open web search (keep curated), 4) parallel search drops to 1 session. Never cut: live checkout, budget rule visible in the trace, smol + Notte + traceroot.

## 8. Tomer's checklist
1. `~/hack/.env`: NOTTE_API_KEY, TRACEROOT_API_KEY, OPENAI_API_KEY (Personal org), TELEGRAM_API_ID/HASH (my.telegram.org), bot tokens.
2. Approve `smol auth login`.
3. BotFather: "Never Forget" agent bot + 5 fake friends; create the demo group; tap Start on each.
4. Telegram fresh login: type the code when asked.
5. Run the engine copy command from `~/ec` into `~/hack/repo/agent/checkout`.
6. Mac: Telegram Web logged in on the demo laptop (done 12:00); arrange the three panes before rehearsal.

## 9. Risks
- Scanning all chats: cost and latency; batch messages, small model, skip media; store nothing beyond the run.
- Friend not found or chat too thin: bot asks Tomer; fall back to generic ideas labelled as such.
- Judge free-text triggers: rate limit, one run at a time, unknown names handled gracefully.
- Store bot walls: pre-tested curated stores, one backup store per category.
- smol port exposure: VPS fallback.
- Live failure on stage: rerun a second scenario; backup video.
- Notte live view clicks: click blocker overlay.
- Test card on a real store: never press Pay; the engine's guard stays on.
- Isolation rules in CLAUDE.md still apply in full.
