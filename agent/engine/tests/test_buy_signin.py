"""Real-purchase page: sign-in, sessions, CSRF, headers (PRD R1 to R12). A fake engine; no store, no card."""

import base64
import json
import re
import time

import httpx
import pytest

from everything_checkout.buy import oauth
from everything_checkout.buy.accounts import SESSION_S, Accounts, SignInError, digest
from everything_checkout.buy.app import PRE_COOKIE, SESSION_COOKIE, safe_next
from everything_checkout.buy.emailer import NoSender, console_sender
from everything_checkout.buy.settings import Settings, SettingsError, read_env
from everything_checkout.buy.store import Store
from tests.buy_fakes import EMAIL, ORIGIN, Page


def test_r1_magic_link_hashed_15_minutes_single_use(tmp_path):
    now = [1000.0]
    store = Store(tmp_path / "b.db", clock=lambda: now[0])
    store.approve(EMAIL)
    accounts = Accounts(store)
    token = accounts.request_link(EMAIL)
    row = store.one("SELECT * FROM magic_links")
    assert row["token_hash"] == digest(token) and token not in json.dumps(row)
    assert row["expires"] - row["created"] == 15 * 60
    accounts.redeem(token)
    with pytest.raises(SignInError):
        accounts.redeem(token)  # once
    late = accounts.request_link(EMAIL)
    now[0] += 15 * 60 + 1
    with pytest.raises(SignInError):
        accounts.redeem(late)  # expired


def test_r1_r2_same_limits_for_approved_and_unapproved_and_no_link_for_unapproved(tmp_path):
    store = Store(tmp_path / "b.db")
    store.approve(EMAIL)
    accounts = Accounts(store)
    assert accounts.request_link("stranger@example.com") is None
    assert store.one("SELECT COUNT(*) AS n FROM magic_links")["n"] == 0
    for email, already in ((EMAIL, 0), ("stranger@example.com", 1)):
        for _ in range(5 - already):
            accounts.request_link(email)
        with pytest.raises(SignInError) as error:
            accounts.request_link(email)
        assert error.value.status == 429


def test_r2_same_page_for_every_email_and_only_approved_gets_a_link(tmp_path):
    with Page(tmp_path) as page:
        pre = page.pre()
        a = page.client.post("/buy/signin", data={"email": EMAIL, "pre": pre}, headers=ORIGIN)
        b = page.client.post("/buy/signin", data={"email": "nobody@example.com", "pre": pre}, headers=ORIGIN)
        assert a.status_code == b.status_code == 200 and a.text == b.text
        links = page.wait_links()
        time.sleep(0.2)
        assert [to for to, _ in links] == [EMAIL]


def test_r1_per_ip_limit(tmp_path):
    with Page(tmp_path) as page:
        pre = page.pre()
        codes = [page.client.post("/buy/signin", data={"email": f"x{i}@example.com", "pre": pre}, headers=ORIGIN)
                 .status_code for i in range(11)]  # fmt: skip
        assert codes[:10] == [200] * 10 and codes[10] == 429


def test_r3_get_shows_a_confirm_page_and_uses_nothing_post_redeems(tmp_path):
    with Page(tmp_path) as page:
        pre = page.pre()
        page.client.post("/buy/signin", data={"email": EMAIL, "pre": pre}, headers=ORIGIN)
        token = re.search(r"token=([^&]+)", page.wait_links()[-1][1]).group(1)
        for _ in range(2):  # a link scanner opening it twice uses nothing up
            shown = page.client.get(f"/buy/auth?token={token}")
            assert shown.status_code == 200 and "Sign in as" in shown.text and EMAIL in shown.text
        assert (
            shown.headers["Referrer-Policy"] == "no-referrer" and shown.headers["Cache-Control"] == "no-store"
        )
        assert page.client.cookies.get(SESSION_COOKIE) is None
        done = page.client.post(
            "/buy/auth", data={"token": token, "pre": pre}, headers=ORIGIN, follow_redirects=False
        )
        assert done.status_code == 303 and done.headers["location"] == "/buy"


def test_r4_sign_in_forms_need_the_pre_session_token_and_origin(tmp_path):
    with Page(tmp_path) as page:
        pre = page.pre()
        assert (
            page.client.post("/buy/signin", data={"email": EMAIL, "pre": "wrong"}, headers=ORIGIN).status_code
            == 403
        )
        assert (
            page.client.post("/buy/signin", data={"email": EMAIL, "pre": pre}).status_code == 403
        )  # no Origin
        evil = {"Origin": "https://evil.example"}
        assert (
            page.client.post("/buy/signin", data={"email": EMAIL, "pre": pre}, headers=evil).status_code
            == 403
        )
        time.sleep(0.2)
        assert page.links == []


