"""Tests for configuration presets, D1-D5 defaults, offline docs, and repo hygiene."""

from __future__ import annotations

import re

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
