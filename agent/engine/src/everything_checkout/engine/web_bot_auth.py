"""Web Bot Auth: Everything Checkout says who it is by signing its requests (RFC 9421 HTTP Message Signatures).

Forked from release/dec10-speed (b6a4d6af):
- products/agent_card/checkout_worker/src/checkout_worker/web_bot_auth.py: the signer, the wire format
  verifiers check today (Signature-Agent as a quoted string; ("@authority" "signature-agent"); created, a
  60 s expiry, keyid = the key's JWK thumbprint, alg, nonce, tag="web-bot-auth"), the directory signature, the
  key file rules (a regular 0600 file of this login, Ed25519 PEM), make_key_file. Unchanged but for names.
- products/agent_card/checkout_worker/src/checkout_worker/request_signer.py: which requests get our identity
  (SigningPolicy: a tab's top-level navigation and its site; never a payment provider's host, even from the
  store's page, never another third party), and how (identified: the three headers and a product token on
  the browser's own User-Agent; nothing else changes). The browser side is wired in engine/browser.py
  through its existing DevTools Fetch handler instead of the old separate socket.

OFF by default. On only when EC_WEB_BOT_AUTH_KEY_FILE names a key file under ~/ec (mode 600) and
EC_WEB_BOT_AUTH_AGENT names the origin serving our public key directory. Which key and which directory is
Tomer's decision (an outward-facing identity); nothing here registers or publishes anything. The live
Checkout API's key and config (~/checkout-api, ~/.config/checkout-api) are never read or used.
Signature headers carry only the store's authority, our agent origin, times and a random nonce: never buyer
or card data. Request bodies are never read here.
"""

import base64
import hashlib
import json
import os
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

PRODUCT = "EverythingCheckout/1.0"
TAG = "web-bot-auth"
DIRECTORY_TAG = "http-message-signatures-directory"
DIRECTORY_PATH = "/.well-known/http-message-signatures-directory"
DIRECTORY_TYPE = "application/http-message-signatures-directory+json"
LABEL = "sig1"
# Cloudflare: "a minute is often sufficient"; Google: at most 300 s. Each request gets its own signature.
LIFETIME_S = 60
COMPONENTS = ('"@authority"', '"signature-agent"')
DEFAULT_PORTS = {"http": 80, "https": 443}


class KeyFileError(Exception):
    """The key file is missing or unsafe. The message says which and how to fix it."""


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def public_x(private: Ed25519PrivateKey) -> str:
    raw = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return b64url(raw)


def thumbprint(x: str) -> str:
    """RFC 7638 JWK SHA-256 thumbprint of an Ed25519 key (RFC 8037 A.3): the keyid verifiers look up."""
    canonical = json.dumps({"crv": "Ed25519", "kty": "OKP", "x": x}, separators=(",", ":"), sort_keys=True)
    return b64url(hashlib.sha256(canonical.encode()).digest())


def public_jwk(private: Ed25519PrivateKey) -> dict:
    """Public members only: never `d`. Google wants alg, use and kid on each key."""
    x = public_x(private)
    return {"kty": "OKP", "crv": "Ed25519", "x": x, "kid": thumbprint(x), "alg": "EdDSA", "use": "sig"}


def jwks_text(private: Ed25519PrivateKey) -> str:
    """The directory body, compact: whoever hosts our key directory serves these exact bytes."""
    return json.dumps({"keys": [public_jwk(private)]}, separators=(",", ":"))