def test_r5_cookie_flags_12_hours_and_sign_out_ends_it_server_side(tmp_path):
    with Page(tmp_path) as page:
        pre = page.pre()
        page.client.post("/buy/signin", data={"email": EMAIL, "pre": pre}, headers=ORIGIN)
        token = re.search(r"token=([^&]+)", page.wait_links()[-1][1]).group(1)
        done = page.client.post(
            "/buy/auth", data={"token": token, "pre": pre}, headers=ORIGIN, follow_redirects=False
        )
        cookie = done.headers["set-cookie"]
        assert cookie.startswith(f"{SESSION_COOKIE}=") and "HttpOnly" in cookie and "Secure" in cookie
        assert "SameSite=strict" in cookie and "Path=/" in cookie and "Max-Age=43200" in cookie
        assert SESSION_S == 12 * 3600
        session = page.client.cookies.get(SESSION_COOKIE)
        csrf = page.csrf()
        page.client.post("/buy/signout", data={"csrf": csrf}, headers=ORIGIN)
        page.client.cookies.set(SESSION_COOKIE, session, domain="127.0.0.1")
        assert page.api("last").status_code == 401  # the old cookie no longer works


def test_r6_revoke_ends_a_live_session_and_r10_every_api_route_needs_one(tmp_path):
    with Page(tmp_path) as page:
        for path in ("last", "history", "events"):
            assert page.client.get(f"/buy/api/{path}").status_code == 401
        for path in ("lookup", "prestage", "pay", "pay-real", "cancel"):
            assert page.client.post(f"/buy/api/{path}", json={}, headers=ORIGIN).status_code == 401
        page.sign_in()
        assert page.api("last").status_code == 200
        page.app.state.store.revoke(EMAIL)
        assert page.api("last").status_code == 401
        assert "Email me a sign-in link" in page.client.get("/buy").text


def test_r7_google_claims_checked(tmp_path):
    def token(claims):
        body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        return f"x.{body}.y"

    good = {"aud": "cid", "iss": "https://accounts.google.com", "nonce": "n", "exp": time.time() + 60,
            "email_verified": True, "email": EMAIL}  # fmt: skip
    assert oauth.google_claims(token(good), "cid", "n")["email"] == EMAIL
    for bad in ({"aud": "other"}, {"iss": "https://evil"}, {"nonce": "m"}, {"exp": time.time() - 1},
                {"email_verified": False}):  # fmt: skip
        with pytest.raises(oauth.OAuthError):
            oauth.google_claims(token(good | bad), "cid", "n")


def test_r7_google_flow_fixed_redirect_and_approved_only(tmp_path):
    env = {"GOOGLE_CLIENT_ID": "cid", "GOOGLE_CLIENT_SECRET": "sec"}
    seen = {}

    def handler(request: httpx.Request):
        form = dict(x.split("=", 1) for x in request.content.decode().split("&"))
        seen.update(form)
        claims = {"aud": "cid", "iss": "https://accounts.google.com", "nonce": seen["nonce"], "exp": time.time() + 60,
                  "email_verified": True, "email": seen["email"]}  # fmt: skip
        body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        return httpx.Response(200, json={"access_token": "a", "id_token": f"x.{body}.y"})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    page = Page(tmp_path, env=env)
    page.app = __import__("everything_checkout.buy.app", fromlist=["create_app"]).create_app(
        page.settings, engine=page.engine, http=http, link_sender=lambda *a: None
    )
    page.app.state.store.approve(EMAIL)
    page.client = __import__("fastapi.testclient", fromlist=["TestClient"]).TestClient(
        page.app, base_url="https://127.0.0.1"
    )
    with page:
        for email, ok in ((EMAIL, True), ("stranger@example.com", False)):
            begin = page.client.get("/buy/auth/google", follow_redirects=False)
            target = httpx.URL(begin.headers["location"])
            assert target.host == "accounts.google.com"
            assert target.params["redirect_uri"] == "http://127.0.0.1:8895/buy/auth/google/callback"
            assert target.params["code_challenge_method"] == "S256"
            seen["nonce"], seen["email"] = target.params["nonce"], email
            done = page.client.get(f"/buy/auth/google/callback?state={target.params['state']}&code=c",
                                   follow_redirects=False)  # fmt: skip
            assert seen["redirect_uri"].endswith("%2Fbuy%2Fauth%2Fgoogle%2Fcallback")
            assert (done.status_code == 303) is ok
            if ok:
                assert "Max-Age=43200" in done.headers["set-cookie"]  # the one 12-hour session function
                page.client.cookies.clear()
        wrong = page.client.get("/buy/auth/google/callback?state=forged&code=c", follow_redirects=False)
        assert wrong.status_code == 400


def test_r8_safe_next():
    assert safe_next("/buy/x") == "/buy/x"
    for bad in (
        "https://evil.example",
        "//evil.example",
        "/buy//evil",
        "/buy/\\evil",
        "/other",
        "/buy/" + "a" * 300,
    ):
        assert safe_next(bad) == ""


