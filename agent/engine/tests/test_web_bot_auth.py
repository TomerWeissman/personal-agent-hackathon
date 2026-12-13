"""Web Bot Auth (engine/web_bot_auth.py), ported from the old engine's test_web_bot_auth.py. Every key is a
throwaway generated in the test (no key material in any file). The old tests' byte-for-byte draft vectors need
a fixed key, so here a signature is checked by verifying it with the generated key's public half, and the
header format exactly as verifiers expect it. Plus our own rules: off by default, a key only under ~/ec and
never the live service's, never a payment host or third party, no buyer data in the headers."""

import base64
import os
import stat

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from everything_checkout.engine import web_bot_auth
from everything_checkout.engine.web_bot_auth import (
    KeyFileError,
    Signer,
    SigningPolicy,
    directory_signature,
    identified,
    is_payment_host,
    load_private_key,
    make_key_file,
    public_jwk,
    public_x,
    sign_httpx_request,
    signature_base,
    signer_from_env,
    site_of,
    thumbprint,
)

AGENT = "https://agent.example-ec.test"


@pytest.fixture
def key():
    return Ed25519PrivateKey.generate()  # throwaway, never written anywhere


def test_the_keyid_is_the_jwk_thumbprint_and_the_jwk_is_public_only(key):
    jwk = public_jwk(key)
    assert jwk["kid"] == thumbprint(jwk["x"]) and "d" not in jwk
    assert jwk["kty"] == "OKP" and jwk["crv"] == "Ed25519" and jwk["alg"] == "EdDSA"


def test_the_signature_input_has_the_wire_format_verifiers_check(key, monkeypatch):
    monkeypatch.setattr(web_bot_auth, "LIFETIME_S", 3600)
    nonce = base64.b64encode(b"n" * 64).decode()
    headers = Signer(key, AGENT).headers("https://example.com/any/path?q=1", now=1735689600, nonce=nonce)
    keyid = thumbprint(public_x(key))
    assert headers["Signature-Agent"] == f'"{AGENT}"'
    assert headers["Signature-Input"] == (
        f'sig1=("@authority" "signature-agent");created=1735689600;keyid="{keyid}";alg="ed25519"'
        f';expires=1735693200;nonce="{nonce}";tag="web-bot-auth"'
    )
    assert headers["Signature"].startswith("sig1=:") and headers["Signature"].endswith(":")


def test_a_signature_verifies_with_the_public_key_and_expires_in_a_minute(key):
    headers = Signer(key, AGENT).headers("https://Shop.Example.com:443/cart", now=1_800_000_000)
    params = headers["Signature-Input"].removeprefix("sig1=")
    base = signature_base([('"@authority"', "shop.example.com"), ('"signature-agent"', f'"{AGENT}"')], params)
    key.public_key().verify(base64.b64decode(headers["Signature"][6:-1]), base)  # raises if wrong
    assert ";created=1800000000;" in params and ";expires=1800000060;" in params


def test_the_directory_signature_verifies(key):
    body = web_bot_auth.jwks_text(key).encode()
    signed = directory_signature(key, "agent.example-ec.test", body, 1735689600, 1735693200, digest=True)
    params = signed["Signature-Input"].removeprefix("binding=")
    lines = [
        ('"@authority";req', "agent.example-ec.test"),
        ('"content-digest"', web_bot_auth.content_digest(body)),
    ]
    key.public_key().verify(base64.b64decode(signed["Signature"][9:-1]), signature_base(lines, params))


def test_payment_frames_and_third_parties_are_never_signed_and_the_store_is():
    policy = SigningPolicy("https://www.shop.example.com/products/mug")
    policy.main_frames.add("TAB")
    assert policy.should_sign("https://www.shop.example.com/cart", "FRAME", "XHR")
    assert policy.should_sign("https://cdn.shop.example.com/a.js", "FRAME", "Script")
    assert not policy.should_sign("https://js.stripe.com/v3/elements-inner-card.html", "F2", "Document")
    assert not policy.should_sign("https://api.stripe.com/v1/payment_methods", "FRAME", "XHR")
    assert not policy.should_sign("https://checkout.pci.shopifyinc.com/build/card", "F3", "Document")
    assert not policy.should_sign("https://flex.cybersource.com/microform", "F4", "Document")
    assert not policy.should_sign("https://www.google-analytics.com/collect", "FRAME", "Ping")
    # A tab that navigates to the store's own checkout domain carries the identity there too.
    assert policy.should_sign("https://checkout.shop-payments.example.net/c/1", "TAB", "Document")
    # Even a top-level navigation to a payment provider (PayPal's redirect) goes unsigned.
    assert not policy.should_sign("https://www.paypal.com/checkoutnow", "TAB", "Document")


