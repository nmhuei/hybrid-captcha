"""Tests for Admin authentication, mode selection, stats, and restart persistence (T08, D3, D5)."""

from __future__ import annotations

import random

import pytest
from fastapi.testclient import TestClient

from app.database import connect, transaction
from app.main import create_app
from tests.conftest import TEST_ADMIN_PIN


def _make_admin_app(settings, clock):
    application = create_app(settings, clock=clock)
    application.state.slider_rng = random.Random(42)
    return application


@pytest.fixture
def admin(settings, clock):
    """Authenticated TestClient for /admin endpoints using isolated test PIN."""
    application = _make_admin_app(settings, clock)
    with TestClient(application) as tc:
        res = tc.post("/admin/session", json={"pin": TEST_ADMIN_PIN})
        assert res.status_code == 200
        assert res.json() == {"ok": True}
        yield tc


def test_admin_scope(admin):
    assert admin.put("/admin/config", json={"preset": "Adaptive"}).status_code == 200
    assert admin.put("/admin/config", json={"preset": "Hard", "noise": 0}).status_code == 422


def test_admin_page_and_auth_boundaries(settings, clock):
    application = _make_admin_app(settings, clock)
    with TestClient(application) as tc:
        # GET /admin renders login shell even without session
        page = tc.get("/admin")
        assert page.status_code == 200
        assert "Admin" in page.text
        assert "admin-login-form" in page.text
        assert TEST_ADMIN_PIN not in page.text

        # Unauthenticated admin API calls -> 401
        assert tc.get("/admin/config").status_code == 401
        assert tc.put("/admin/config", json={"preset": "Hard"}).status_code == 401
        assert tc.get("/admin/stats").status_code == 401

        # Extra field on login -> 422
        assert tc.post("/admin/session", json={"pin": TEST_ADMIN_PIN, "extra": 1}).status_code == 422


def test_admin_pin_lockout_4_5_6_and_299_300_301(settings, clock):
    application = _make_admin_app(settings, clock)
    clock.set(1000)

    with TestClient(application) as tc:
        # 4 wrong attempts -> all 401
        for i in range(4):
            r = tc.post("/admin/session", json={"pin": f"wrong-{i}"})
            assert r.status_code == 401
            assert r.json() == {"reason": "invalid_pin"}

        # 5th wrong attempt -> triggers 300s lockout (429, retry_after=300)
        r5 = tc.post("/admin/session", json={"pin": "wrong-4"})
        assert r5.status_code == 429
        assert r5.json() == {"reason": "admin_locked_out", "retry_after": 300}

        # 6th attempt even with CORRECT PIN during lockout -> 429, lockout NOT extended
        clock.set(1001)
        r6 = tc.post("/admin/session", json={"pin": TEST_ADMIN_PIN})
        assert r6.status_code == 429
        assert r6.json() == {"reason": "admin_locked_out", "retry_after": 299}

        # At 299s elapsed (t=1299) -> still locked (retry_after=1)
        clock.set(1299)
        r299 = tc.post("/admin/session", json={"pin": TEST_ADMIN_PIN})
        assert r299.status_code == 429
        assert r299.json() == {"reason": "admin_locked_out", "retry_after": 1}

        # At 300s elapsed (t=1300) -> lockout lifted; valid PIN succeeds
        clock.set(1300)
        r300 = tc.post("/admin/session", json={"pin": TEST_ADMIN_PIN})
        assert r300.status_code == 200
        assert r300.json() == {"ok": True}

        # Also check 301s boundary on a fresh lockout
        assert tc.delete("/admin/session").status_code == 200
        clock.set(2000)
        for _ in range(5):
            tc.post("/admin/session", json={"pin": "bad"})
        clock.set(2301)
        r301 = tc.post("/admin/session", json={"pin": TEST_ADMIN_PIN})
        assert r301.status_code == 200


def test_admin_session_ttl_1799_1800_1801_and_logout(settings, clock):
    application = _make_admin_app(settings, clock)
    clock.set(10_000)

    with TestClient(application) as tc:
        r_login = tc.post("/admin/session", json={"pin": TEST_ADMIN_PIN})
        assert r_login.status_code == 200
        assert "httponly" in r_login.headers.get("set-cookie", "").lower()
        saved_cookie = tc.cookies[settings.admin.cookie_name]

        # 1799s -> still valid
        clock.set(11_799)
        assert tc.get("/admin/config").status_code == 200

        # 1800s -> expired
        clock.set(11_800)
        assert tc.get("/admin/config").status_code == 401

        # Fresh login and check 1801s -> expired
        clock.set(20_000)
        assert tc.post("/admin/session", json={"pin": TEST_ADMIN_PIN}).status_code == 200
        clock.set(21_801)
        assert tc.get("/admin/stats").status_code == 401

        # Logout invalidates server-side session even if cookie is replayed
        clock.set(30_000)
        assert tc.post("/admin/session", json={"pin": TEST_ADMIN_PIN}).status_code == 200
        active_cookie = tc.cookies[settings.admin.cookie_name]
        assert active_cookie != saved_cookie
        assert tc.delete("/admin/session").json() == {"ok": True}
        assert tc.get("/admin/config").status_code == 401
        tc.cookies.set(settings.admin.cookie_name, active_cookie)
        assert tc.get("/admin/config").status_code == 401


