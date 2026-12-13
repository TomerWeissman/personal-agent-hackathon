---
id: PRD-real-purchase-page (draft; a global PRD id is claimed with `tools.brain next-id prd` on main when this branch merges, then the file moves to prd/)
title: Everything Checkout signed-in real-purchase page (Tomer only)
type: prd
status: approved
owner: claude
updated: 2026-12-11
parent: Everything Checkout (INBOX 2026-12-11T17:20Z item 2, 17:25Z, 17:30Z; no roadmap row yet, open question 9)
quality_tier: T3
approved_by: tomer (Remote Control, 2026-12-11 ~19:20 UTC: "I approve the real checkout")
---
# PRD: Everything Checkout signed-in real-purchase page (Tomer only)

Lane: **Red** (moves money with a real card). Needs Tomer's approval after one independent review (done:
prd-reviewer, 2026-12-11, verdict "needs changes"; its 10 findings are folded in below, see section 9). No
real-order code is written until Tomer approves.

## 1. Business goal
Let Tomer make real purchases through Everything Checkout from anywhere (not only through an SSH tunnel to
127.0.0.1:8890), with the same engine and widget UI the public dry-run demo shows, so he can prove the product
end to end on real stores while no one else can charge a card through it.

## 2. Success metric
- Tomer completes 3 real purchases on 3 different stores through the page within a week of approval. For each:
  the store's order number is shown, Place order was pressed exactly once (the page's log, R14), and the amount
  on Tomer's card statement (he checks within 3 days) equals the total the page showed or the total he
  confirmed. The leak grep (R24) finds no card digits after each purchase.
- Zero real orders by any other account; every refused attempt is in the page's log.

## 3. Users & problem
- Tomer, by hand, with his own card. Today real purchases need an SSH tunnel and `EC_ALLOW_REAL=1` on the
  machine-wide page (127.0.0.1:8890), which turns real orders on for anyone who can reach that port.
- Later (not in this PRD): a few approved testers, through the same approved list.

## 4. Scope
**In:**
- A separate host for this page only: `buy.everything.dativon.com` (decided, not open: the public demo and the
  embeddable widget on everything.dativon.com render store data, so the card page must not share their origin).
- Sign-in by email magic link and "Continue with Google", ported from the Checkout API (sources in 6.2).
- An approved-emails list (Tomer only), changed only by Tomer by hand with a CLI command.
- Real purchases with a card typed into the page (no vault), the existing engine, the price rule and the cap.
- Its own SQLite database and env file under ~/ec, its own session cookie, its own browser profile.
**Out (explicitly not doing):**
- No vault, Link, Crossmint or saved cards. No card storage of any kind.
- No sign-up for unapproved emails, no early-access requests, no billing, no admin page, no GitHub sign-in.
- Real mode is never reachable through `widget.js`, a host-key embed or the public demo.
- Nothing of checkout.dativon.com's: its database, sessions, env, OAuth client, Resend key or code paths
  are never read, shared or called. Only the git copy in ~/ec/old-engine is read, for the port.
- No deploy in this PRD's build step; going online is a separate go from Tomer.

## 5. Requirements

Sign-in and sessions
- R1. Magic link: a random token (`secrets.token_urlsafe(32)`), stored only as its SHA-256, valid 15 minutes,
  single use (marked used inside one transaction before any session is made). At most 5 link requests per
  email per hour and 10 per client IP per hour, for every email typed, approved or not (client IP from
  CF-Connecting-IP only when the request comes from loopback, as `checkout_api/ratelimit.py client_ip`).
- R2. A link is sent only to an approved email. Every email typed gets the same "check your email" page, the
  same rate limits and the same response time (the send runs in the background for approved emails), so the
  page never tells whether an email is approved.
- R3. The link opens a confirm page (GET shows "Sign in as <email>?" with a button; a POST with a pre-session
  CSRF token redeems it), so an email link scanner can't use up the link or get the session. `/buy/auth`
  answers with `Referrer-Policy: no-referrer` and `Cache-Control: no-store`; the app's access log is off for
  it and the token never appears in our logs.
