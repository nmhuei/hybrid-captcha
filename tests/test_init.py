"""Tests for adaptive scoring, tiering, PoW difficulty scaling, rate limiting, and POST /captcha/init."""

from __future__ import annotations

import json
import random

from PIL import Image

from app.database import connect, transaction
from app.engines.adaptive import adaptive_pow_k, resolve_difficulty, score, tier
from app.engines.ratelimit import reserve
from app.main import create_app


def test_transition():
    assert [tier(i) for i in (0, 29, 30, 69, 70, 100)] == [
        "Easy",
        "Easy",
        "Medium",
        "Medium",
        "Hard",
        "Hard",
    ]
    assert score(7, 0, 0) == 30


def test_d1_scoring_brackets_and_d2_k_scaling(settings):
    # Signal 1: init frequency (0-3->0, 4-6->10, 7-9->30, >=10->40)
    assert [score(n, 0, 0) for n in (0, 3, 4, 6, 7, 9, 10, 15)] == [
        0,
        0,
        10,
        10,
        30,
        30,
        40,
        40,
    ]
    # Signal 2: fail streak (0->0, 1-2->10, 3-4->20, >=5->35)
    assert [score(0, f, 0) for f in (0, 1, 2, 3, 4, 5, 8)] == [0, 10, 10, 20, 20, 35, 35]
    # Signal 3: cooldown starts in 30m (0->0, 1->10, 2->15, >=3->25)
    assert [score(0, 0, c) for c in (0, 1, 2, 3, 5)] == [0, 10, 15, 25, 25]
    # Max combined score = 100
    assert score(10, 5, 3) == 100

    # Fixed modes always use k_base regardless of risk score
    for mode in ("Easy", "Medium", "Hard"):
        preset, k = resolve_difficulty(mode, 100, settings)
        assert preset.name == mode
        assert k == preset.pow_k_base

    # Adaptive mode scales k within [k_base, k_max] by floor((score - lower_bound) / 10)
    expected_adaptive = {
        0: ("Easy", 6),
        10: ("Easy", 7),
        20: ("Easy", 8),
        29: ("Easy", 8),
        30: ("Medium", 7),
        40: ("Medium", 8),
        50: ("Medium", 9),
        69: ("Medium", 10),
        70: ("Hard", 8),
        80: ("Hard", 9),
        90: ("Hard", 10),
        100: ("Hard", 11),
    }
    for risk_score, (exp_tier, exp_k) in expected_adaptive.items():
        preset, k = resolve_difficulty("Adaptive", risk_score, settings)
        assert preset.name == exp_tier
        assert k == exp_k
        assert adaptive_pow_k(preset, risk_score, settings.adaptive) == exp_k