def test_sites_and_payment_hosts():
    assert (
        site_of("www.shop.co.uk") == "shop.co.uk" and site_of("cole487.gumroad.com") == "cole487.gumroad.com"
    )
    assert is_payment_host("m.stripe.network") and not is_payment_host("notstripe.com")


def test_identity_adds_the_signature_and_names_us_and_changes_nothing_else(key):
    ua = "Mozilla/5.0 (X11; Linux x86_64) HeadlessChrome/140.0.0.0 Safari/537.36"
    sent = {"User-Agent": ua, "Accept": "text/html", "Signature": "page-made"}
    headers = identified(sent, "https://shop.example.com/", Signer(key, AGENT))
    assert headers["User-Agent"] == f"{ua} EverythingCheckout/1.0 (+{AGENT}/bot)"
    assert headers["Accept"] == "text/html" and headers["Signature-Agent"] == f'"{AGENT}"'
    assert set(headers) == {"User-Agent", "Accept", "Signature", "Signature-Input", "Signature-Agent"}


def test_no_buyer_data_in_the_signature_headers(key):
    url = "https://shop.example.com/cart/1:1?checkout[email]=ana%40shop.co&checkout[shipping_address][zip]=62701"
    text = " ".join(Signer(key, AGENT).headers(url).values())
    assert "ana" not in text and "62701" not in text and "checkout" not in text and "/cart" not in text


def test_the_key_file_is_made_0600_never_overwritten_and_refused_when_others_can_read_it(tmp_path):
    path = tmp_path / "conf" / "web-bot-auth.pem"
    made = make_key_file(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert public_jwk(load_private_key(path)) == public_jwk(made)
    with pytest.raises(FileExistsError):
        make_key_file(path)
    os.chmod(path, 0o644)
    with pytest.raises(KeyFileError, match="chmod 600"):
        load_private_key(path)


def test_off_by_default_and_only_our_own_key_under_ec(tmp_path):
    assert signer_from_env({}) is None
    with pytest.raises(KeyFileError, match="both"):
        signer_from_env({"EC_WEB_BOT_AUTH_AGENT": AGENT})
    home_ec = tmp_path / "ec"
    ours = home_ec / "keys" / "web-bot-auth.pem"
    make_key_file(ours)
    env = {"EC_WEB_BOT_AUTH_KEY_FILE": str(ours), "EC_WEB_BOT_AUTH_AGENT": AGENT, "EC_HOME_EC": str(home_ec)}
    assert signer_from_env(env).agent == AGENT
    outside = tmp_path / "elsewhere" / "k.pem"
    make_key_file(outside)
    with pytest.raises(KeyFileError, match="under"):
        signer_from_env({**env, "EC_WEB_BOT_AUTH_KEY_FILE": str(outside)})
    live = home_ec / "checkout-api" / "k.pem"  # even under ~/ec, a checkout-api folder is never a source
    make_key_file(live)
    with pytest.raises(KeyFileError, match="live service"):
        signer_from_env({**env, "EC_WEB_BOT_AUTH_KEY_FILE": str(live)})
    with pytest.raises(KeyFileError, match="https"):
        signer_from_env({**env, "EC_WEB_BOT_AUTH_AGENT": "http://agent.example-ec.test"})


def test_the_engine_is_unsigned_by_default(tmp_path):
    from everything_checkout.config import Config
    from everything_checkout.engine.runner import Engine

    engine = Engine(Config.from_env({"EC_DATA_DIR": str(tmp_path)}))
    assert engine.signer is None and engine.browser.signer is None and engine.lookup_client is None


def test_lookup_hook_signs_the_store_never_a_payment_host(key):
    seen = {}

    def handle(request):
        seen[request.url.host] = dict(request.headers)
        return httpx.Response(200, json={})

    signer = Signer(key, AGENT)
    hook = {"request": [lambda request: sign_httpx_request(signer, request)]}
    client = httpx.Client(
        transport=httpx.MockTransport(handle), event_hooks=hook, headers={"User-Agent": "UA"}
    )
    client.get("https://shop.example.com/products.json")
    client.get("https://api.stripe.com/v1/x")
    assert seen["shop.example.com"]["signature-agent"] == f'"{AGENT}"'
    assert "EverythingCheckout/1.0" in seen["shop.example.com"]["user-agent"]
    assert "signature" not in seen["api.stripe.com"] and seen["api.stripe.com"]["user-agent"] == "UA"
