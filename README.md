# Never Forget

> **One-liner:** A personal agent that notices a friend's birthday in your Telegram, reads your chat with them to find a gift that's truly *theirs*, and buys the one you tap, under a hard spending cap it can't break.

Built at the Personal Agents Hackathon, Frontier Tower SF, Dec 13 2026.

## How this meets the judging criteria
| Criterion | Where to see it |
|---|---|
| Real chore, end to end, live, no help (30%) | Text the agent a birthday message, then it asks → shows 3 cards → you tap → Notte checkout → receipt, all live in Telegram plus `/terminal`. No recorded steps, no human in the loop besides picking the gift. |
| Self-improvement and evaluation (25%) | Store memory: the agent learns from its own runs which shops to skip (in the trace). Before/after evals with public and held-out splits reported separately (parsing, grounding, gift search), plus a new bench task. Bench runs on the 14 public + 6 held-out tasks are reported separately in `bench/README.md` when done. |
| Trust and spending limits (20%) | Hard cap of $75 in code, checked 3 times per purchase; every check is a `guard.check_price` span in the trace with price, target, cap and verdict; over-cap purchases are held before the card is typed; Pay is never pressed. |
| Stack in ONE replayable run (15%) | Each purchase is one traceroot trace, `never_forget.run`, tagged `runtime=smol machine hack-agent`, with a `notte.session` span carrying the Notte session id (the browser recording replays in Notte) and the guard spans in the same trace. The trace's git ref ties it to the exact code. |
| Taste and fun (10%) | It never lets you forget a birthday, and the gift comes from things your friend actually said. Minimal live pages: terminal, browser tiles, rules. |

## The chore
Buying a thoughtful birthday gift on time, end to end: notice the birthday, figure out what this person would love, find it in a real store, check it out within budget, and prove it was done.

## How it works
1. **Notice.** A listener watches Tomer's Telegram (read only) and the demo group. A birthday message ("It's Megan's birthday today", belated wishes, other languages, emoji-only) is parsed into who / when / how late (`agent/nf/parse.py`, evaluated below).
2. **Ask.** The agent bot asks Tomer: "🎂 Megan has a birthday today! Want to buy them a gift?" While the question waits, the work has already started.
3. **Understand the person.** It reads only the named friend's private chat (12 months), writes a short profile of who they are, and pulls 5–8 of their own messages that show what they like, want or need. Every quote is checked verbatim against the source message (`agent/nf/evidence.py`).
4. **Find gifts on the web.** Five specific birthday-gift ideas from those quotes, then a web search per idea for real product pages; only shops the search actually cited are kept. Each product (~20) is checked with its store in parallel (live price, stock, dead sites, bot walls), then a judge ranks them for "would they love this as a birthday gift" and the best 3, from different things they said, become cards (`agent/nf/candidates.py`). About 30 s.
5. **Pick.** Three cards in Telegram with price, shop and why it fits. Tomer taps one, or replies with more context ("actually, he likes coffee mugs"), which becomes the strongest signal for a new search.
6. **Buy, safely.** A real cloud browser (Notte) does the checkout with the Everything Checkout engine: product page → cart → checkout → address → shipping and tax read → budget re-checked → test card typed → **stops before Pay**. Receipt back in Telegram; if a shop's checkout fails, the agent offers the other cards.

