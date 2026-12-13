"""The public pages' guards, shared by the widget service, the landing page and the demo chat: the SSRF guard for
store links and every outgoing request (netguard, proxy, http.guarded_client), rate windows (limits) and the
waitlist store (early_access). Moved here from the old local demo package (2026-12-13), which is gone."""
