---
id: PRD-buyer-handoff (draft; a global PRD id is claimed with `tools.brain next-id prd` on main when this branch merges)
title: Buyer hand-off for a CAPTCHA (and the store link for sign-in walls)
type: prd
status: approved
owner: claude
updated: 2026-12-11
parent: Everything Checkout; Tomer's request relayed by the manager 2026-12-11 (~21:30 UTC, "approved in principle"; demo first). No roadmap row yet (open question 6)
quality_tier: T3
approved_by: tomer (Remote Control, 2026-12-12 ~23:35 UTC: "I approve"; 3DS stays out per open question 1)
---
# PRD: Buyer hand-off for a CAPTCHA

Lane: **Red** for the real-purchase page; the dry-run demo version is built first. Independent review done
(prd-reviewer, 2026-12-11: needs changes, 10 findings, folded in; section 10). Scope after the review: a CAPTCHA
before the card, solved by the buyer with clicks only. Store sign-in walls get the store's own checkout link
(as the old engine's phone hand-off did). 3-D Secure is out of this PRD (it needs an amendment to the approved
real-purchase PRD: open question 1).

Ported from the old engine (release/dec10-speed, `git show` only): `checkout_worker/captcha_assist.py` (PRD-0029:
region-only picture, card mask and "card in view" ending, taps mapped with the picture they were made on, AIM_JS,
Clicker through the frame's own target, SHOT_SETTLE_S, solved hold, give-up words, hand-off time, tap_summary),
`agent_pay/browser.py` (CAPTCHA_FRAME, CAPTCHA_BOX_FRAME, solved checks, `_solve_before_press`),
`checkout_worker/walls.py` LOGIN_ONLY_JS, `checkout_api/handoff.py` `build_handoff` (the store link, only when no
card was sent). New code, not a port: the page-level fallback for same-process frames; the demo wiring.

## 1. Business goal
More checkouts complete: a CAPTCHA before the card is today a dead end (the engine never solves or bypasses one).
The buyer clicks through it in a picture of just the CAPTCHA, and the engine finishes.

## 2. Success metric
On docs/regression-stores.md and docs/regression-stores-old-engine.md, the runs that stop at a CAPTCHA before the
card (baseline 2026-12-11: tiptop-online-store, starwest-botanicals, nalgene, greenmountaingrills) are re-run once
each with the hand-off on the demo by 2026-12-20: at least half complete within 3 minutes. Endings are counted
(solved, took too long, gave up, card in view); "card in view" must be 0.

## 3. Users & problem
Demo visitors (dry run, test card) first; approved buyers on the real-purchase page only after Tomer approves.

## 4. Scope
**In:** CAPTCHA before any card is typed (pre-stage or before typing at Pay); region-only pictures; clicks only;
sign-in walls detected and answered with the store's own checkout link (no card was sent).
**Out:** keys or typed answers of any kind; store sign-in through our browser; 3-D Secure; any hand-off after the
card is typed or after Place order; reading a challenge's images, audio, site key or token; host-site embeds.

## 5. Requirements
- R1. Trigger: at the engine's wall checks before any card is typed, an open challenge frame (CAPTCHA_FRAME) or a
  visible unsolved tick box (CAPTCHA_BOX_FRAME incl. Turnstile), as a direct child frame of the page. One hand-off
  per run.
- R2. The live view's full-page screencast stops while a hand-off is open; the buyer sees only region pictures
  (one clipped CDP screenshot of the challenge's box, or the padded union of several), each with a sequence
  number. A region over 60% of the viewport ends it.
- R3. Before every picture every card box in every frame is masked (opacity 0); an unmasked card box over the
  region ends the hand-off at once ("card in view"). Masks are removed at the end.
- R4. Clicks only. A click is mapped with the picture it was made on (sequence number; an unknown or stale one is
  refused), then sent only if the element at that point now is the challenge's own frame element (AIM_JS),
  through that frame's own CDP target at the point in its content, no sooner than 40 ms after the last
  screenshot. Refused clicks are never sent. At most 10 inputs per tick.
- R5. Time: 3 minutes from when the buyer first sees a picture, and never more than 4 minutes from the hand-off's
  start. Ends on solved (held 0.6 s), the challenge's own "try again later", timeout, the buyer leaving, or the run
  being cancelled (cancel ends the hand-off first; no new store visit is made for it).
- R6. After: solved -> the engine re-checks the walls and continues where it stopped. Not solved -> the run ends as
  today, with the store's own checkout link (build_handoff), only because no card was sent. An order call during
  the hand-off (a store's CAPTCHA callback can submit the form) makes the run "unclear"; nothing is pressed.
- R7. Sign-in wall: detected (LOGIN_ONLY_JS); the run stops before the card with the store's checkout link.
- R8. Endpoint (demo): `POST /api/handoff/click` with the demo's CSRF token and same-origin Origin, bound to the
  current lease owner, run id and hand-off id (a stale id is refused), a small JSON body (seq, fx, fy) and a rate
  limit of its own (60 a minute); `GET /api/handoff/stream` (SSE of pictures) for the same owner only.
- R9. Logging: counts only (clicks by answer, the ending, seconds); never positions, pictures or page text.
- R10. Politeness: the hand-off is part of the same store visit; the engine never retries a challenge itself; a
  store that showed one is noted in its recipe.
- R11. Kill switch: the engine's hand-off hook is set only when `EC_HANDOFF=1` and the page is the public demo;
  unset, behaviour is exactly today's.
- R12. Real-purchase page (after approval and a legal review): CAPTCHA only, before the card, region pictures only
  (its CSP gets `img-src data:`), the same endpoint rules on its own session; no 3DS.

## 6. Design
- `engine/handoff.py` (built): detection, region, mask, `Handoff.picture()/click()/ending()/close()`, `run()` loop.
- Engine hook (Builder A, runner.py): at the pre-stage and pre-typing wall checks, if `on_handoff` is set and
  `detect()` says "captcha", `await on_handoff(page)`; on "solved" re-check and continue. The legacy rung (sync
  Playwright in a thread) does not get the hook in this version.
- Real-purchase page (built 2026-12-12, after Tomer's approval): `buy/handoff.py`, behind `EC_BUY_HANDOFF=1` in
  buy.env (off by default, read again at every hand-off). The hand-off belongs to the session that asked for the
  pre-stage or Pay; `/buy/api/handoff/stream` and `/buy/api/handoff/click` sit behind the page's session, CSRF
  and Origin checks. The gate refuses a hand-off once a card was typed in the Pay or on that page, and
  `/buy/api/store-link` gives the store's own checkout link only after a sign-in wall or an unsolved CAPTCHA,
  never once a card was typed for that order and never after Place order.
- Demo: the screencast pauses (hub.stop) while a hand-off is open; `handoff.js` shows the region pictures in the
  same panel and sends clicks; the panel says "Please solve this check to continue" during pre-stage too.

## 7. Test plan (one or more per requirement)
R1 detection on fake frames (tick box, open challenge, invisible, nested refused) -- R2 region, too big, sequence
numbers -- R3 mask and "card in view" -- R4 off-picture, stale sequence, covered, clicked through the frame (local
fake challenge page) -- R5 solved hold, give-up words, both time caps, cancel -- R6 store link only before a card,
order call -> unclear -- R7 sign-in wall -> link, never a hand-off -- R8 CSRF, Origin, owner/run/hand-off id, rate
limit -- R9 counts only -- R11 hook unset without the flag. End to end on the demo with the local fake page.

## 8. Rollout & risks
Demo behind EC_HANDOFF=1; off by unsetting it. Real page only after Tomer approves this PRD and a legal review
(a person acting inside a merchant's checkout through our browser). Risks: challenges keep serving rounds to a
datacenter IP (time cap, then the link); the shared demo browser (no sign-in is ever done there, so no account
state carries over).

## 9. Open questions
1. 3-D Secure: amend the real-purchase PRD (R19 "never answer a challenge", R21 "no screenshots on the payment
   page") to allow a region view of the bank's frame after the press, or always say "unclear, check your card"?
2. Sign-in: stay with the store link, or later a hand-off in a fresh, thrown-away browser context per run?
3. The real-purchase PRD's R25 "never solve or get around a CAPTCHA": confirm a buyer solving it themselves is fine.
4. Time limit: 3 minutes, or shorter on the demo?
5. Store terms: a person solving a store's CAPTCHA through our browser (legal review).
6. Roadmap row for Everything Checkout (also the real-purchase PRD's question 9).

## 10. Review record
prd-reviewer, 2026-12-11: 3DS out (1, 2: no link after the press); keys and sign-in through the view dropped,
store link instead (3, 4); screencast pauses, region pictures with sequence numbers (5); frame-target dispatch,
settle, clicks only (6); endpoint rules (7); time caps, one per run, cancel (8); metric with stores, baseline and
date (9); a test per requirement, kill switch, legal gate, open questions, traceable parent (10).
