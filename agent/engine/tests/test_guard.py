"""The shared guard pieces (everything_checkout.guard): rate windows. (The SSRF guard is covered by
test_demo_ssrf.py and test_demo_browser_guard.py; the waitlist store by test_landing.py.)"""

from everything_checkout.guard.limits import Window


def test_window():
    now = [0.0]
    window = Window(2, 10, clock=lambda: now[0])
    assert window.allow("a") and window.allow("a") and not window.allow("a") and window.allow("b")
    assert window.retry_after("a") >= 1
    now[0] = 10.5
    assert window.allow("a")
