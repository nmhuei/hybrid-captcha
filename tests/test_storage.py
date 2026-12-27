"""Storage, retention cleanup (RF5), and session cookie tests."""

from __future__ import annotations

import sqlite3

import pytest
from fastapi import Request

from app.database import (
    cleanup,
    effective_challenge_status,
    effective_token_status,
    seed_linked_rows,
    transaction,
)
from app.middleware import session_id, sign_session_id, verify_session_cookie


def test_cleanup_independent_retention(db):
    seed_linked_rows(db, challenge_closed=0, token_closed=200)
    assert cleanup(db, 601) == 1
    assert cleanup(db, 801) == 1


def test_schema_wal_indexes_and_no_fk_on_tokens(db):
    journal_mode = db.execute("PRAGMA journal_mode;").fetchone()[0]
    assert journal_mode.lower() == "wal"

    tables = {
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }
    assert tables == {"challenges", "tokens", "rate_limit_state", "app_config", "events"}

    fk_rows = db.execute("PRAGMA foreign_key_list(tokens);").fetchall()
    assert fk_rows == []

    indexes = {
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }
    assert {
        "idx_challenges_expires_at",
        "idx_challenges_closed_at",
        "idx_tokens_expires_at",
        "idx_tokens_closed_at",
        "idx_events_created_at",
    }.issubset(indexes)

    seed_linked_rows(db, challenge_closed=0, token_closed=200)
    with pytest.raises(sqlite3.IntegrityError):
        with transaction(db):
            db.execute(
                """
                INSERT INTO tokens (token, session_id, challenge_id, status, expires_at, created_at, closed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                ("dup-token", "seed-session", "seed-challenge", "active", 400.0, 10.0, None),
            )


def test_rf5_token_retained_after_challenge_cleanup_and_idempotent_cleanup(db):
    seed_linked_rows(db, challenge_closed=0, token_closed=200)

    # Challenge closed at 0 (expires 120); token closed at 200 (default TTL 300 -> expires 300).
    assert cleanup(db, 600) == 0

    ch_row = db.execute("SELECT * FROM challenges WHERE id='seed-challenge'").fetchone()
    tk_row = db.execute("SELECT * FROM tokens WHERE token='seed-token'").fetchone()
    assert ch_row is not None
    assert tk_row is not None
    assert effective_challenge_status(ch_row, 120) == "verified"
    assert effective_token_status(tk_row, 601) == "consumed"

    # At 601, only challenge is purged; token remains retained until 801.
    assert cleanup(db, 601) == 1
    assert db.execute("SELECT 1 FROM challenges WHERE id='seed-challenge'").fetchone() is None
    assert db.execute("SELECT 1 FROM tokens WHERE token='seed-token'").fetchone() is not None

    # Second cleanup at the same timestamp must delete nothing.
    assert cleanup(db, 601) == 0

    # At 801, token is purged; repeated cleanup at 801 returns 0.
    assert cleanup(db, 801) == 1
    assert db.execute("SELECT 1 FROM tokens WHERE token='seed-token'").fetchone() is None
    assert cleanup(db, 801) == 0


def test_active_token_stays_active_after_challenge_cleanup_and_natural_expiry(db):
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
            ("ch-1", "s-1", "Easy", 100.0, 8, "00" * 16, 6, 1024, 1, 5, 700, "verified", 120.0, 0.0, 0.0),
        )
        db.execute(
            """
            INSERT INTO tokens (token, session_id, challenge_id, status, expires_at, created_at, closed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            ("tk-1", "s-1", "ch-1", "active", 700.0, 0.0, None),
        )
        # Naturally expired pending challenge (expires_at=100)
        db.execute(
            """
            INSERT INTO challenges (
                id, session_id, preset, target_x, tolerance,
                pow_salt, pow_difficulty, pow_mem_kb,
                attempts, max_attempts, token_ttl_sec,
                status, expires_at, created_at, closed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("ch-exp", "s-2", "Easy", 100.0, 8, "00" * 16, 6, 1024, 0, 5, 300, "pending", 100.0, 0.0, None),
        )

    pending_row = db.execute("SELECT * FROM challenges WHERE id='ch-exp'").fetchone()
    assert effective_challenge_status(pending_row, 99.9) == "pending"
    assert effective_challenge_status(pending_row, 100.0) == "expired"

    # At 601: ch-1 (closed at 0) is purged; ch-exp (expires 100 -> purge > 700) and tk-1 stay.
    assert cleanup(db, 601) == 1
    tk_row = db.execute("SELECT * FROM tokens WHERE token='tk-1'").fetchone()
    assert tk_row is not None
    assert effective_token_status(tk_row, 601) == "active"
    assert effective_token_status(tk_row, 700) == "expired"

    # At 701: ch-exp (expires_at=100, 701-100 > 600) is purged; tk-1 stays until > 1300.
    assert cleanup(db, 701) == 1
    assert cleanup(db, 1300) == 0
    assert cleanup(db, 1301) == 1


def test_late_closed_at_does_not_extend_retention_and_config_never_deleted(db):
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
            ("ch-late", "s-3", "Easy", 100.0, 8, "00" * 16, 6, 1024, 0, 5, 300, "expired", 100.0, 0.0, 500.0),
        )
        db.execute(
            "INSERT INTO events (id, event_type, success, pow_ms, total_ms, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            ("ev-1", "init", 1, 10.0, 20.0, 0.0),
        )

    # Even though closed_at=500, expires_at=100 governs retention -> deleted at 701.
    assert cleanup(db, 701) == 1
    # Event retained for 7 days (604800s), deleted at 604801.
    assert cleanup(db, 7 * 86400) == 0
    assert cleanup(db, 7 * 86400 + 1) == 1
    # app_config must never be removed by cleanup.
    cfg = db.execute("SELECT value FROM app_config WHERE key='preset'").fetchone()
    assert cfg is not None and cfg["value"] == "Easy"


def test_session_cookie_lifecycle_and_signature_verification(app, client, settings):
    @app.get("/__test_session")
    def read_session(request: Request):
        return {"session_id": session_id(request)}

    # 1. No cookie -> issues signed HttpOnly cookie
    r1 = client.get("/__test_session")
    assert r1.status_code == 200
    sid1 = r1.json()["session_id"]
    cookie_name = settings.session.cookie_name
    assert cookie_name in r1.cookies
    set_cookie_header = r1.headers.get("set-cookie", "").lower()
    assert "httponly" in set_cookie_header
    assert verify_session_cookie(r1.cookies[cookie_name], settings.session.session_secret) == sid1

    # 2. Valid cookie -> keeps same session_id without rotating
    r2 = client.get("/__test_session")
    assert r2.status_code == 200
    assert r2.json()["session_id"] == sid1

    # 3. Tampered / invalid signature -> issues fresh session_id
    bad_cookie = sign_session_id(sid1, "wrong-secret")
    client.cookies.set(cookie_name, bad_cookie)
    r3 = client.get("/__test_session")
    assert r3.status_code == 200
    sid3 = r3.json()["session_id"]
    assert sid3 != sid1
    assert verify_session_cookie(r3.cookies[cookie_name], settings.session.session_secret) == sid3
