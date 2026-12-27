"""Zero Trust security verification tests for user auth, context binding, origin checks, and headers."""

from __future__ import annotations

import logging
import random
import socket
import threading
import time
from typing import Any

import uvicorn
from fastapi.testclient import TestClient

from app.config import Settings
from app.database import connect
from app.engines.pow import solve_pow
from app.main import create_app
from client import create_client_app
from tests.conftest import FakeClock, TEST_ADMIN_PIN


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _start_uvicorn(app, port: int):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started
    return server, thread


def _read_target_x(db_path, challenge_id: str) -> float:
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT target_x FROM challenges WHERE id = ?", (challenge_id,)).fetchone()
        assert row is not None, f"Missing challenge {challenge_id}"
        return float(row["target_x"])
    finally:
        conn.close()


def _complete_login(
    tc: TestClient,
    settings: Settings,
    *,
    username: str = "alice",
    password: str = "demo-password",
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run /captcha/init -> solve PoW -> /captcha/verify -> /submit and return response/cookie metadata."""
    req_headers = headers or {}
    r_init = tc.post("/captcha/init", headers=req_headers)
    assert r_init.status_code == 200
    init_data = r_init.json()
    cid = init_data["challenge_id"]

    target_x = _read_target_x(settings.db_path, cid)
    nonce, _ = solve_pow({"challenge_id": cid, **init_data["pow"]})

    r_verify = tc.post(
        "/captcha/verify",
        json={"challenge_id": cid, "x": target_x, "pow_nonce": nonce},
        headers=req_headers,
    )
    assert r_verify.status_code == 200
    v_data = r_verify.json()
    assert v_data["verified"] is True
    token = v_data["token"]

    r_submit = tc.post(
        "/submit",
        json={"username": username, "password": password, "captcha_token": token},
        headers=req_headers,
    )
    assert r_submit.status_code == 200
    assert r_submit.json() == {"ok": True}

    set_cookie = r_submit.headers.get("set-cookie", "").lower()
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie

    return {
        "widget_cookie": tc.cookies[settings.session.cookie_name],
        "user_cookie": tc.cookies[settings.user_auth.cookie_name],
        "submit_response": r_submit,
    }


def _assert_base_security_headers(res) -> None:
    assert res.headers.get("x-content-type-options") == "nosniff"
    assert res.headers.get("x-frame-options") == "DENY"
    assert res.headers.get("referrer-policy") == "no-referrer"
    assert res.headers.get("permissions-policy") == "camera=(), microphone=(), geolocation=()"


def _assert_html_headers(res) -> None:
    _assert_base_security_headers(res)
    assert "no-store" in res.headers.get("cache-control", "").lower()
    assert res.headers.get("pragma", "").lower() == "no-cache"
    csp = res.headers.get("content-security-policy", "")
    assert "frame-ancestors 'none'" in csp
    assert "object-src 'none'" in csp


def _assert_api_headers(res) -> None:
    _assert_base_security_headers(res)
    assert "no-store" in res.headers.get("cache-control", "").lower()
    assert res.headers.get("pragma", "").lower() == "no-cache"
    assert res.headers.get("content-security-policy") == "default-src 'none'; frame-ancestors 'none'"


def test_unauthenticated_welcome_fail_closed_backend_and_client(settings: Settings, clock: FakeClock) -> None:
    app = create_app(settings, clock=clock)
    with TestClient(app) as backend_tc:
        res_anon = backend_tc.get("/welcome")
        assert res_anon.status_code == 401
        assert "401 unauthorized" in res_anon.text.lower()
        assert "welcome to try my captcha website" not in res_anon.text.lower()
        _assert_html_headers(res_anon)

        # Having only widget cookie (without user auth cookie) still fails closed with 401.
        assert backend_tc.post("/captcha/init").status_code == 200
        res_widget_only = backend_tc.get("/welcome")
        assert res_widget_only.status_code == 401
        assert "welcome to try my captcha website" not in res_widget_only.text.lower()
        _assert_html_headers(res_widget_only)

    # Standalone client pointing to unreachable backend port must fail closed with 401.
    unused_port = _free_port()
    client_app = create_client_app(settings, api_url=f"http://127.0.0.1:{unused_port}")
    with TestClient(client_app) as client_tc:
        res_cli_anon = client_tc.get("/welcome")
        assert res_cli_anon.status_code == 401
        assert "401 unauthorized" in res_cli_anon.text.lower()
        assert "welcome to try my captcha website" not in res_cli_anon.text.lower()
        _assert_html_headers(res_cli_anon)

        # Even if both cookie names are forged, backend failure/unreachable must still fail closed with 401.
        client_tc.cookies.set(settings.session.cookie_name, "forged.sig")
        client_tc.cookies.set(settings.user_auth.cookie_name, "forged.sig")
        res_cli_forged = client_tc.get("/welcome")
        assert res_cli_forged.status_code == 401
        assert "welcome to try my captcha website" not in res_cli_forged.text.lower()
        _assert_html_headers(res_cli_forged)


def test_user_auth_session_lifecycle_and_logout_revocation(settings: Settings, clock: FakeClock) -> None:
    clock.set(10_000.0)
    app = create_app(settings, clock=clock)
    app.state.slider_rng = random.Random(101)

    with TestClient(app) as tc:
        # Unauthenticated /auth/session -> 401
        res_unauth = tc.get("/auth/session")
        assert res_unauth.status_code == 401
        assert res_unauth.json() == {"reason": "unauthorized"}

        # Login flow -> /auth/session 200 & /welcome 200
        auth_info = _complete_login(tc, settings, username="alice-zt")
        res_sess = tc.get("/auth/session")
        assert res_sess.status_code == 200
        sess_body = res_sess.json()
        assert sess_body["authenticated"] is True
        assert sess_body["username"] == "alice-zt"
        assert 0 < sess_body["expires_in"] <= settings.user_auth.session_ttl_sec

        res_welcome = tc.get("/welcome")
        assert res_welcome.status_code == 200
        assert "welcome to try my captcha website" in res_welcome.text.lower()
        assert "signed in as alice-zt" in res_welcome.text.lower()

        # Logout revokes session and clears cookie
        res_logout = tc.post("/logout")
        assert res_logout.status_code == 200
        assert res_logout.json() == {"ok": True}

        assert tc.get("/auth/session").status_code == 401
        assert tc.get("/welcome").status_code == 401

        # Replaying saved cookies after logout still returns 401 on both endpoints
        tc.cookies.set(settings.session.cookie_name, auth_info["widget_cookie"])
        tc.cookies.set(settings.user_auth.cookie_name, auth_info["user_cookie"])
        assert tc.get("/auth/session").status_code == 401
        assert tc.get("/welcome").status_code == 401


def test_standalone_client_welcome_authenticates_against_backend(settings: Settings, clock: FakeClock) -> None:
    clock.set(10_000.0)
    backend_port = _free_port()
    backend_app = create_app(settings, clock=clock)
    backend_app.state.slider_rng = random.Random(102)
    srv, thread = _start_uvicorn(backend_app, backend_port)

    try:
        with TestClient(backend_app) as backend_tc:
            auth_info = _complete_login(
                backend_tc,
                settings,
                username="<bob>",
                headers={"User-Agent": "ZT-Client/1.0"},
            )

        client_app = create_client_app(settings, api_url=f"http://127.0.0.1:{backend_port}")
        with TestClient(client_app) as client_tc:
            client_tc.cookies.set(settings.session.cookie_name, auth_info["widget_cookie"])
            client_tc.cookies.set(settings.user_auth.cookie_name, auth_info["user_cookie"])

            # Matching User-Agent succeeds and HTML-escapes username
            res_ok = client_tc.get("/welcome", headers={"User-Agent": "ZT-Client/1.0"})
            assert res_ok.status_code == 200
            assert "welcome to try my captcha website" in res_ok.text.lower()
            assert "signed in as &lt;bob&gt;" in res_ok.text.lower()
            assert "<bob>" not in res_ok.text
            _assert_html_headers(res_ok)

            # Mismatched User-Agent fails closed with 401 and revokes backend session
            res_bad_ua = client_tc.get("/welcome", headers={"User-Agent": "Attacker-UA/9.0"})
            assert res_bad_ua.status_code == 401
            assert "401 unauthorized" in res_bad_ua.text.lower()

            # Original User-Agent now also receives 401 because backend revoked session
            res_revoked = client_tc.get("/welcome", headers={"User-Agent": "ZT-Client/1.0"})
            assert res_revoked.status_code == 401
    finally:
        srv.should_exit = True
        thread.join(timeout=5.0)


def test_context_binding_user_and_admin_revoke_on_mismatch(settings: Settings, clock: FakeClock) -> None:
    clock.set(20_000.0)
    app = create_app(settings, clock=clock)
    app.state.slider_rng = random.Random(103)

    ua_legit = {"User-Agent": "LegitBrowser/1.0"}
    ua_attacker = {"User-Agent": "StolenCookieBot/2.0"}

    # 1. Stolen user cookies replayed on GET /welcome with different User-Agent -> 401 + revoked
    with TestClient(app) as tc_legit:
        auth1 = _complete_login(tc_legit, settings, username="alice-1", headers=ua_legit)
        assert tc_legit.get("/welcome", headers=ua_legit).status_code == 200

        with TestClient(app) as tc_attacker:
            tc_attacker.cookies.set(settings.session.cookie_name, auth1["widget_cookie"])
            tc_attacker.cookies.set(settings.user_auth.cookie_name, auth1["user_cookie"])
            assert tc_attacker.get("/welcome", headers=ua_attacker).status_code == 401

        # Original legitimate user session is now revoked
        assert tc_legit.get("/welcome", headers=ua_legit).status_code == 401
        assert tc_legit.get("/auth/session", headers=ua_legit).status_code == 401

    # 2. Stolen user cookies replayed on GET /auth/session with different User-Agent -> 401 + revoked
    with TestClient(app) as tc_legit2:
        auth2 = _complete_login(tc_legit2, settings, username="alice-2", headers=ua_legit)
        assert tc_legit2.get("/auth/session", headers=ua_legit).status_code == 200

        with TestClient(app) as tc_attacker2:
            tc_attacker2.cookies.set(settings.session.cookie_name, auth2["widget_cookie"])
            tc_attacker2.cookies.set(settings.user_auth.cookie_name, auth2["user_cookie"])
            assert tc_attacker2.get("/auth/session", headers=ua_attacker).status_code == 401

        assert tc_legit2.get("/auth/session", headers=ua_legit).status_code == 401
        assert tc_legit2.get("/welcome", headers=ua_legit).status_code == 401

    # 3. Valid hc_user_session paired with a different valid hc_session -> 401 + revoked
    with TestClient(app) as tc_legit3, TestClient(app) as tc_other:
        auth3 = _complete_login(tc_legit3, settings, username="alice-3", headers=ua_legit)
        assert tc_other.post("/captcha/init", headers=ua_legit).status_code == 200
        tc_other.cookies.set(settings.user_auth.cookie_name, auth3["user_cookie"])
        assert tc_other.get("/auth/session", headers=ua_legit).status_code == 401
        assert tc_legit3.get("/auth/session", headers=ua_legit).status_code == 401

    # 4. Stolen admin cookie replayed with different User-Agent -> 401 + admin session revoked
    with TestClient(app) as tc_admin:
        r_admin_login = tc_admin.post(
            "/admin/session",
            json={"pin": TEST_ADMIN_PIN},
            headers=ua_legit,
        )
        assert r_admin_login.status_code == 200
        assert tc_admin.get("/admin/config", headers=ua_legit).status_code == 200
        stolen_admin_cookie = tc_admin.cookies[settings.admin.cookie_name]

        with TestClient(app) as tc_admin_attacker:
            tc_admin_attacker.cookies.set(settings.admin.cookie_name, stolen_admin_cookie)
            assert tc_admin_attacker.get("/admin/config", headers=ua_attacker).status_code == 401

        # Legitimate admin session is now revoked
        assert tc_admin.get("/admin/config", headers=ua_legit).status_code == 401
        assert tc_admin.get("/admin/stats", headers=ua_legit).status_code == 401


def test_user_auth_session_ttl_expiry(settings: Settings, clock: FakeClock) -> None:
    clock.set(50_000.0)
    app = create_app(settings, clock=clock)
    app.state.slider_rng = random.Random(104)

    with TestClient(app) as tc:
        _complete_login(tc, settings, username="ttl-user")
        ttl = settings.user_auth.session_ttl_sec
        assert ttl == 900

        # At ttl - 1 -> still valid
        clock.set(50_000.0 + ttl - 1)
        res_before = tc.get("/auth/session")
        assert res_before.status_code == 200
        assert res_before.json()["expires_in"] == 1
        assert tc.get("/welcome").status_code == 200

        # At exact ttl -> expired (401)
        clock.set(50_000.0 + ttl)
        assert tc.get("/auth/session").status_code == 401
        assert tc.get("/welcome").status_code == 401

        # Also remains expired after ttl + 1
        clock.set(50_000.0 + ttl + 1)
        assert tc.get("/auth/session").status_code == 401


def test_origin_enforcement_blocks_disallowed_origins(settings: Settings, clock: FakeClock) -> None:
    clock.set(60_000.0)
    app = create_app(settings, clock=clock)

    with TestClient(app) as tc:
        # Establish authenticated admin session first to ensure origin middleware blocks before route logic
        assert tc.post("/admin/session", json={"pin": TEST_ADMIN_PIN}).status_code == 200

        disallowed_origins = ("https://evil.example", "null", "https://evil.example:8443")
        targets = (
            ("POST", "/captcha/init", None),
            ("POST", "/submit", {"captcha_token": "dummy"}),
            ("PUT", "/admin/config", {"preset": "Hard"}),
            ("POST", "/captcha/verify", {"challenge_id": "c1", "x": 100, "pow_nonce": "0"}),
            ("POST", "/logout", None),
        )

        for origin in disallowed_origins:
            for method, path, body in targets:
                res = tc.request(method, path, json=body, headers={"Origin": origin})
                assert res.status_code == 403, f"Expected 403 for {method} {path} Origin={origin}, got {res.status_code}"
                assert res.json() == {"reason": "forbidden_origin"}
                _assert_api_headers(res)

        # Allowed CORS origin passes origin middleware
        allowed_res = tc.post(
            "/captcha/init",
            headers={"Origin": "http://localhost:3000"},
        )
        assert allowed_res.status_code == 200


def test_missing_or_tampered_widget_cookie_fails_closed(settings: Settings, clock: FakeClock, caplog) -> None:
    clock.set(70_000.0)
    app = create_app(settings, clock=clock)
    app.state.slider_rng = random.Random(105)

    with caplog.at_level(logging.WARNING, logger="hybrid_captcha"):
        # Missing widget cookie on POST /captcha/verify and POST /submit -> 400 invalid_session
        with TestClient(app) as tc_missing:
            r_verify = tc_missing.post(
                "/captcha/verify",
                json={"challenge_id": "nonexistent", "x": 100, "pow_nonce": "0"},
            )
            assert r_verify.status_code == 400
            assert r_verify.json() == {"reason": "invalid_session"}

        with TestClient(app) as tc_missing2:
            r_submit = tc_missing2.post(
                "/submit",
                json={"captcha_token": "any-token"},
            )
            assert r_submit.status_code == 400
            assert r_submit.json() == {"reason": "invalid_session"}

        # Tampered widget cookie on POST /captcha/verify and POST /submit -> 400 invalid_session + warning log
        with TestClient(app) as tc_tampered:
            assert tc_tampered.post("/captcha/init").status_code == 200
            valid_cookie = tc_tampered.cookies[settings.session.cookie_name]
            sid_part, mac_part = valid_cookie.rsplit(".", 1)
            flipped = ("0" if mac_part[0] != "0" else "1") + mac_part[1:]
            tampered_cookie = f"{sid_part}.{flipped}"

            tc_tampered.cookies.set(settings.session.cookie_name, tampered_cookie)
            r_v_tampered = tc_tampered.post(
                "/captcha/verify",
                json={"challenge_id": "nonexistent", "x": 100, "pow_nonce": "0"},
            )
            assert r_v_tampered.status_code == 400
            assert r_v_tampered.json() == {"reason": "invalid_session"}

            tc_tampered.cookies.set(settings.session.cookie_name, tampered_cookie)
            r_s_tampered = tc_tampered.post(
                "/submit",
                json={"captcha_token": "any-token"},
            )
            assert r_s_tampered.status_code == 400
            assert r_s_tampered.json() == {"reason": "invalid_session"}

    assert "event=tampered_cookie" in caplog.text


def test_security_headers_across_html_api_and_static(settings: Settings, clock: FakeClock) -> None:
    clock.set(80_000.0)
    app = create_app(settings, clock=clock)
    app.state.slider_rng = random.Random(106)

    with TestClient(app) as tc:
        # HTML responses (200 and 401)
        for path, expected_status in (("/", 200), ("/admin", 200), ("/welcome", 401)):
            res = tc.get(path)
            assert res.status_code == expected_status
            _assert_html_headers(res)

        # Static responses (do not set no-store)
        for static_path in ("/static/captcha.js", "/static/css/style.css", "/static/js/client-config.js"):
            res_static = tc.get(static_path)
            assert res_static.status_code == 200
            _assert_base_security_headers(res_static)
            assert "no-store" not in res_static.headers.get("cache-control", "").lower()

        # API responses (200 and 401 and 400)
        res_auth_401 = tc.get("/auth/session")
        assert res_auth_401.status_code == 401
        _assert_api_headers(res_auth_401)

        res_init = tc.post("/captcha/init")
        assert res_init.status_code == 200
        _assert_api_headers(res_init)

        res_submit_400 = tc.post("/submit", json={"captcha_token": "bad-token"})
        assert res_submit_400.status_code == 400
        _assert_api_headers(res_submit_400)

        # Authenticated HTML /welcome (200) and API /auth/session (200)
        _complete_login(tc, settings, username="headers-user")
        res_welcome_200 = tc.get("/welcome")
        assert res_welcome_200.status_code == 200
        _assert_html_headers(res_welcome_200)

        res_auth_200 = tc.get("/auth/session")
        assert res_auth_200.status_code == 200
        _assert_api_headers(res_auth_200)

    # Standalone client HTML & static headers
    client_app = create_client_app(settings, api_url="http://127.0.0.1:8000")
    with TestClient(client_app) as client_tc:
        for path, expected_status in (("/", 200), ("/admin", 200), ("/welcome", 401)):
            res = client_tc.get(path)
            assert res.status_code == expected_status
            _assert_html_headers(res)

        for static_path in ("/static/captcha.js", "/static/css/style.css", "/static/js/client-config.js"):
            res_static = client_tc.get(static_path)
            assert res_static.status_code == 200
            _assert_base_security_headers(res_static)
            assert "no-store" not in res_static.headers.get("cache-control", "").lower()