def authority(url: str) -> str:
    """RFC 9421 @authority: the lowercased host, with the port only when it isn't the scheme's default."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if ":" in host:
        host = f"[{host}]"
    port = parts.port
    return f"{host}:{port}" if port and port != DEFAULT_PORTS.get(parts.scheme) else host


def signature_params(components: tuple[str, ...], params: list[tuple[str, int | str]]) -> str:
    """The inner list and its parameters, in the given order (RFC 9421 2.3). Strings are quoted."""
    rendered = "".join(
        f";{name}={value}" if isinstance(value, int) else f';{name}="{value}"' for name, value in params
    )
    return f"({' '.join(components)}){rendered}"


def signature_base(lines: list[tuple[str, str]], params: str) -> bytes:
    """RFC 9421 2.5: one `"component": value` line each, then @signature-params, no trailing newline."""
    body = "".join(f"{name}: {value}\n" for name, value in lines)
    return f'{body}"@signature-params": {params}'.encode("ascii")


@dataclass(frozen=True)
class Signer:
    """Signs requests as `agent` (the origin that serves our key directory)."""

    private: Ed25519PrivateKey = field(repr=False)
    agent: str
    # The product token added to the browser's User-Agent (user_agent_token). The Checkout API names itself.
    product: str = PRODUCT

    @property
    def keyid(self) -> str:
        return thumbprint(public_x(self.private))

    @property
    def agent_header(self) -> str:
        return f'"{self.agent}"'

    def headers(self, url: str, now: int | None = None, nonce: str | None = None) -> dict[str, str]:
        """Signature-Agent, Signature-Input and Signature for one request to `url`."""
        created = int(time.time()) if now is None else now
        nonce = nonce if nonce is not None else base64.b64encode(os.urandom(64)).decode()
        params = signature_params(
            COMPONENTS,
            [
                ("created", created),
                ("keyid", self.keyid),
                ("alg", "ed25519"),
                ("expires", created + LIFETIME_S),
                ("nonce", nonce),
                ("tag", TAG),
            ],
        )
        base = signature_base(
            [('"@authority"', authority(url)), ('"signature-agent"', self.agent_header)], params
        )
        signature = base64.b64encode(self.private.sign(base)).decode()
        return {
            "Signature-Agent": self.agent_header,
            "Signature-Input": f"{LABEL}={params}",
            "Signature": f"{LABEL}=:{signature}:",
        }


def content_digest(body: bytes) -> str:
    return f"sha-256=:{base64.b64encode(hashlib.sha256(body).digest()).decode()}:"


def directory_signature(
    private: Ed25519PrivateKey,
    directory_authority: str,
    body: bytes,
    created: int,
    expires: int,
    digest: bool = False,
) -> dict[str, str]:
    """The directory response's own signature: proof that whoever serves the key set holds the key. It covers
    only the directory's authority (and, with `digest`, its body: draft-ietf -01), so it can be made once on
    this machine and served by the directory host, which never holds the private key. Without `digest` it is the form
    Cloudflare (directory draft -03) and Google document."""
    components = ('"@authority";req', '"content-digest"') if digest else ('"@authority";req',)
    params = signature_params(
        components,
        [
            ("created", created),
            ("expires", expires),
            ("keyid", thumbprint(public_x(private))),
            ("tag", DIRECTORY_TAG),
        ],
    )
    lines = [('"@authority";req', directory_authority)]
    if digest:
        lines.append(('"content-digest"', content_digest(body)))
    signature = base64.b64encode(private.sign(signature_base(lines, params))).decode()
    return {"Signature-Input": f"binding={params}", "Signature": f"binding=:{signature}:"}


def check_key_file(path: Path) -> None:
    """A regular file of this login, readable by nobody else (0600 or 0400)."""
    try:
        found = path.lstat()
    except FileNotFoundError:
        raise KeyFileError(
            f"{path} doesn't exist. Make one with everything_checkout.engine.web_bot_auth.make_key_file"
        ) from None
    if not stat.S_ISREG(found.st_mode):
        raise KeyFileError(f"{path} must be a regular file, not a link or folder")
    if found.st_uid != os.geteuid():
        raise KeyFileError(f"{path} must belong to this login")
    if found.st_mode & 0o077:
        raise KeyFileError(f"{path} must be readable by this login only: chmod 600 {path}")


def load_private_key(path: Path) -> Ed25519PrivateKey:
    check_key_file(path)
    try:
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    except ValueError:
        raise KeyFileError(f"{path} isn't a PEM private key") from None
    if not isinstance(key, Ed25519PrivateKey):
        raise KeyFileError(f"{path} must hold an Ed25519 key (verifiers accept only Ed25519)")
    return key


def make_key_file(path: Path) -> Ed25519PrivateKey:
    """A new key, written 0600 and never over an existing file (O_EXCL). Returns the key held in it."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as out:
        out.write(pem)
    return key


def user_agent_token(agent: str, product: str = PRODUCT) -> str:
    """Added to the browser's own User-Agent on the requests we sign: who we are, and where to read more."""
    return f"{product} (+{agent}/bot)"


# ---- which requests are signed (request_signer.py) ----
SIGNED = ("Signature-Agent", "Signature-Input", "Signature")
# Card fields and wallets live on these hosts (and their subdomains). Their requests are never changed.
PAYMENT_HOSTS = (
    "stripe.com", "stripe.network", "stripecdn.com", "link.com",
    "paypal.com", "paypalobjects.com", "venmo.com", "braintreegateway.com", "braintree-api.com",
    "shopifycs.com", "shopifyinc.com", "shop.app",
    "adyen.com", "adyenpayments.com", "squareup.com", "squarecdn.com", "square.site",
    "checkout.com", "authorize.net", "worldpay.com", "cybersource.com", "klarna.com", "klarnaservices.com",
    "afterpay.com", "clearpay.co.uk", "affirm.com", "sezzle.com", "apple.com", "pay.google.com",
    "payments.google.com", "paddle.com", "fastspring.com", "2checkout.com", "amazonpay.com",
    "payments-amazon.com", "mollie.com", "razorpay.com", "bolt.com", "recurly.com", "chargebee.com",
)  # fmt: skip
# Suffixes under which each label is its own site (a short public-suffix list for the stores we see).
MULTI_LABEL_SUFFIXES = frozenset({
    "co.uk", "org.uk", "ac.uk", "com.au", "net.au", "org.au", "co.nz", "co.jp", "com.br", "com.mx", "co.in",
    "co.za", "com.sg", "com.hk", "myshopify.com", "github.io", "netlify.app", "vercel.app", "pages.dev",
    "herokuapp.com", "square.site", "gumroad.com", "wixsite.com", "squarespace.com", "bigcartel.com",
})  # fmt: skip


