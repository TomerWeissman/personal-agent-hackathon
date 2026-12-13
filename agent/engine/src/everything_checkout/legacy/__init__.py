"""The old engine's own checkout walk, forked as the method ladder's last fallback (Tomer, 2026-12-11 02:23Z:
"never fail a purchase the old engine could have completed").

Forked from release/dec10-speed (each file names its source in its first lines; imports rewritten to this
package, code otherwise unchanged so a diff against the source stays readable). One exception, for safety
(Tomer's cleanup list, 2026-12-13): agent_pay/browser.py is no longer byte-identical to its source. Its
CheckoutBrowser class and _fill_up_to_click were removed: they typed a card and pressed buttons on their own,
outside our runner's rules, and nothing here called them (only navigator.reach_pay_step runs).
- products/agent_card/checkout_worker/src/checkout_worker/: navigator.py (the walk: product page, options,
  add to cart, cart, checkout steps, Continue buttons, popups, departures, the pay step), forms.py (buyer
  details), box_typing.py, phone_box.py, address_check.py, step_choices.py (required radios, terms),
  seller_answers.py, payment_choice.py, stripe_link.py, shop_optin.py, walls.py (bot checks and false walls),
  stuck_reasons.py, preorder.py, departures.py, fast_walk.py, polite.py, robots.py, stage_clock.py, jobs.py.
- products/agent_card/prototype/src/agent_pay/ (as legacy/agent_pay/): browser.py, card_frames.py,
  autofill.py, totals.py, store_pages.py, and the small modules they import (tab_guard, browser_memory, held,
  sandbox_guard, store, state).

Left out on purpose: learning/ (LLM calls), captcha_assist.py, survey/, config.py and policy.py (the live
worker's settings and rules), relay and approval code, the typer and sealed cards, traces, web push, Web Bot
Auth (milestone 6). Nothing here imports another product at runtime.

How it is used (legacy_walk.py, not in this package): only `navigator.reach_pay_step` runs, on our own warm
Chromium through a CDP connection, in a worker thread (this code is sync Playwright). It walks to the pay
step and stops. It never sees a card: our runner finds the card boxes, types the card from our payment slot,
reads and checks the total, applies the price rule and the $250 cap, stops in a dry run, and presses Place
order at most once. No safety rule is left to this code.
"""
