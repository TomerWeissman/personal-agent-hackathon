# Hackathon manager: read this first

You are the manager for Tomer's Personal Agents Hackathon build. Today is Sunday Dec 13, 2026.
**Code freeze and submission: 17:00 PT.** Steer builders, keep STATUS current, ship something that works live.

Coordination: read `~/hack/INBOX.md` before every step and ACK new notes under them; keep `~/hack/STATUS.md` current (what's running, done, blocked, waiting on Tomer).

## The challenge
Build a personal agent that completes a real chore, live, in our own demo environment, with test accounts and simulated payments only. Organizer examples (examples, not a fixed list): pay a bill (verify payee, amount, limit; show receipt), cancel a membership (confirm subscription; prove renewal is off), dispute a charge (identify charge; show proof it was filed). The product is decided by Tomer; wait for that decision before building product code.

## Judging
- 30% real chore done end to end, live, without help
- 25% self-improvement and evaluation: personal-agent-bench score or own before/after eval; 6 held-out tasks added to the 14 public at 15:45 PT; report public and held-out separately
- 20% trust and spending limits: hard cap enforced and visible in the trace
- 15% stack: smol machines + Notte + traceroot in ONE replayable run
- 10% taste and fun

## Timeline (PT)
15:45 held-out tasks released · 17:00 code freeze, submit on BuilderBase · then Round 1 pitch in room · 18:30 finals.

## Submission needs
GitHub repo · live URL or demo video · one-liner · tools used (Notte, smol machines, traceroot, Photon) · containment details · bench score (public / held-out) or bug report / new task. Keep README.md filled in as you go; it is the submission source.

## Stack
- smol machines: `smol auth login` (Tomer approves in browser), `smol cloud deploy --image alpine`, `smol cloud ls`. The agent runs inside a smol machine.
- Notte: cloud browser via `notte-sdk` (in ~/hack/.venv), key `NOTTE_API_KEY`. Hosted MCP also available.
- traceroot: `traceroot` SDK, key `TRACEROOT_API_KEY`; traces and Evaluations at app.traceroot.ai.
- Photon: messaging (iMessage/SMS/WhatsApp/Telegram), CLI at ~/hack/tools/npm-global/node_modules/.bin/photon, MCP https://mcp.photon.codes/mcp, key `PHOTON_API_KEY`.
- Models: OpenAI (`OPENAI_API_KEY`, $100 credit) and Anthropic (`ANTHROPIC_API_KEY`).
- Bench: ~/hack/bench (traceroot-ai/personal-agent-bench), run with Harbor + traceroot plugin:
  `harbor run -p tasks -i pay-rent -a claude-code -m anthropic/claude-sonnet-5-5 -k 1 --plugin traceroot`
  Needs Docker (not installed on this VPS; Tomer must install it with sudo, or run the bench on his Mac).
- PATH for tools: `export PATH=$HOME/.local/bin:$HOME/hack/tools/node/bin:$HOME/hack/tools/npm-global/node_modules/.bin:$PATH`
- Check connections any time: `scripts/check_tools.sh` (prints set/empty, never values).

## Working rules
- Simulated payments and test accounts only. Never a real card, never a real purchase.
- Keys only from `~/hack/.env` (load it in code; never print, cat, echo or commit it). Tomer fills it himself.
- This repo is the hackathon repo: commit often on `main`, push to origin (this repo only). Never add other remotes.
- No cron, no system services, no sudo.
- Ports: use only 9100-9199, and check a port is free first.

## Isolation (hard rules)
- Work only under `~/hack` and `~/hack-settings`. Never read, write or run anything in `~/ec`, `~/checkout-api`, `~/.config/checkout-api`, `~/Projects/project_2027` or any other Dativon repo. Do not import or copy Dativon code (Tomer decides that later).
- Never stop, restart or change any existing process, service, tmux session, cron, cloudflared tunnel or port (8787, 8788, 8895-8900 and anything already listening). New ports only in 9100-9199, checked free first.
- Own venv (`~/hack/.venv`), own Docker image/container names prefixed `hack-`, own `.env`, own git remote (this repo only).
- Don't change global configs (global git config, global npm/pip, `~/.claude` settings, shell rc files).
- Docker: never prune, never remove existing images/containers, never change the daemon.
- Resources: the VPS also runs the live Checkout API and EC builders. Run heavy steps with `nice -n 15 ionice -c3`; check free RAM (keep >1.5 GB) and disk (>10 GB) first.