def site_of(host: str) -> str:
    """The registrable domain, near enough: the last two labels, or three under a multi-label suffix."""
    labels = host.lower().strip(".").split(".")
    keep = 3 if ".".join(labels[-2:]) in MULTI_LABEL_SUFFIXES else 2
    return ".".join(labels[-keep:])


def is_payment_host(host: str) -> bool:
    host = host.lower().strip(".")
    return any(host == known or host.endswith(f".{known}") for known in PAYMENT_HOSTS)


class SigningPolicy:
    """Which requests get our identity. Sites are added as tabs navigate, so a store that moves its checkout
    to its own other domain (checkout.example-shop.com) is still signed."""

    def __init__(self, store_url: str):
        host = urlsplit(store_url).hostname or ""
        self.sites: set[str] = {site_of(host)} if host and not is_payment_host(host) else set()
        self.main_frames: set[str] = set()

    def should_sign(self, url: str, frame_id: str, resource_type: str) -> bool:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.scheme not in ("http", "https") or not host or is_payment_host(host):
            return False
        if resource_type == "Document" and frame_id in self.main_frames:
            self.sites.add(site_of(host))
            return True
        return site_of(host) in self.sites


def identified(headers: dict[str, str], url: str, signer: Signer) -> dict[str, str]:
    """The request's headers with our signature and the product token on its User-Agent."""
    kept = {name: value for name, value in headers.items() if name.lower() not in {h.lower() for h in SIGNED}}
    token = user_agent_token(signer.agent, signer.product)
    for name, value in kept.items():
        if name.lower() == "user-agent" and token not in value:
            kept[name] = f"{value} {token}"
    return kept | signer.headers(url)


# ---- configuration (ours) -------------------------------------------------------------------------------------
FORBIDDEN_PARTS = ("checkout-api",)  # the live service's own folders: never a key source for us


def signer_from_env(env: dict | None = None) -> "Signer | None":
    """None unless both EC_WEB_BOT_AUTH_KEY_FILE and EC_WEB_BOT_AUTH_AGENT are set. The key file must be
    under ~/ec and pass check_key_file; anything under the live Checkout API's folders is refused."""
    env = dict(os.environ if env is None else env)
    key_file, agent = env.get("EC_WEB_BOT_AUTH_KEY_FILE", ""), env.get("EC_WEB_BOT_AUTH_AGENT", "")
    if not key_file and not agent:
        return None
    if not (key_file and agent):
        raise KeyFileError("Web Bot Auth needs both EC_WEB_BOT_AUTH_KEY_FILE and EC_WEB_BOT_AUTH_AGENT")
    path = Path(key_file).expanduser().resolve()
    home_ec = (Path(env.get("EC_HOME_EC") or Path.home() / "ec")).resolve()
    if any(part in FORBIDDEN_PARTS for part in path.parts) or home_ec not in path.parents:
        raise KeyFileError(f"{path} must be our own key file under {home_ec}, not the live service's")
    if urlsplit(agent).scheme != "https" or not urlsplit(agent).hostname:
        raise KeyFileError("EC_WEB_BOT_AUTH_AGENT must be an https origin")
    return Signer(load_private_key(path), agent.rstrip("/"))


def cdp_headers(headers: dict[str, str]) -> list[dict[str, str]]:
    """Headers as the DevTools Fetch domain wants them on continueRequest."""
    return [{"name": name, "value": value} for name, value in headers.items()]


def sign_httpx_request(signer: "Signer", request) -> None:
    """An httpx request hook for the no-browser lookups: the same identity, never to a payment host."""
    host = request.url.host or ""
    if not host or is_payment_host(host):
        return
    signed = identified(dict(request.headers), str(request.url), signer)
    wanted = {"signature-agent", "signature-input", "signature", "user-agent"}
    for name, value in signed.items():  # httpx names headers in lower case: compare that way
        if name.lower() in wanted:
            request.headers[name] = value
