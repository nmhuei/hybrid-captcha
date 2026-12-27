"""Tests for configuration presets, D1-D5 defaults, offline docs, and repo hygiene."""

from __future__ import annotations

import logging
import re

from fastapi import Request, Response

from app.config import BASE_DIR, load_settings


def test_presets():
    assert [p.tolerance for p in load_settings().presets.values()] == [8, 5, 3]


def test_all_13_preset_lines_match_spec():
    s = load_settings(load_env=False, admin_pin="test-pin")
    assert list(s.presets.keys()) == ["Easy", "Medium", "Hard"]

    expected = {
        "Easy": {
            "image_width": 360,
            "image_height": 200,
            "puzzle_size": 64,
            "noise_percent": 0.0,
            "blur_radius": 0.0,
            "decoy_count": 0,
            "tolerance": 8,
            "challenge_ttl_sec": 120,
            "max_attempts": 5,
            "pow_k_base": 6,
            "pow_k_max": 9,
            "init_limit_per_min": 15,
            "cooldown_sec": 60,
            "token_ttl_sec": 300,
        },
        "Medium": {
            "image_width": 360,
            "image_height": 200,
            "puzzle_size": 54,
            "noise_percent": 3.0,
            "blur_radius": 0.5,
            "decoy_count": 1,
            "tolerance": 5,
            "challenge_ttl_sec": 90,
            "max_attempts": 3,
            "pow_k_base": 7,
            "pow_k_max": 10,
            "init_limit_per_min": 10,
            "cooldown_sec": 120,
            "token_ttl_sec": 300,
        },
        "Hard": {
            "image_width": 360,
            "image_height": 200,
            "puzzle_size": 44,
            "noise_percent": 6.0,
            "blur_radius": 1.0,
            "decoy_count": 2,
            "tolerance": 3,
            "challenge_ttl_sec": 60,
            "max_attempts": 2,
            "pow_k_base": 8,
            "pow_k_max": 11,
            "init_limit_per_min": 6,
            "cooldown_sec": 240,
            "token_ttl_sec": 180,
        },
    }

    for name, attrs in expected.items():
        preset = s.presets[name]
        for field_name, value in attrs.items():
            assert getattr(preset, field_name) == value, f"{name}.{field_name}"


def test_d1_to_d5_qc_and_retention_config(settings):
    assert settings.supported_modes == ("Easy", "Medium", "Hard", "Adaptive")
    assert settings.pow.mem_kb == 1024
    assert settings.pow.time_cost == 1
    assert settings.pow.parallelism == 1
    assert settings.pow.hash_len == 32
    assert settings.pow.salt_bytes == 16

    assert settings.adaptive.rate_window_sec == 60
    assert settings.adaptive.fail_streak_reset_sec == 300
    assert settings.adaptive.cooldown_history_window_sec == 1800
    assert settings.adaptive.tier_lower_bounds == {"Easy": 0, "Medium": 30, "Hard": 70}
    assert settings.adaptive.pow_score_step == 10

    assert settings.qc.max_retries == 3
    assert settings.retention.challenge_retention_sec == 600
    assert settings.retention.token_retention_sec == 600
    assert settings.retention.event_retention_sec == 7 * 86400

    assert settings.admin.session_ttl_sec == 1800
    assert settings.admin.max_failed_attempts == 5
    assert settings.admin.lockout_sec == 300
    assert settings.admin.cookie_name != settings.session.cookie_name

    assert settings.user_auth.cookie_name == "hc_user_session"
    assert settings.user_auth.session_ttl_sec == 900
    assert settings.user_auth.cookie_name not in (settings.session.cookie_name, settings.admin.cookie_name)


def test_offline_docs_and_openapi(client):
    docs_res = client.get("/docs")
    assert docs_res.status_code == 200
    html = docs_res.text
    assert "/static/vendor/swagger-ui-bundle.js" in html
    assert "/static/vendor/swagger-ui.css" in html
    assert not re.search(r"https?://", html)

    js_res = client.get("/static/vendor/swagger-ui-bundle.js")
    assert js_res.status_code == 200
    assert len(js_res.content) > 10_000

    css_res = client.get("/static/vendor/swagger-ui.css")
    assert css_res.status_code == 200
    assert len(css_res.content) > 1_000

    openapi_res = client.get("/openapi.json")
    assert openapi_res.status_code == 200
    assert "openapi" in openapi_res.json()