- R4. Before sign-in (the sign-in and confirm forms), a pre-session double-submit CSRF token (random value in
  an HttpOnly cookie and a hidden field) plus a same-origin Origin header; both are required.
- R5. Session: a random token in an HttpOnly, Secure, SameSite=Strict cookie (`__Host-ec_buy`), stored only as
  SHA-256, with its own random CSRF token. Lifetime 12 hours, made in ONE function used by both the magic
  link and Google paths; ended server-side by Sign out.
- R6. Approval is checked at sign-in and again on every `/buy/api/*` request. There is no "gate off"
  setting: the approved list always applies.
- R7. Google sign-in: OpenID Connect authorization code with PKCE S256, `state` and `nonce` in a short-lived
  HttpOnly Secure cookie (10 min); the ID token from Google's token endpoint is checked for aud (our client
  id), iss (Google), nonce, expiry and `email_verified`; only an approved email gets a session. The
  `redirect_uri` comes from the configured public URL, never from the request. Off unless
  GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET are set.
- R8. After sign-in, redirect only to a path under `/buy/` with no `//`, no `\`, under 200 characters
  (`safe_next`); the next-path cookie is HttpOnly and Secure.
- R9. Email: Resend (`RESEND_API_KEY`, `EMAIL_FROM`) with a User-Agent header. With no key the link is printed
  to the console only when the public URL is `http://127.0.0.1` or `http://localhost`; otherwise email sign-in
  answers 503 and prints nothing.
- R10. Every `/buy/api/*` route, including GET `/events` and `/history`, needs a valid session for an approved
  email. Anonymous visitors get the sign-in page only (no lookup, no pre-stage).

Page protections
- R11. Strict headers on every response: CSP `default-src 'self'; script-src 'self'; style-src 'self';
  frame-ancestors 'none'; form-action 'self'; base-uri 'none'` (no inline script, no third-party script),
  `X-Frame-Options: DENY`, HSTS, `Referrer-Policy: no-referrer`. Store data is set only as text, never HTML.