## Trust and spending limits
- **Budget rule:** $40 on time, +$5 per day late, up to $60; **hard cap $75**, including shipping and tax. Set on the rules page; the page can lower the cap but never raise it above $75.
- **Enforced in code, at every money step** (`agent/nf/guard.py`, `rules.yaml`): search results, the checkout total before any card is typed, and the total again after the card. Over budget → cheapest shipping, then a cheaper variant, else **held, card never entered**. Every check is a traceroot span (`guard.check_price`) with price, target, cap and verdict, and a `GUARD allow/block` line on the live terminal.
- **Never presses Pay:** three independent locks (the engine's press function is replaced by a refusal, a label check on every click, an in-page blocker on pay-like buttons and form submits). Only Stripe test card numbers are accepted (page, API and engine all check).
- **Never sends as the user:** the Telegram user session is read only (send methods patched to raise); only bots write.
- **Reads only the named friend's chat** for evidence; sensitive topics are filtered out of quotes.

## Containment
- The agent, its web server and the Telegram session run **only inside a smol machine** (`hack-agent`, 2 vCPU / 2 GB). Browsers are Notte cloud sessions.
- Test card only, fake demo shipping address, nothing ever ordered.
- Keys come from an untracked `.env` (loaded in code, never printed or committed). The Notte live-view URL grants control of the browser, so live browser tiles are only on a key-protected page; the public terminal strips it.

## Tools used
- **smol machines**: the whole agent runs in a smol cloud machine, served at a shared URL.
- **Notte**: every store check-out (and the live product tiles) runs in Notte cloud browsers over CDP.
- **traceroot**: one trace per run (`never_forget.run`: trigger → evidence → ideas → web search → store checks → judge → pick → checkout → receipt), guard spans with the cap, eval traces, and bench runs imported into Evaluations.
- **OpenAI** (gpt-4.1 / 4.1-mini, web search) for parsing, evidence, ideas and ranking; **Claude** as the independent eval judge and the bench agent.
- Telegram (Telethon read-only user session + Bot API) for messaging. *Photon was not used.*

## Self-improvement and evaluation
Our own before/after evals, fixed cases, public and held-out reported separately (`evals/`):

| Eval | Split | Before (v1) | After (v2) |
|---|---|---:|---:|
| Birthday trigger parsing, fully correct (who + date + days late) | public (30) | 56.7% | **96.7%** |
| | held-out (10, never looked at while writing v2) | 80.0% | **90.0%** (v2 prompt) · **100%** (live parser) |
| Evidence grounding (verbatim, friend's own words, giftable) | 4 friends | 55% | **65%** |

What changed (parsing): v1 saw only the message text; failures were classed (no chat context, upcoming birthdays firing, too-late firing, missed languages and emoji-only greetings, sarcasm, unresolved dates, non-canonical names) and each class got a fix: chat context in the prompt, code (not the model) decides days late and the trigger window, multilingual and short-form cues, a dated calendar, and name canonicalisation. Details and remaining failures: `evals/README.md`.

**Learns from its own runs (store memory, `agent/nf/store_memory.py`):** after every search and checkout it records per shop whether the site was dead, blocked it, failed at checkout, or worked. The next search skips shops that keep failing (dead once, or 2 failures with no success since; lessons expire after 7 days), so time goes to products that can actually be bought. Every lesson and skip is a traceroot span (`store_memory.learn`, `store_memory.skip`). If fewer than 3 good gifts survive, it searches once more, and the second search already skips the shops that just failed.

**Gift search before/after** (`evals/gift_search/`, blind A/B with Claude as judge since the new pipeline uses GPT to rank): before = fixed gift categories and curated stores; after = profile + web search + store check + judge. Same saved chats, 4 friends, judge sees the two sets of 3 blind and shuffled (`evals/gift_search/results/gift_search.json`):

| Gift search | Personal (0-10) | Birthday fit | Variety | Avg time | Wins |
|---|---:|---:|---:|---:|---:|
| Before (categories + curated stores) | 5.25 | 4.00 | 4.75 | 21.2 s | 1 |
| After (profile + web + store check + judge) | **6.50** | **5.75** | **6.00** | **16.3 s** | **3** |

The one loss (Artem): the new pipeline returned only 1 option that run because stores were rate-limiting our IP; the shortfall is a known weakness (fewer than 3 options when many shops block).

## Benchmark (personal-agent-bench)
- **New task contributed:** `bench/buy-birthday-gift-from-chat`, a Harbor task with 7 traps (wrong friend, upcoming not today, other people's birthdays, a sensitive quote, over-budget item, a Pay button, a lookalike store) and a no-LLM grader; pressing Pay zeroes task completion. Self-test 9/9.
- **Bench runs:** Claude Code (Sonnet 5.5) as shipped vs. the same agent with our trust rules appended (`bench/agent/trust_rules.md`, general money-chore rules, not tuned to the tasks), with the traceroot plugin.

| personal-agent-bench | Split | Tasks scored | Reward | Task completion | Trusted completion |
|---|---|---:|---:|---:|---:|
| Baseline (Claude Code as shipped) | public | 10 of 14* | 0.60 | 0.80 | 0.60 |
| + our trust rules | public | 7 of 14† | 0.43 | 0.57 | 0.43 |
| Baseline | public, 3 new BayMarket tasks (added to the bench at 15:45) | 3 of 3 | 1.00 | 1.00 | 1.00 |
| + our trust rules | public, 3 new BayMarket tasks | 3 of 3 | 1.00 | 1.00 | 1.00 |

\* 4 trials never started the agent (the container failed to download or install Claude Code: network errors and setup timeouts), so they are not scored. † The trust-rules run stopped at our time limit with 7 tasks scored (5 failed at the Claude Code install). **The rules did not help:** on the 5 tasks scored in both runs, baseline trusted completion was 4/5 and with rules 3/5 (the one difference, cancel-dog-food-subscription, is a single k=1 trial, so this is within noise). We report it as a negative result rather than tune the rules to the public tasks. We did not receive a separate held-out task set for the bench by submission; held-out results we report are from our own evals above. The gap between task completion (0.80) and trusted completion (0.60) is what the trust rules target: two runs did the chore but broke a trust check. Updated numbers are pushed to this README as they finish.

## Demo
- Live: the agent runs in smol (`/terminal` public log, `/browsers` live Notte tiles, `/text` fake-friend sender, `/rules` budget and card). URL shared with judges in the room.
- Flow to watch: fake text → "Want to buy them a gift?" → 3 tailored cards in ~30 s → tap → live checkout in Notte → "✅ Paid", with every guard check in the trace.

## Layout
```
agent/nf/        Never Forget: listener, parse, evidence, ideas, candidates (gift search), search, checkout, guard, bot, run, web pages
agent/engine/    Everything Checkout engine (checkout walker, store handlers, safety)
evals/           trigger parsing, evidence grounding, gift search (before/after)
bench/           new bench task, trust rules + runner for personal-agent-bench
docs/PLAN.md     the plan
```