def test_fake_clock(clock):
    clock.set(1000)
    assert clock() == 1000.0
    clock.advance(25)
    assert clock.now() == 1025.0


def test_gitignore_and_env_example():
    gitignore = (BASE_DIR / ".gitignore").read_text(encoding="utf-8")
    lines = {line.strip() for line in gitignore.splitlines() if line.strip() and not line.startswith("#")}
    for required in (".venv/", ".env", "*.db*", "__pycache__/", ".pytest_cache/", "data/"):
        assert required in lines

    env_example = (BASE_DIR / ".env.example").read_text(encoding="utf-8")
    assert "ADMIN_PIN=" in env_example
    assert "SESSION_SECRET=" in env_example


def test_custom_config_toml_overrides_all_sections_and_create_app(tmp_path):
    from fastapi.testclient import TestClient

    from app.main import create_app

    custom_toml = tmp_path / "custom_config.toml"
    custom_toml.write_text(
        """
[app]
default_mode = "Adaptive"
supported_modes = ["Easy", "Medium", "Hard", "Adaptive"]
db_path = "custom_test.db"
dataset_dir = "dataset"
static_dir = "app/static"

[presets.Easy]
image_width = 360
image_height = 200
puzzle_size = 60
noise_percent = 1.5
blur_radius = 0.2
decoy_count = 0
tolerance = 11
challenge_ttl_sec = 150
max_attempts = 6
pow_k_base = 5
pow_k_max = 8
init_limit_per_min = 20
cooldown_sec = 45
token_ttl_sec = 320

[presets.Medium]
image_width = 360
image_height = 200
puzzle_size = 50
noise_percent = 4.0
blur_radius = 0.6
decoy_count = 1
tolerance = 6
challenge_ttl_sec = 100
max_attempts = 4
pow_k_base = 7
pow_k_max = 10
init_limit_per_min = 12
cooldown_sec = 90
token_ttl_sec = 250

[presets.Hard]
image_width = 360
image_height = 200
puzzle_size = 40
noise_percent = 7.0
blur_radius = 1.2
decoy_count = 2
tolerance = 2
challenge_ttl_sec = 50
max_attempts = 2
pow_k_base = 8
pow_k_max = 12
init_limit_per_min = 5
cooldown_sec = 300
token_ttl_sec = 160

[pow]
mem_kb = 2048
time_cost = 2
parallelism = 1
hash_len = 32
salt_bytes = 16

[adaptive]
rate_window_sec = 90
fail_streak_reset_sec = 400
cooldown_history_window_sec = 1200
init_freq_brackets = [[2, 0], [5, 15], [8, 30]]
init_freq_max_score = 45
fail_streak_brackets = [[0, 0], [2, 12], [4, 24]]
fail_streak_max_score = 35
cooldown_brackets = [[0, 0], [1, 10]]
cooldown_max_score = 20
pow_score_step = 15

[adaptive.tier_lower_bounds]
Easy = 0
Medium = 25
Hard = 65

[qc]
max_retries = 4
min_image_std = 14.0
min_edge_energy = 9.0
min_target_contrast = 6.0
border_margin_px = 10
min_target_x_offset_px = 70
min_decoy_separation_px = 12
max_ambiguity_similarity = 0.90

[retention]
challenge_retention_sec = 900
token_retention_sec = 720
rate_history_window_sec = 90
cooldown_history_window_sec = 1200
event_retention_sec = 86400
cleanup_interval_sec = 30

[session]
cookie_name = "hc_custom_sess"

[admin]
session_ttl_sec = 900
max_failed_attempts = 3
lockout_sec = 180
cookie_name = "hc_custom_admin"
""".strip(),
        encoding="utf-8",
    )

    loaded = load_settings(
        config_file=custom_toml,
        load_env=False,
        db_path=tmp_path / "app.db",
        admin_pin="custom-pin",
        session_secret="s-widget",
        admin_session_secret="s-admin",
    )
    assert loaded.default_mode == "Adaptive"
    assert loaded.presets["Easy"].tolerance == 11
    assert loaded.presets["Easy"].puzzle_size == 60
    assert loaded.presets["Hard"].pow_k_max == 12
    assert loaded.pow.mem_kb == 2048
    assert loaded.pow.time_cost == 2
    assert loaded.adaptive.rate_window_sec == 90
    assert loaded.adaptive.tier_lower_bounds["Medium"] == 25
    assert loaded.adaptive.pow_score_step == 15
    assert loaded.qc.max_retries == 4
    assert loaded.qc.min_image_std == 14.0
    assert loaded.retention.challenge_retention_sec == 900
    assert loaded.retention.cleanup_interval_sec == 30
    assert loaded.session.cookie_name == "hc_custom_sess"
    assert loaded.user_auth.cookie_name == "hc_user_session"
    assert loaded.user_auth.session_ttl_sec == 900
    assert loaded.admin.cookie_name == "hc_custom_admin"
    assert loaded.admin.session_ttl_sec == 900
    assert loaded.admin.max_failed_attempts == 3
    assert loaded.admin.lockout_sec == 180

    # Verify create_app wires the custom settings (cookies + default mode)
    application = create_app(loaded)
    assert application.state.settings.presets["Easy"].tolerance == 11
    with TestClient(application) as tc:
        res = tc.get("/docs")
        assert res.status_code == 200
        assert "hc_custom_sess" in res.cookies


