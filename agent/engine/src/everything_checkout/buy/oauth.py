"""Continue with Google: OpenID Connect authorization code with PKCE (S256), state and nonce. Ported from the
Checkout API (release/dec10-speed, products/checkout_api/src/checkout_api/site/oauth.py: `google_claims`, the
begin/finish routes of `add_oauth_routes`), Google only, with the PRD's changes (R5, R7):
- the session comes from accounts.start_session (12 h, the one session function), not oauth.py's own;
- an unapproved email gets no session (start_session refuses);
- redirect_uri is built from the configured public URL, never from the request;
- the state cookie is HttpOnly, Secure, SameSite=Lax, 10 minutes (Lax: Google's redirect back is a top-level
  GET from another site).
Off unless GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET are in the env file. The ID token comes straight from
Google's token endpoint over TLS, so its signature isn't checked again (OpenID Connect Core 3.1.3.7); its aud,
iss, nonce, expiry and email_verified are.
"""

import base64
import hashlib
import hmac
import json
import secrets
import time
from urllib.parse import urlencode

AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
STATE_COOKIE = "__Host-ec_buy_oauth"
CALLBACK = "/buy/auth/google/callback"


class OAuthError(Exception):
    pass


def configured(env: dict) -> bool:
    return bool(env.get("GOOGLE_CLIENT_ID") and env.get("GOOGLE_CLIENT_SECRET"))


def begin(env: dict, public_url: str) -> tuple[str, str]:
    """(Google's authorize URL, the state cookie's value)."""
    state, verifier, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(48), secrets.token_urlsafe(16)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    query = {
        "client_id": env["GOOGLE_CLIENT_ID"],
        "redirect_uri": public_url + CALLBACK,
        "scope": "openid email profile",
        "state": state,
        "response_type": "code",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "nonce": nonce,
        "prompt": "select_account",
    }
    return f"{AUTHORIZE}?{urlencode(query)}", f"{state}.{verifier}.{nonce}"


def google_claims(id_token: str, client_id: str, nonce: str, now: float | None = None) -> dict:
    """The ID token's claims, checked: for us (aud), from Google (iss), this sign-in (nonce), not expired,
    a verified email."""
    try:
        payload = id_token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        raise OAuthError("That Google sign-in didn't finish. Try again.") from None
    aud = claims.get("aud")
    if (aud != client_id and not (isinstance(aud, list) and client_id in aud)) or claims.get(
        "iss"
    ) not in GOOGLE_ISSUERS:
        raise OAuthError("That Google sign-in didn't finish. Try again.")
    if not hmac.compare_digest(str(claims.get("nonce", "")), nonce or "-"):
        raise OAuthError("That Google sign-in didn't finish. Try again.")
    if float(claims.get("exp", 0)) < (now if now is not None else time.time()):
        raise OAuthError("That Google sign-in expired. Try again.")
    if claims.get("email_verified") not in (True, "true") or not claims.get("email"):
        raise OAuthError("Your Google email isn't verified. Sign in with your email instead.")
    return claims


def finish(env: dict, public_url: str, cookie: str, state: str, code: str, http) -> str:
    """The verified email of a finished Google sign-in. Raises OAuthError."""
    expected, _, rest = (cookie or "").partition(".")
    verifier, _, nonce = rest.partition(".")
    if not expected or not hmac.compare_digest(expected, state or "") or not code:
        raise OAuthError("That sign-in didn't finish. Try again.")
    fields = {
        "client_id": env["GOOGLE_CLIENT_ID"],
        "client_secret": env["GOOGLE_CLIENT_SECRET"],
        "code": code,
        "redirect_uri": public_url + CALLBACK,
        "grant_type": "authorization_code",
        "code_verifier": verifier,
    }
    token = http.post(TOKEN, data=fields, headers={"Accept": "application/json"}).json()
    if not token.get("id_token"):
        raise OAuthError("Google refused the sign-in. Try again.")
    return str(google_claims(token["id_token"], env["GOOGLE_CLIENT_ID"], nonce)["email"])