def test_admin_stats_empty_and_populated_and_mode_switch_mid_challenge(settings, clock):
    application = _make_admin_app(settings, clock)
    clock.set(50_000)

    with TestClient(application) as tc:
        assert tc.post("/admin/session", json={"pin": TEST_ADMIN_PIN}).status_code == 200

        # Empty stats
        empty = tc.get("/admin/stats").json()
        assert empty["total_init"] == 0
        assert empty["verify_passed"] == 0
        assert empty["verify_failed"] == 0
        assert empty["pass_rate"] is None
        assert empty["rate_limited"] == 0
        assert empty["avg_pow_ms"] is None
        assert empty["avg_total_ms"] is None
        assert empty["recent_events"] == []

        # Create a challenge in Easy (tolerance=8)
        r_init = tc.post("/captcha/init")
        assert r_init.status_code == 200
        ch_id = r_init.json()["challenge_id"]

        # Switch admin mode to Hard while ch_id is still pending
        r_put = tc.put("/admin/config", json={"preset": "Hard"})
        assert r_put.status_code == 200
        assert r_put.json()["preset"] == "Hard"

        # Existing challenge retains its issuance snapshot (Easy, tolerance=8), new init uses Hard (tolerance=3)
        conn = connect(settings.db_path)
        try:
            row_old = conn.execute("SELECT preset, tolerance FROM challenges WHERE id = ?", (ch_id,)).fetchone()
            assert row_old["preset"] == "Easy"
            assert row_old["tolerance"] == 8

            with transaction(conn):
                conn.execute(
                    "INSERT INTO events (id, event_type, success, pow_ms, total_ms, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    ("ev-v1", "verify", 1, 120.0, 150.0, 50_001.0),
                )
                conn.execute(
                    "INSERT INTO events (id, event_type, success, pow_ms, total_ms, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    ("ev-v2", "verify", 0, 80.0, 110.0, 50_002.0),
                )
                conn.execute(
                    "INSERT INTO events (id, event_type, success, pow_ms, total_ms, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    ("ev-rl", "rate_limit", 0, None, 2.0, 50_003.0),
                )
        finally:
            conn.close()

        r_init2 = tc.post("/captcha/init")
        assert r_init2.status_code == 200
        conn = connect(settings.db_path)
        try:
            row_new = conn.execute(
                "SELECT preset, tolerance FROM challenges WHERE id = ?",
                (r_init2.json()["challenge_id"],),
            ).fetchone()
            assert row_new["preset"] == "Hard"
            assert row_new["tolerance"] == 3
        finally:
            conn.close()

        stats = tc.get("/admin/stats").json()
        assert stats["total_init"] == 2
        assert stats["verify_passed"] == 1
        assert stats["verify_failed"] == 1
        assert stats["pass_rate"] == 0.5
        assert stats["rate_limited"] == 1
        assert stats["avg_pow_ms"] == pytest.approx(100.0)
        assert stats["avg_total_ms"] is not None
        assert len(stats["recent_events"]) == 5


def test_admin_config_persists_across_restart_while_session_resets(settings, clock):
    app1 = _make_admin_app(settings, clock)
    clock.set(60_000)

    with TestClient(app1) as tc1:
        assert tc1.post("/admin/session", json={"pin": TEST_ADMIN_PIN}).status_code == 200
        assert tc1.put("/admin/config", json={"preset": "Medium"}).status_code == 200
        old_cookie = tc1.cookies[settings.admin.cookie_name]

    # Simulate server restart via fresh create_app(settings)
    app2 = _make_admin_app(settings, clock)
    with TestClient(app2) as tc2:
        # In-memory admin session is cleared on restart -> old cookie rejected (D5)
        tc2.cookies.set(settings.admin.cookie_name, old_cookie)
        assert tc2.get("/admin/config").status_code == 401

        # Re-authenticate -> persisted SQLite mode is still Medium
        assert tc2.post("/admin/session", json={"pin": TEST_ADMIN_PIN}).status_code == 200
        cfg = tc2.get("/admin/config").json()
        assert cfg["preset"] == "Medium"
        assert cfg["supported_presets"] == ["Easy", "Medium", "Hard", "Adaptive"]


def test_server_logs_emit_events_without_leaking_secrets(settings, clock, caplog):
    import logging

    application = _make_admin_app(settings, clock)
    with caplog.at_level(logging.INFO, logger="hybrid_captcha"):
        with TestClient(application) as tc:
            tc.post("/admin/session", json={"pin": "wrong-pin"})
            tc.post("/admin/session", json={"pin": TEST_ADMIN_PIN})
            tc.put("/admin/config", json={"preset": "Hard"})
            r_init = tc.post("/captcha/init")
            assert r_init.status_code == 200
            tc.delete("/admin/session")

    log_text = caplog.text
    assert "event=admin_login_failed" in log_text
    assert "event=admin_login_ok" in log_text
    assert "event=admin_config_updated preset=Hard" in log_text
    assert "event=init" in log_text
    assert "event=admin_logout" in log_text
    assert TEST_ADMIN_PIN not in log_text
    assert "wrong-pin" not in log_text


def test_compact_console_formatter_renders_short_aligned_lines():
    import logging
    from app.routers import CompactConsoleFormatter

    fmt = CompactConsoleFormatter(use_color=False)
    samples = [
        "event=init session=RE5EJytL challenge=8ee8786b preset=Easy pow_k=6 status=pending total_ms=39.49",
        "event=verify session=RE5EJytL challenge=8ee8786b status=200 verified=True reason=ok attempts_left=None",
        "event=verify session=RE5EJytL challenge=8ee8786b status=200 verified=False reason=retry_slider attempts_left=4",
        "event=submit session=RE5EJytL accepted=True total_ms=2.79",
        "event=rate_limit session=RE5EJytL mode=Medium retry_after=120 total_ms=0.80",
        "event=admin_config_updated preset=Hard",
    ]
    for msg in samples:
        record = logging.LogRecord("hybrid_captcha", logging.INFO, "", 0, msg, (), None)
        line = fmt.format(record)
        assert line.startswith("INFO:     ")
        assert len(line) <= 76, f"Line too wide ({len(line)}): {line}"
        assert "\n" not in line