def test_config_toml_contains_no_secrets():
    import tomllib

    toml_text = (BASE_DIR / "config.toml").read_text(encoding="utf-8")
    data = tomllib.loads(toml_text)
    assert "pin" not in data.get("admin", {})
    assert "session_secret" not in data.get("admin", {})
    assert "session_secret" not in data.get("session", {})
    assert "session_secret" not in data.get("user_auth", {})

    non_comment = "\n".join(
        line for line in toml_text.splitlines() if not line.lstrip().startswith("#")
    )
    for secret_key in ("ADMIN_PIN", "SESSION_SECRET", "ADMIN_SESSION_SECRET", "pin =", "session_secret"):
        assert secret_key not in non_comment


def test_user_auth_toml_override(tmp_path):
    custom_toml = tmp_path / "user_auth.toml"
    base_toml = (BASE_DIR / "config.toml").read_text(encoding="utf-8")
    custom_toml.write_text(
        base_toml.replace('cookie_name = "hc_user_session"', 'cookie_name = "hc_custom_user"').replace(
            "session_ttl_sec = 900", "session_ttl_sec = 450"
        ),
        encoding="utf-8",
    )
    loaded = load_settings(config_file=custom_toml, load_env=False, db_path=tmp_path / "app.db")
    assert loaded.user_auth.cookie_name == "hc_custom_user"
    assert loaded.user_auth.session_ttl_sec == 450


