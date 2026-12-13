"""Sending the sign-in link and the order notices. Ported from the Checkout API (release/dec10-speed,
products/checkout_api/src/checkout_api/site/emailer.py: `body`, `resend_sender`, `console_sender`,
`resend_alert`): Resend (RESEND_API_KEY, EMAIL_FROM, with a User-Agent, which Resend requires) when configured;
otherwise, only when the page's public URL is local, the link is printed to this server's console (R9).
Elsewhere, with no key, sending raises and sign-in by email answers 503. Never logged by us."""

from collections.abc import Callable

import httpx

SUBJECT = "Your Everything Checkout sign-in link"
USER_AGENT = "everything-checkout-buy/1"


def body(link: str) -> tuple[str, str]:
    text = (
        f"Sign in to Everything Checkout:\n\n{link}\n\nThe link works once, for 15 minutes. "
        "If you didn't ask for it, ignore this email."
    )
    html = (
        f'<p>Sign in to Everything Checkout:</p><p><a href="{link}">Sign in</a></p>'
        "<p>The link works once, for 15 minutes. If you didn't ask for it, ignore this email.</p>"
    )
    return text, html


class NoSender(Exception):
    """No email sender configured and the page isn't local."""


def resend_sender(api_key: str, sender: str, http: httpx.Client | None = None) -> Callable[[str, str], None]:
    client = http or httpx.Client(timeout=15.0)

    def send(to: str, link: str) -> None:
        text, html = body(link)
        answer = client.post(
            "https://api.resend.com/emails",
            json={"from": sender, "to": [to], "subject": SUBJECT, "text": text, "html": html},
            headers={"Authorization": f"Bearer {api_key}", "User-Agent": USER_AGENT},
        )
        answer.raise_for_status()

    return send


def console_sender(local: bool, out=print) -> Callable[[str, str], None]:
    def send(to: str, link: str) -> None:
        if not local:
            raise NoSender("no email sender configured (set RESEND_API_KEY and EMAIL_FROM)")
        out(f"[local only] sign-in link: {link}", flush=True)

    return send


def resend_notice(
    api_key: str, sender: str, http: httpx.Client | None = None
) -> Callable[[str, str, str], None]:
    """A plain-text note to the approved email about a placed or unclear real order (R28)."""
    client = http or httpx.Client(timeout=15.0)

    def send(to: str, subject: str, text: str) -> None:
        answer = client.post(
            "https://api.resend.com/emails",
            json={"from": sender, "to": [to], "subject": subject, "text": text},
            headers={"Authorization": f"Bearer {api_key}", "User-Agent": USER_AGENT},
        )
        answer.raise_for_status()

    return send


def console_notice(out=print) -> Callable[[str, str, str], None]:
    def send(to: str, subject: str, text: str) -> None:
        out(f"[notice] {subject}: {text}", flush=True)

    return send


def senders(env: dict, local: bool, http: httpx.Client | None = None):
    """(link sender, notice sender) from the env file's values."""
    if env.get("RESEND_API_KEY") and env.get("EMAIL_FROM"):
        return (resend_sender(env["RESEND_API_KEY"], env["EMAIL_FROM"], http),
                resend_notice(env["RESEND_API_KEY"], env["EMAIL_FROM"], http))  # fmt: skip
    return console_sender(local), console_notice()