- R12. Host header must be the buy host or 127.0.0.1; every POST needs the session CSRF token and a
  same-origin Origin; JSON endpoints refuse form posts. Binds 127.0.0.1 (cloudflared in front is Tomer's step).

Real purchases
- R13. Real orders happen only when ALL hold, checked in middleware BEFORE the request body is read (so the card
  is never parsed on a refused request): the kill switch is on (R20); a valid session; the email approved
  (checked now); CSRF and Origin valid; the account not locked (R16). The engine gets `allow_real` per call
  from this check (a new parameter of `Engine.pay`), not from the machine-wide EC_ALLOW_REAL, which this page
  never reads or changes.
- R14. Every real-order attempt is logged in the page's own table before Pay starts and updated after: time,
  account id, store host, total, outcome, store order number, refusals with their reason. Never the card, the
  address, the email body or the magic-link token.
- R15. Price rule unchanged in substance, enforced on the server: the shown total must equal the total the
  server last sent for that run, and a confirmed total must equal the exact total of the last "asked" outcome
  the server sent for that run, usable once. Before the full price: only within item + max($5, 10%). Hard cap
  $250 per order (`HARD_CAP_CENTS`, not configurable). Real orders in USD only (a checkout in any other
  currency stops before the card).
- R16. Limits per account, per rolling 24 hours: at most 3 real purchases and $250 in total, where "placed"
  and "unclear" outcomes count toward both; 3 outcomes that are "failed" or "unclear" (not "stopped" or
  "asked") lock real orders for that account until Tomer resets it with the CLI. The engine gets a
  `max_total_cents` per call (the day's remaining budget) and refuses before Place order above it.
- R17. One real purchase at a time on the whole machine: a lock file `~/ec/buy-data/real-order.lock` (flock)
  held from card typing to the outcome, across all processes (this page, the local page, the widget).
- R18. Place order is pressed exactly once and never retried. Once card typing starts, Cancel, closing the tab
  or a dropped connection are ignored until the outcome; the outcome and order number are kept (R14) and shown
  when Tomer reloads the page.
- R19. 3-D Secure or one-time-code challenges: if a challenge is visible before Place order, stop and show it as
  "the bank asks for a check; finish on the store" (nothing pressed); if one appears after the press, report
  "unclear" with the page's words; never answer a challenge.
- R20. Kill switch read on every Pay, not only at start: real orders are on only when `EC_BUY_REAL=1` in the env
  file AND the flag file `~/ec/buy-data/real-orders-on` exists. `bin/buy off` removes the flag (effective on the
  next request, no restart).
- R21. The card: typed by the person into the page's card fields, sent once in the Pay request body over HTTPS,
  parsed by hand into a `bytearray` (payment/base.py `Card`), wiped in `finally` after typing and on every error
  path; never in a log, error, event, screenshot, trace, HAR, the database or any model context. Screenshots and
  tracing are off on the payment page. Exceptions are scrubbed (tested).
- R22. Real orders run in a browser profile of their own (`~/ec/buy-data/browser`, 0700), never shared with dry
  runs or the demo, with autofill, form saving and password saving off (prototype chromium.py and
  browser_launch.py no-form-memory flags and preferences), and its HTTP cache and session storage cleared after
  every real purchase.
- R23. The page's browser starts only while a signed-in session is active and closes 10 minutes after the last
  request, so it counts toward the machine's 2-browser cap only while Tomer is using it.
- R24. Leak grep after each real purchase (scripted, `bin/buy leakgrep`): ~/ec/buy-data (database, browser
  profile and cache), ~/ec/data, the page's log files, the journal for its service, tmux scrollback of its
  window, /tmp: the card number in plain, spaced, dashed and UTF-16 forms. Tomer runs it with his card number
  typed at the prompt (not stored); the script reports file names only.
- R25. Politeness as everywhere: one visit per store per purchase, the machine-wide politeness budget, back off
  on 403/429, never solve or get around a CAPTCHA.

Operations
- R26. Own SQLite file `~/ec/buy-data/buy.db` and env file `~/ec/buy-data/buy.env` (both 0600, folder 0700,
  this login only); the app refuses to start if either is group- or world-readable.
- R27. Started and stopped by `bin/run_buy.sh start|stop|status` (PID file `~/ec/buy-data/buy.pid`, stop by
  that PID only), on 127.0.0.1:8895, nice 15.
- R28. Notices: every placed or unclear real order emails Tomer (store, total, order number or the unclear
  words) through the same Resend sender; `bin/run_buy.sh status` and a check in STATUS.md show if the process is
  down.
- R29. The CLI (`bin/buy approve|revoke|reset-lock|on|off|list|leakgrep`) is for Tomer by hand. Agents never run
  `approve`, `reset-lock` or `on`, and never edit buy.env or the flag file; every CLI change is logged with time
  and command in buy.db.

## 6. Design

### 6.1 Components
- `buy/app.py`: routes `/buy` (sign-in or widget), `/buy/signin` (POST), `/buy/auth` (GET confirm page, POST
  redeem), `/buy/auth/google` and its callback, `/buy/signout` (POST), and `/buy/api/*` (lookup, pre-stage,
  pay, cancel, events, history) over the existing engine, with middleware for R10 to R13 and R20.
- `buy/accounts.py`, `buy/emailer.py`, `buy/oauth.py`, `buy/ratelimit.py`: ported (6.2), each naming its source.
- Engine changes (small, tested): `Engine.pay(..., allow_real: bool, max_total_cents: int)` instead of reading
  `config.allow_real` for this caller; the machine-wide lock of R17; Cancel ignored during a real pay (R18);
  USD-only for real orders (R15); 3DS check before the press (R19).
- Widget UI: the same `<everything-checkout>` component in real mode (no TEST tag, card fields empty, Dry run
  toggle shown and ON by default), plus a bar with the signed-in email and Sign out. Layout follows the
  sign-in and real-purchase mockups shared with Tomer (location to be given, question 6).

### 6.2 Ports from the Checkout API (release/dec10-speed, read-only copy in ~/ec/old-engine)
| Piece | Source | Change |
|---|---|---|
| Magic link (token, SHA-256, 15 min, once, 5 per email per hour), `clean_email`, `digest`, sessions with CSRF, sign-out | `products/checkout_api/src/checkout_api/site/accounts.py` (`magic_link`, `redeem`, `_session`, `session`, `sign_out`) | No keys, plans, instant accounts or login links; 12 h sessions; limits for every email (R1, R2); redeem by POST (R3) |
| Approved emails | `site/early_access.py` (`access_approvals`, `approved`, `approve`) | No gate-off switch (`CHECKOUT_EARLY_ACCESS`); no request form; CLI only, logged |
| Resend email, console link on localhost only | `site/emailer.py` (`resend_sender`, `console_sender`, `body`) | Our subject and words; our sender; also the order notices (R28) |
| Google sign-in (PKCE, state, nonce, ID-token checks, approval before any account or session) | `site/oauth.py` (`google_claims`, `add_oauth_routes` begin/finish) | Google only; `/buy/auth/google`; its `start_session` (30-day session of its own) replaced by our one session function (R5) |
| Sign-in and auth routes, `safe_next`, the "Continue with Google" button | `site/new_flow.py` (`signin`, the `/auth` route, `safe_next`, `NEXT_COOKIE`, `GOOGLE_G`) | Paths under `/buy`; confirm page (R3); next cookie Secure |
| CSRF check on POST | `site/routes.py` (`check_csrf`) | Plus the Origin check and the pre-session token (R4) |
| Client IP and rate limits | `checkout_api/ratelimit.py` (`client_ip`, the limiter) | Limits of R1 |

### 6.3 What Tomer sets up himself
1. Approve his email: `bin/buy approve <his email>` (he runs it; agents don't, R29).
2. Resend: an API key for the dativon.com sending domain and a sender address, into `~/ec/buy-data/buy.env` as
   `RESEND_API_KEY=` and `EMAIL_FROM=`.
3. Google: an OAuth client (Web application) with authorized redirect URI
   `https://buy.everything.dativon.com/buy/auth/google/callback`; `GOOGLE_CLIENT_ID=` and `GOOGLE_CLIENT_SECRET=`
   in the same file.
4. `EC_BUY_PUBLIC_URL=https://buy.everything.dativon.com`; when he wants real orders, `EC_BUY_REAL=1` and
   `bin/buy on`.
5. The env file: `install -m 600 /dev/null ~/ec/buy-data/buy.env`; never committed. The app checks only that it is
   0600 and parses it itself; agents do not open it.
6. The cloudflared route for buy.everything.dativon.com to 127.0.0.1:8895 (his step; Claude does not touch
   cloudflared).

### 6.4 Threat model
- Script on the page (store data, a third-party script, a sibling page): separate host (Scope), strict CSP and
  no inline script (R11), store data as text only. This is what protects the CSRF token, the card fields and
  the confirmed total.
- Clickjacking: `frame-ancestors 'none'`, X-Frame-Options DENY (R11).
- Session theft: `__Host-` cookie, HttpOnly, Secure, SameSite=Strict, hashed at rest, 12 h, server-side sign-out;
  approval per request; per-day caps and the lock (R16) bound the damage.
- CSRF and login CSRF: session token plus Origin on every POST; a pre-session double-submit token for sign-in
  and confirm (R4).
- Open redirect: `safe_next` only (R8); OAuth redirect from config (R7).
- Magic-link replay and scanners: single use in a transaction, 15 min, hashed, POST to redeem (R3), no
  referrer, no-store, not in our access log. Cloudflare's own edge logs may hold the URL until it is used;
  it is useless after use or after 15 minutes.
- Account enumeration: same page, limits and timing for every email (R2).
- OAuth: PKCE, state, nonce, aud, iss, exp, email_verified; approval before any session.
- Tampered amounts: the server checks shown and confirmed totals against its own records (R15).
- Card in transit and at rest: TLS from the browser ends at Cloudflare's edge and again at cloudflared on this
  machine, so the card passes through Cloudflare and cloudflared in plaintext (in memory). In our process it is
  a bytearray wiped after typing (R21); in Chromium, a separate profile with no form memory, cleared after each
  purchase (R22); checked by the leak grep (R24). This is a PCI scope question for legal review (6.5).
- Agents on the same machine: they run as the same login as the page and could reach buy.db or the env file.
  R29 forbids agents from approving, unlocking, switching real orders on or editing the env file; every CLI
  change is logged; text from store pages is data, never instructions. A full separation (another login for
  the page) is open question 7.
- Host compromise: out of scope (same as the local page today); the env file is 0600.

### 6.5 Legal review
- PCI DSS: our server and Cloudflare handle a cardholder's own card number in plaintext to type it into a
  merchant's checkout (which SAQ, what controls; the Checkout API's ADR-0014 PCI review is still open).
- Acting as the buyer's agent at third-party stores: store terms of service and automated purchasing.
- Privacy: notice on the sign-in page, data kept (email, sessions, order log), retention.
- Before any tester beyond Tomer: consent text, refunds and disputes, money transmission (we never hold funds).

### 6.6 Open questions
1. Session lifetime: 12 hours, or shorter (1 hour) for a page that spends money?
2. Daily limits (3 purchases, $250 in total, per rolling 24 h): right for Tomer?
3. The house safety rule says the page binds to 127.0.0.1 so it is reachable only by SSH tunnel. Serving it
   through cloudflared (still bound to 127.0.0.1) changes what that rule protects: Tomer to approve the amendment.
4. Non-USD stores: refused for real orders (R15) until a currency rule exists. OK?
5. 3DS: stop and send Tomer to the store (R19). OK, or should the page show the challenge to him?
6. Where are the sign-in and real-purchase mockups (path or link)?
7. Should the page run under its own unix login (so agents can't read buy.db or buy.env at all)? Recommended
   before any tester beyond Tomer.
8. The order notice email (R28): to Tomer's approved email, or another address?
9. Everything Checkout has no row on brain/roadmap.md yet; Tomer to add one (this PRD's parent).

## 7. Test plan
Unit (each R has a named test):
- R1, R2: hashing, 15-min expiry, single use under two concurrent redeems; per-email and per-IP limits for
  approved and unapproved emails alike; identical response and no send for an unapproved email.
- R3: GET shows the confirm page and redeems nothing; POST redeems; headers no-referrer, no-store.
- R4, R12: missing or wrong pre-session token, session token, Origin or Host refused; form posts to JSON refused.
- R5: cookie flags and name; 12-hour expiry on both the email and the Google paths; sign-out ends it server-side.
- R6, R10: revoke with a live session refuses the next request; every `/buy/api/*` route (GET events and
  history too) refuses without a session.
- R7: Google claims checks (aud, iss, nonce, exp, unverified email) against a stub token endpoint; unapproved
  email gets no session; redirect_uri fixed.
- R8: `safe_next` refusals; next cookie flags. R9: 503 and no print off localhost; console print on localhost.
- R11: headers on every route; no inline script in the page.
- R13: the gate matrix (each condition off) refuses before the body is read (a body that would crash the card
  parser proves it); the engine call gets allow_real only from this gate.
- R14: attempts and refusals logged; card, address and token absent from the table.
- R15: a tampered shown or confirmed total refused; a confirmed total usable once; non-USD stops; cap $250.
- R16: counts and dollars per rolling 24 h incl. unclear; lock after 3 failed or unclear; reset by CLI.
- R17: two processes paying at once: the second waits or is refused (real flock across two processes).
- R18: Cancel and disconnect during a real pay don't close the page; outcome shown on reload.
- R19: a visible challenge before the press stops; after the press, unclear.
- R20: `bin/buy off` refuses the next Pay without a restart.
- R21: card never in logs, errors, events, the database (scrub tests incl. exception text); wiped after typing.
- R22, R24: no form-memory preferences in the real-order profile; cache cleared; the leak grep finds a planted
  test number in each listed place and nothing after a clean run.
- R26, R27, R29: permission refusals; start and stop by PID; CLI changes logged.
Integration (local, no real store): sign-in by console link on 127.0.0.1; a dry run through `/buy` on a local
test store; a "real" order against a local fake store that records presses (pressed exactly once; second Pay
refused; unclear not retried; notice email sent to a test outbox).
UX review: the sign-in and real-purchase pages against the mockups before Tomer's first use.
Live: only by Tomer, after approval, on stores of his choice; leak grep after each.

## 8. Rollout & risks
- Build with real orders off (`EC_BUY_REAL` unset, no flag file). Dry runs through `/buy` first. Tomer's first
  real purchase only after this PRD is approved, and after he sets the env values, runs `bin/buy approve` and
  `bin/buy on` himself.
- Rollback: `bin/buy off` (next request refused), `bin/run_buy.sh stop`, `bin/buy revoke <email>`.
- Risks: a store that charges and then shows an unclear page (reported, never retried; Tomer checks his card);
  3DS on his card (R19); datacenter-IP bot walls during a real order (fall through only before payment);
  Resend or Google outages (the other sign-in path still works); the page's browser counts toward the 2-browser
  cap and shares CPU with live customer checkouts (R23: only while in use; nice 15).

## Change 2026-12-11, approved by Tomer

Tomer, on Remote Control: "I don't want to have another stop, if you clicked early, it just commits the full
payment." So R15 changes for one case only:

- Pay pressed BEFORE any full price was shown (the page sends `early: true` and no shown total): the server waits
  for the store's full price for that exact order (up to 90 s), then pays that total with no "Total is $X. Pay?"
  stop. Still enforced: the $250 cap per order (over it: stop, nothing pressed), 3 orders and $250 per rolling 24 h,
  USD only, the wrong-item guard, Place order once and never retried, the card rules and every gate check.
- Pay pressed AFTER a full price was shown: unchanged. Only the total the visitor saw is paid; a different total
  at Pay asks.
- The page says it before the click, under the Pay button while the full price loads: "Pressing Pay now pays the
  full price with shipping and tax when it arrives (up to $250)".
- Engine hook (Builder A): `Engine.pay(..., pay_up_to_cents=N)` meaning "pay whatever total the checkout shows at
  Pay if it is at most N" (N = the lower of $250 and the day's remaining dollars), so a store that recalculates
  between pre-stage and Pay doesn't stop an early press. The page passes it when the engine has it; until then an
  early press pays the pre-staged full price exactly, and a total that changed in between asks (rare).
- Tests: tests/test_buy_real.py (early Pay pays the fetched total once; over the cap stops with nothing pressed;
  the day limit, USD and a late price still refuse; after a shown price a changed total still asks; the hook is
  passed only for an early press).

## 9. Review record
prd-reviewer, 2026-12-11: needs changes, 10 findings. Folded in: separate host and strict CSP (finding 1 ->
Scope, R11); card path through Cloudflare and Chromium, defined leak grep (2 -> 6.4, R22, R24); server-side
amounts and USD only (3 -> R15); engine hooks for allow_real and the day budget, gate before the body (4 -> R13,
R16, 6.1); cancel and 3DS during Pay (5 -> R18, R19); machine-wide lock and browser cap (6 -> R17, R23); live
kill switch, start and stop, notices (7 -> R20, R27, R28); login CSRF, POST redeem, token logging, rate limits
for all, session on every API route, port details (8 -> R1 to R10, 6.2); env under ~/ec, agents vs CLI,
127.0.0.1 rule amendment, roadmap parent (9 -> R26, R29, questions 3, 7, 9); a test per requirement and a UX
review (10 -> section 7). Still open for Tomer: section 6.6.
