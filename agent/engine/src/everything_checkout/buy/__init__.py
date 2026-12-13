"""The signed-in real-purchase page (docs/PRD-real-purchase-page.md, approved by Tomer 2026-12-11).

Tomer only (approved emails, entered by hand with bin/buy), bound to 127.0.0.1 (reached through his SSH
tunnel; open question 3 is not approved, so no cloudflared). Real orders stay off unless the page's own switch
(EC_BUY_REAL=1 in buy.env AND the flag file from `bin/buy on`), an approved session and every per-order check
pass. No live view on this page.
"""
