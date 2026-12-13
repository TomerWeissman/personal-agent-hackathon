# Personal Agent Hackathon

> One-liner: TBD (what the agent does, in one sentence)

Built at the Personal Agents Hackathon, Frontier Tower SF, Dec 13 2026.

## How it works
TBD: the chore, the user's rules, and the steps the agent takes.

## Tools used
- **smol machines**: the agent runs inside an isolated microVM.
- **Notte**: the agent drives a real cloud browser.
- **traceroot**: every run is traced and replayable; benchmark runs scored in Evaluations.
- **Photon**: the agent messages the user (approvals, receipts).

## Containment and spending cap
- Runs only inside a smol machine, with test accounts and simulated payments.
- Hard spending cap: `SPENDING_CAP_USD` (default 50). The agent refuses any payment above it, and the refusal is recorded in the trace.
- Keys come from environment variables only; none are committed.

## Benchmark results (personal-agent-bench)
| Set | Score | Notes |
|---|---|---|
| Public (14 tasks) | TBD | |
| Held-out (6 tasks, released 15:45 PT) | TBD | |

Before/after: TBD (what failed, what changed, how it was verified).

## Demo
Live URL or video: TBD

## Layout
```
agent/       the personal agent
demo-site/   simulated bill / merchant site with test accounts
evals/       our own before/after eval cases
bench/       notes and adapters for personal-agent-bench
scripts/     setup and connection checks
```