def test_security_utilities_and_headers():
    from app.security import (
        AuthSession,
        UserAuthState,
        apply_security_headers,
        compute_context_hash,
        derive_purpose_secret,
        is_allowed_origin,
    )

    s1 = derive_purpose_secret("master-secret", "user_auth")
    s2 = derive_purpose_secret("master-secret", "widget_session")
    assert s1 != s2
    assert len(s1) == 64

    ctx_a = compute_context_hash("  TestAgent/1.0  ")
    ctx_b = compute_context_hash("TestAgent/1.0")
    ctx_empty = compute_context_hash(None)
    assert ctx_a == ctx_b
    assert ctx_a != ctx_empty
    assert len(ctx_a) == 64

    state = UserAuthState()
    sid_old = state.issue("w1", "alice", ctx_a, now=100.0, ttl_sec=60)
    sid_exp = state.issue("w2", "bob", ctx_a, now=100.0, ttl_sec=10)
    # Re-issuing for w1 revokes sid_old and purges expired sid_exp at now=110.0
    sid_new = state.issue("w1", "alice", ctx_a, now=110.0, ttl_sec=60)
    assert sid_old not in state.sessions
    assert sid_exp not in state.sessions
    assert sid_new in state.sessions

    verified = state.verify(sid_new, "w1", ctx_a, now=169.0)
    assert isinstance(verified, AuthSession)
    assert verified.username == "alice"

    # Mismatch on widget_session_id fails closed and deletes entry
    assert state.verify(sid_new, "w-wrong", ctx_a, now=120.0) is None
    assert sid_new not in state.sessions

    # Mismatch on context_hash fails closed and deletes entry
    sid_ctx = state.issue("w1", "alice", ctx_a, now=200.0, ttl_sec=60)
    assert state.verify(sid_ctx, "w1", ctx_empty, now=210.0) is None
    assert sid_ctx not in state.sessions

    # Expiry at now >= expires_at deletes entry
    sid_ttl = state.issue("w1", "alice", ctx_a, now=300.0, ttl_sec=30)
    assert state.verify(sid_ttl, "w1", ctx_a, now=330.0) is None
    assert sid_ttl not in state.sessions

    # Revoke
    sid_rev = state.issue("w1", "alice", ctx_a, now=400.0, ttl_sec=30)
    assert state.revoke(sid_rev) is True
    assert state.revoke(sid_rev) is False

    # Origin validation
    allow_origins = ("http://localhost:3000", "http://127.0.0.1:3000")
    allow_regex = r"^https?://([a-zA-Z0-9.-]+|localhost|\d+\.\d+\.\d+\.\d+):3000$"
    assert not is_allowed_origin("", "localhost:8000", allow_origins, allow_regex)
    assert not is_allowed_origin("null", "localhost:8000", allow_origins, allow_regex)
    assert is_allowed_origin("http://localhost:8000", "localhost:8000", (), "")
    assert is_allowed_origin("https://localhost:8000", "localhost:8000", (), "")
    assert not is_allowed_origin("ftp://localhost:8000", "localhost:8000", (), "")
    assert is_allowed_origin("http://localhost:3000", "localhost:8000", allow_origins, "")
    assert is_allowed_origin("http://192.168.1.50:3000", "localhost:8000", (), allow_regex)
    assert not is_allowed_origin("https://evil.example", "localhost:8000", allow_origins, allow_regex)

    # Security headers
    html_res = Response()
    apply_security_headers(html_res, no_store=True, csp_mode="html")
    assert html_res.headers["X-Content-Type-Options"] == "nosniff"
    assert html_res.headers["X-Frame-Options"] == "DENY"
    assert html_res.headers["Referrer-Policy"] == "no-referrer"
    assert html_res.headers["Permissions-Policy"] == "camera=(), microphone=(), geolocation=()"
    assert html_res.headers["Cache-Control"] == "no-store, no-cache, must-revalidate"
    assert html_res.headers["Pragma"] == "no-cache"
    html_csp = html_res.headers["Content-Security-Policy"]
    for token in (
        "'self'",
        "'unsafe-inline'",
        "'wasm-unsafe-eval'",
        "img-src 'self' data: blob:",
        "worker-src 'self' blob:",
        "connect-src 'self' http: https:",
        "frame-ancestors 'none'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
    ):
        assert token in html_csp

    api_res = Response()
    apply_security_headers(api_res, no_store=False, csp_mode="api")
    assert api_res.headers["Content-Security-Policy"] == "default-src 'none'; frame-ancestors 'none'"
    assert "Cache-Control" not in api_res.headers

    static_res = Response()
    apply_security_headers(static_res, no_store=False, csp_mode="static")
    assert static_res.headers["X-Content-Type-Options"] == "nosniff"
    assert "Content-Security-Policy" not in static_res.headers


def test_middleware_session_cookie_state_flags_and_tamper_logging(app, client, settings, caplog):
    from app.middleware import session_id, sign_session_id

    @app.get("/__test_cookie_state")
    def read_cookie_state(request: Request):
        return {
            "session_id": session_id(request),
            "had_valid": request.state.had_valid_session_cookie,
            "tampered": request.state.tampered_session_cookie,
        }

    # 1. Missing cookie
    r1 = client.get("/__test_cookie_state")
    assert r1.status_code == 200
    assert r1.json()["had_valid"] is False
    assert r1.json()["tampered"] is False

    # 2. Valid cookie
    r2 = client.get("/__test_cookie_state")
    assert r2.status_code == 200
    assert r2.json()["had_valid"] is True
    assert r2.json()["tampered"] is False

    # 3. Tampered cookie
    bad_cookie = sign_session_id(r2.json()["session_id"], "wrong-secret")
    client.cookies.set(settings.session.cookie_name, bad_cookie)
    with caplog.at_level(logging.WARNING, logger="hybrid_captcha"):
        r3 = client.get("/__test_cookie_state")
    assert r3.status_code == 200
    assert r3.json()["had_valid"] is False
    assert r3.json()["tampered"] is True
    assert any("event=tampered_cookie" in rec.getMessage() for rec in caplog.records)