def test_r9_console_link_only_when_local():
    printed = []
    console_sender(True, out=lambda *a, **k: printed.append(a[0]))(
        "x@example.com", "http://127.0.0.1/buy/auth?token=t"
    )
    assert printed and "token=t" in printed[0]
    with pytest.raises(NoSender):
        console_sender(False, out=lambda *a, **k: printed.append(a))(
            "x@example.com", "https://x/buy/auth?token=t"
        )
    assert len(printed) == 1


def test_r11_r12_headers_host_and_json_only(tmp_path):
    with Page(tmp_path) as page:
        answer = page.client.get("/buy")
        csp = answer.headers["Content-Security-Policy"]
        assert "frame-ancestors 'none'" in csp and "script-src 'self'" in csp and "unsafe-inline" not in csp
        assert (
            answer.headers["X-Frame-Options"] == "DENY"
            and "max-age" in answer.headers["Strict-Transport-Security"]
        )
        assert "<script>" not in answer.text and "<style>" not in answer.text
        assert page.client.get("/buy", headers={"Host": "evil.example"}).status_code == 403
        csrf = page.sign_in()
        assert "<script>" not in page.client.get("/buy").text
        assert page.api("lookup", {"url": "https://shop.example/products/a"}, "wrong").status_code == 403
        as_form = page.client.post(
            "/buy/api/lookup", data={"url": "x"}, headers={**ORIGIN, "X-EC-CSRF": csrf}
        )
        assert as_form.status_code == 415


def test_r26_env_file_must_be_private(tmp_path):
    env = tmp_path / "buy.env"
    env.write_text("EC_BUY_REAL=1\n")
    env.chmod(0o644)
    with pytest.raises(SettingsError):
        read_env(env)
    env.chmod(0o600)
    assert read_env(env) == {"EC_BUY_REAL": "1"}
    settings = Settings.load(tmp_path / "data")
    assert oct(settings.data_dir.stat().st_mode & 0o777) == "0o700"
    Store(settings.db_path)
    assert oct(settings.db_path.stat().st_mode & 0o777) == "0o600"


def test_pre_cookie_is_host_only_and_strict(tmp_path):
    with Page(tmp_path) as page:
        cookie = page.client.get("/buy").headers["set-cookie"]
        assert cookie.startswith(f"{PRE_COOKIE}=") and "HttpOnly" in cookie and "Secure" in cookie


def test_same_origin_posts_pass_with_or_without_an_origin_and_cross_site_ones_are_refused(tmp_path):
    with Page(tmp_path) as page:
        pre = page.pre()
        data = {"email": EMAIL, "pre": pre}
        assert page.client.get("/buy").headers["Referrer-Policy"] == "same-origin"
        ok_origin = page.client.post("/buy/signin", data=data, headers={"Origin": "http://localhost:8895"})
        ok_null = page.client.post(
            "/buy/signin", data=data, headers={"Origin": "null", "Sec-Fetch-Site": "same-origin"}
        )
        ok_absent = page.client.post("/buy/signin", data=data, headers={"Sec-Fetch-Site": "same-origin"})
        assert [r.status_code for r in (ok_origin, ok_null, ok_absent)] == [200, 200, 200]
        refused = [
            page.client.post(
                "/buy/signin", data=data, headers={"Origin": "null", "Sec-Fetch-Site": "cross-site"}
            ),
            page.client.post("/buy/signin", data=data, headers={"Origin": "null"}),
            page.client.post("/buy/signin", data=data),
            page.client.post(
                "/buy/signin",
                data=data,
                headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "same-origin"},
            ),
        ]
        assert [r.status_code for r in refused] == [403, 403, 403, 403]


@pytest.mark.parametrize("host", ["localhost:8895", "127.0.0.1:8895"])
def test_console_link_points_at_the_host_the_page_was_opened_on(tmp_path, host):
    with Page(tmp_path) as page:
        pre = page.pre()
        page.client.post("/buy/signin", data={"email": EMAIL, "pre": pre}, headers={**ORIGIN, "Host": host})
        link = page.wait_links()[-1][1]
        assert link.startswith(f"http://{host}/buy/auth?token=")


def test_public_mode_and_odd_hosts_keep_the_configured_url(tmp_path):
    with Page(tmp_path, env={"EC_BUY_PUBLIC_URL": "https://buy.example.com"}) as page:
        pre = page.pre()
        page.client.post(
            "/buy/signin", data={"email": EMAIL, "pre": pre}, headers={**ORIGIN, "Host": "localhost:8895"}
        )
        assert page.wait_links()[-1][1].startswith("https://buy.example.com/buy/auth?token=")
    with Page(tmp_path / "b") as page:
        pre = page.pre()
        page.client.post(
            "/buy/signin", data={"email": EMAIL, "pre": pre}, headers={**ORIGIN, "Host": "localhost:9999"}
        )
        assert page.wait_links()[-1][1].startswith("http://127.0.0.1:8895/buy/auth?token=")