def test_d2_worked_examples(db, clock, settings):
    # Example 1: 7 inits, 0 fails, 0 cooldowns -> 30 pts, Medium, 3 remaining before request (2 after)
    sid1 = "sess-ex1"
    clock.set(1000.0)
    for i in range(7):
        d = reserve(db, sid1, 1000.0 + i, "Adaptive", settings)
        assert d.allowed is True
    d8 = reserve(db, sid1, 1007.0, "Adaptive", settings)
    assert d8.allowed is True
    assert d8.risk_score == 30
    assert d8.preset.name == "Medium"
    assert d8.pow_difficulty == 7
    assert d8.remaining_quota == 2

    # Example 2: 10 inits, 0 fails, 0 cooldowns -> 40 pts, Medium, 429 rejected
    sid2 = "sess-ex2"
    for i in range(10):
        assert reserve(db, sid2, 1000.0 + i, "Adaptive", settings).allowed is True
    d_rej = reserve(db, sid2, 1010.0, "Adaptive", settings)
    assert d_rej.allowed is False
    assert d_rej.risk_score == 40
    assert d_rej.preset.name == "Medium"
    assert d_rej.retry_after == 120

    # Example 3: 4 inits, 5 fails, 3 ended cooldowns -> 70 pts, Hard, still 2 quota left before request
    sid3 = "sess-ex3"
    with transaction(db):
        db.execute(
            """
            INSERT INTO rate_limit_state (
                session_id, init_timestamps, fail_streak, last_failure_at,
                cooldown_until, cooldown_timestamps, adaptive_score
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sid3,
                json.dumps([1000.0, 1001.0, 1002.0, 1003.0]),
                5,
                1003.0,
                1004.0,
                json.dumps([900.0, 950.0, 980.0]),
                0,
            ),
        )
    d_hard = reserve(db, sid3, 1005.0, "Adaptive", settings)
    assert d_hard.allowed is True
    assert d_hard.risk_score == 70
    assert d_hard.preset.name == "Hard"
    assert d_hard.pow_difficulty == 8
    assert d_hard.remaining_quota == 1


def test_rf2_mode_switch_preserves_history_and_cooldown_not_extended(db, clock, settings):
    sid = "sess-rf2"
    # Seconds 0..9: 10 Easy challenges accepted
    for t in range(10):
        clock.set(t)
        dec = reserve(db, sid, clock(), "Easy", settings)
        assert dec.allowed is True
        assert dec.preset.name == "Easy"

    # Switch mode to Medium (limit=10/min, cooldown=120s).
    # At second 10: hits Medium limit -> 429 with retry_after=120
    clock.set(10)
    d10 = reserve(db, sid, clock(), "Medium", settings)
    assert d10.allowed is False
    assert d10.preset.name == "Medium"
    assert d10.retry_after == 120

    # At second 11: still in cooldown -> retry_after=119, cooldown_until NOT extended
    clock.set(11)
    d11 = reserve(db, sid, clock(), "Medium", settings)
    assert d11.allowed is False
    assert d11.retry_after == 119

    # Verify 429 hits were NOT counted as accepted inits and cooldown recorded only once
    row = db.execute("SELECT * FROM rate_limit_state WHERE session_id = ?", (sid,)).fetchone()
    assert len(json.loads(row["init_timestamps"])) == 10
    assert len(json.loads(row["cooldown_timestamps"])) == 1
    assert row["cooldown_until"] == 130.0

    # Fractional second near end of cooldown rounds up via ceil
    clock.set(129.1)
    d_ceil = reserve(db, sid, clock(), "Medium", settings)
    assert d_ceil.allowed is False
    assert d_ceil.retry_after == 1
    row_after = db.execute("SELECT * FROM rate_limit_state WHERE session_id = ?", (sid,)).fetchone()
    assert len(json.loads(row_after["cooldown_timestamps"])) == 1
    assert row_after["cooldown_until"] == 130.0

    # At second 130: cooldown ended, 0..9 fell outside 60s window -> allowed again
    clock.set(130)
    d130 = reserve(db, sid, clock(), "Medium", settings)
    assert d130.allowed is True
    assert d130.remaining_quota == 9


def test_fail_streak_and_cooldown_window_expiration(db, settings):
    sid = "sess-decay"
    with transaction(db):
        db.execute(
            """
            INSERT INTO rate_limit_state (
                session_id, init_timestamps, fail_streak, last_failure_at,
                cooldown_until, cooldown_timestamps, adaptive_score
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (sid, "[]", 5, 100.0, None, json.dumps([100.0]), 0),
        )

    # At 399 (299s since failure, 299s since cooldown): fail_streak(35) + cooldown(10) = 45 -> Medium
    d_before = reserve(db, sid, 399.0, "Adaptive", settings)
    assert d_before.risk_score == 45
    assert d_before.preset.name == "Medium"

    # At 400 (300s since failure): fail_streak resets to 0; cooldown still inside 1800s -> 10 -> Easy
    d_reset = reserve(db, sid, 400.0, "Adaptive", settings)
    assert d_reset.risk_score == 10
    assert d_reset.preset.name == "Easy"

    # At 1900 (1800s since cooldown at 100 -> outside (1900-1800, 1900]): cooldown pruned -> 0
    d_pruned = reserve(db, sid, 1900.0, "Adaptive", settings)
    assert d_pruned.risk_score == 0


def test_d4_reserve_revokes_prior_artifacts_even_on_429(db, settings):
    sid = "sess-revoke"
    with transaction(db):
        db.execute(
            """
            INSERT INTO challenges (
                id, session_id, preset, target_x, tolerance,
                pow_salt, pow_difficulty, pow_mem_kb,
                attempts, max_attempts, token_ttl_sec,
                status, expires_at, created_at, closed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("ch-old-1", sid, "Hard", 100.0, 3, "00" * 16, 8, 1024, 0, 2, 180, "pending", 500.0, 10.0, None),
        )
        db.execute(
            """
            INSERT INTO tokens (token, session_id, challenge_id, status, expires_at, created_at, closed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            ("tk-old-1", sid, "ch-done-1", "active", 500.0, 10.0, None),
        )

    # First reserve succeeds and revokes prior pending challenge & active token
    d1 = reserve(db, sid, 20.0, "Hard", settings)
    assert d1.allowed is True
    assert d1.revoked_challenges == 1
    assert d1.revoked_tokens == 1
    assert db.execute("SELECT status, closed_at FROM challenges WHERE id='ch-old-1'").fetchone()["status"] == "invalidated"
    assert db.execute("SELECT status, closed_at FROM tokens WHERE token='tk-old-1'").fetchone()["status"] == "revoked"

    # Exhaust remaining 5 Hard quota slots
    for i in range(5):
        assert reserve(db, sid, 21.0 + i, "Hard", settings).allowed is True

    # Seed another active challenge & token, then trigger 429
    with transaction(db):
        db.execute(
            """
            INSERT INTO challenges (
                id, session_id, preset, target_x, tolerance,
                pow_salt, pow_difficulty, pow_mem_kb,
                attempts, max_attempts, token_ttl_sec,
                status, expires_at, created_at, closed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("ch-old-2", sid, "Hard", 100.0, 3, "00" * 16, 8, 1024, 0, 2, 180, "pending", 500.0, 25.0, None),
        )
        db.execute(
            """
            INSERT INTO tokens (token, session_id, challenge_id, status, expires_at, created_at, closed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            ("tk-old-2", sid, "ch-done-2", "active", 500.0, 25.0, None),
        )

    d_429 = reserve(db, sid, 30.0, "Hard", settings)
    assert d_429.allowed is False
    assert d_429.retry_after == 240
    assert d_429.revoked_challenges == 1
    assert d_429.revoked_tokens == 1
    assert db.execute("SELECT status, closed_at FROM challenges WHERE id='ch-old-2'").fetchone()["status"] == "invalidated"
    assert db.execute("SELECT status, closed_at FROM tokens WHERE token='tk-old-2'").fetchone()["status"] == "revoked"


def test_http_init_contract_snapshot_and_no_secret_leak(app, client, clock, settings):
    app.state.clock = clock
    app.state.slider_rng = random.Random(42)
    clock.set(1_700_000_000)

    res = client.post("/captcha/init")
    assert res.status_code == 200
    body = res.json()

    # Exact §3.2 / D3 schema, no target_x or extra fields
    assert set(body.keys()) == {
        "challenge_id",
        "bg_image",
        "piece_image",
        "y",
        "width",
        "height",
        "expires_at",
        "pow",
    }
    assert "target_x" not in body
    assert body["bg_image"].startswith("data:image/png;base64,")
    assert body["piece_image"].startswith("data:image/png;base64,")
    assert isinstance(body["y"], int) and 0 <= body["y"] < 200
    assert body["width"] == 360
    assert body["height"] == 200
    assert body["expires_at"] == 1_700_000_120

    pow_obj = body["pow"]
    assert set(pow_obj.keys()) == {"salt", "difficulty", "mem_kb", "time_cost"}
    assert len(bytes.fromhex(pow_obj["salt"])) == 16
    assert pow_obj["difficulty"] == 6
    assert pow_obj["mem_kb"] == 1024
    assert pow_obj["time_cost"] == 1

    # Verify DB snapshot matches preset at issuance
    conn = connect(settings.db_path)
    try:
        row = conn.execute(
            "SELECT * FROM challenges WHERE id = ?", (body["challenge_id"],)
        ).fetchone()
        assert row is not None
        assert row["preset"] == "Easy"
        assert row["tolerance"] == 8
        assert row["token_ttl_sec"] == 300
        assert row["max_attempts"] == 5
        assert row["pow_difficulty"] == 6
        assert row["status"] == "pending"

        ev = conn.execute(
            "SELECT * FROM events WHERE event_type = 'init'"
        ).fetchone()
        assert ev is not None and ev["success"] == 1
    finally:
        conn.close()


def test_http_init_rejects_extra_fields_with_422(app, client):
    res = client.post("/captcha/init", json={"preset": "Easy"})
    assert res.status_code == 422
    assert res.json() == {"reason": "validation_error"}


def test_http_rf2_init_quota_and_mode_switch(settings, clock):
    from fastapi.testclient import TestClient

    application = create_app(settings, clock=clock)
    application.state.slider_rng = random.Random(7)

    with TestClient(application) as tc:
        # Seconds 0..9: 10 Easy challenges accepted
        for t in range(10):
            clock.set(t)
            r = tc.post("/captcha/init")
            assert r.status_code == 200

        # Switch admin mode to Medium in SQLite
        conn = connect(settings.db_path)
        try:
            with transaction(conn):
                conn.execute(
                    "UPDATE app_config SET value = 'Medium', updated_at = ? WHERE key = 'preset'",
                    (clock(),),
                )
        finally:
            conn.close()

        # Second 10: hits Medium limit -> 429 with retry_after=120
        clock.set(10)
        r10 = tc.post("/captcha/init")
        assert r10.status_code == 429
        assert r10.json() == {"reason": "rate_limit_exceeded", "retry_after": 120}

        # Second 11: still in cooldown -> retry_after=119
        clock.set(11)
        r11 = tc.post("/captcha/init")
        assert r11.status_code == 429
        assert r11.json() == {"reason": "rate_limit_exceeded", "retry_after": 119}

        # Second 130: cooldown expired and old window cleared -> 200 again
        clock.set(130)
        r130 = tc.post("/captcha/init")
        assert r130.status_code == 200


def test_http_init_qc_failure_returns_500_without_incrementing_fail_streak(app, client, clock, settings):
    app.state.clock = clock
    app.state.slider_images = [Image.new("RGB", (360, 200), (128, 128, 128))]
    app.state.slider_rng = random.Random(1)
    clock.set(500)

    res = client.post("/captcha/init")
    assert res.status_code == 500
    body = res.json()
    assert body == {"reason": "puzzle_generation_failed"}
    assert "retry_after" not in body

    conn = connect(settings.db_path)
    try:
        rl = conn.execute("SELECT * FROM rate_limit_state").fetchone()
        assert rl is not None
        assert rl["fail_streak"] == 0
        # Accepted init was recorded even though image generation failed (D1)
        assert len(json.loads(rl["init_timestamps"])) == 1
        assert conn.execute("SELECT COUNT(*) FROM challenges").fetchone()[0] == 0
        ev = conn.execute("SELECT * FROM events WHERE event_type = 'init_error'").fetchone()
        assert ev is not None and ev["success"] == 0
    finally:
        conn.close()


def test_http_init_revokes_previous_challenge_and_token_including_on_429(settings, clock):
    from fastapi.testclient import TestClient

    application = create_app(settings, clock=clock)
    application.state.slider_rng = random.Random(11)

    with TestClient(application) as tc:
        # Switch to Hard (limit=6/min)
        conn = connect(settings.db_path)
        try:
            with transaction(conn):
                conn.execute(
                    "UPDATE app_config SET value = 'Hard', updated_at = ? WHERE key = 'preset'",
                    (clock(),),
                )
        finally:
            conn.close()

        clock.set(100)
        r1 = tc.post("/captcha/init")
        assert r1.status_code == 200
        ch1 = r1.json()["challenge_id"]

        # Seed an active token for the same session
        conn = connect(settings.db_path)
        try:
            sid = conn.execute("SELECT session_id FROM challenges WHERE id = ?", (ch1,)).fetchone()["session_id"]
            with transaction(conn):
                conn.execute(
                    """
                    INSERT INTO tokens (token, session_id, challenge_id, status, expires_at, created_at, closed_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    ("tok-active", sid, "prior-ch", "active", 400.0, 100.0, None),
                )
        finally:
            conn.close()

        # Second init invalidates ch1 and revokes tok-active
        clock.set(101)
        r2 = tc.post("/captcha/init")
        assert r2.status_code == 200
        ch2 = r2.json()["challenge_id"]

        conn = connect(settings.db_path)
        try:
            assert conn.execute("SELECT status FROM challenges WHERE id = ?", (ch1,)).fetchone()["status"] == "invalidated"
            assert conn.execute("SELECT status FROM tokens WHERE token = 'tok-active'").fetchone()["status"] == "revoked"
            assert conn.execute("SELECT status FROM challenges WHERE id = ?", (ch2,)).fetchone()["status"] == "pending"
        finally:
            conn.close()

        # Exhaust remaining 4 Hard inits (total 6)
        for i in range(4):
            clock.set(102 + i)
            assert tc.post("/captcha/init").status_code == 200

        # 7th init returns 429 and still invalidates the latest pending challenge
        clock.set(106)
        r_429 = tc.post("/captcha/init")
        assert r_429.status_code == 429
        conn = connect(settings.db_path)
        try:
            assert conn.execute("SELECT COUNT(*) FROM challenges WHERE session_id = ? AND status = 'pending'", (sid,)).fetchone()[0] == 0
        finally:
            conn.close()
