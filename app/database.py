"""SQLite connection management, schema initialization, and independent retention cleanup."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.config import (
    PowConfig,
    RetentionConfig,
    build_default_presets,
    get_default_mode as _get_config_default_mode,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS challenges (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    preset TEXT NOT NULL,
    target_x REAL NOT NULL,
    tolerance INTEGER NOT NULL,
    pow_salt TEXT NOT NULL,
    pow_difficulty INTEGER NOT NULL,
    pow_mem_kb INTEGER NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL,
    token_ttl_sec INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'verified', 'exhausted', 'expired', 'invalidated')),
    expires_at REAL NOT NULL,
    created_at REAL NOT NULL,
    closed_at REAL
);

CREATE TABLE IF NOT EXISTS tokens (
    token TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    challenge_id TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK (status IN ('active', 'consumed', 'revoked', 'expired')),
    expires_at REAL NOT NULL,
    created_at REAL NOT NULL,
    closed_at REAL
);

CREATE TABLE IF NOT EXISTS rate_limit_state (
    session_id TEXT PRIMARY KEY,
    init_timestamps TEXT NOT NULL DEFAULT '[]',
    fail_streak INTEGER NOT NULL DEFAULT 0,
    last_failure_at REAL,
    cooldown_until REAL,
    cooldown_timestamps TEXT NOT NULL DEFAULT '[]',
    adaptive_score INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS app_config (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    success INTEGER NOT NULL,
    pow_ms REAL,
    total_ms REAL,
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_challenges_expires_at ON challenges(expires_at);
CREATE INDEX IF NOT EXISTS idx_challenges_closed_at ON challenges(closed_at);
CREATE INDEX IF NOT EXISTS idx_challenges_session_status ON challenges(session_id, status);

CREATE INDEX IF NOT EXISTS idx_tokens_expires_at ON tokens(expires_at);
CREATE INDEX IF NOT EXISTS idx_tokens_closed_at ON tokens(closed_at);
CREATE INDEX IF NOT EXISTS idx_tokens_session_status ON tokens(session_id, status);

CREATE INDEX IF NOT EXISTS idx_events_created_at ON events(created_at);
"""


def connect(path: str | Path) -> sqlite3.Connection:
    """Open a SQLite connection configured with WAL mode (for file DBs) and explicit transactions."""
    raw = str(path)
    is_memory = raw == ":memory:" or raw.startswith("file::memory:")
    if not is_memory:
        Path(path).parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(
        raw,
        timeout=30.0,
        isolation_level=None,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000;")
    conn.execute("PRAGMA foreign_keys = ON;")
    if not is_memory:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
    return conn


@contextmanager
def transaction(db: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run statements inside an IMMEDIATE transaction for consistent cross-connection ordering."""
    if db.in_transaction:
        yield db
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
    else:
        if db.in_transaction:
            db.execute("COMMIT")


def init_db(
    db: sqlite3.Connection,
    *,
    default_mode: str | None = None,
    now: float | None = None,
) -> None:
    """Create the 5 schema tables, indexes, and initial admin mode if absent."""
    resolved_mode = default_mode if default_mode is not None else _get_config_default_mode()
    ts = float(now) if now is not None else time.time()
    with transaction(db):
        for stmt in SCHEMA_SQL.strip().split(";"):
            cleaned = stmt.strip()
            if cleaned:
                db.execute(cleaned)
        db.execute(
            "INSERT OR IGNORE INTO app_config (key, value, updated_at) VALUES (?, ?, ?)",
            ("preset", resolved_mode, ts),
        )


def effective_challenge_status(row: sqlite3.Row, now: float) -> str:
    """Return challenge status, treating expired pending rows as 'expired'."""
    if row["status"] == "pending" and now >= row["expires_at"]:
        return "expired"
    return str(row["status"])


def effective_token_status(row: sqlite3.Row, now: float) -> str:
    """Return token status, treating active rows past expires_at as 'expired'."""
    if row["status"] == "active" and now >= row["expires_at"]:
        return "expired"
    return str(row["status"])


def cleanup(
    db: sqlite3.Connection,
    now: float,
    retention: RetentionConfig | None = None,
) -> int:
    """Delete closed or naturally expired records past their independent retention TTLs."""
    cfg = retention if retention is not None else RetentionConfig()
    ts = float(now)
    deleted = 0

    with transaction(db):
        cur = db.execute(
            """
            DELETE FROM challenges
            WHERE (
                status != 'pending'
                AND (? - CASE
                    WHEN closed_at IS NOT NULL THEN MIN(closed_at, expires_at)
                    ELSE expires_at
                END) > ?
            ) OR (
                status = 'pending'
                AND (? - expires_at) > ?
            )
            """,
            (ts, cfg.challenge_retention_sec, ts, cfg.challenge_retention_sec),
        )
        deleted += cur.rowcount

        cur = db.execute(
            """
            DELETE FROM tokens
            WHERE (
                status != 'active'
                AND (? - CASE
                    WHEN closed_at IS NOT NULL THEN MIN(closed_at, expires_at)
                    ELSE expires_at
                END) > ?
            ) OR (
                status = 'active'
                AND (? - expires_at) > ?
            )
            """,
            (ts, cfg.token_retention_sec, ts, cfg.token_retention_sec),
        )
        deleted += cur.rowcount

        cur = db.execute(
            "DELETE FROM events WHERE (? - created_at) > ?",
            (ts, cfg.event_retention_sec),
        )
        deleted += cur.rowcount

        # Sessions with no request, failure or cooldown inside the longest window start from zero anyway.
        idle_before = ts - max(cfg.cooldown_history_window_sec, cfg.rate_history_window_sec)
        db.execute(
            """
            DELETE FROM rate_limit_state
            WHERE COALESCE(json_extract(init_timestamps, '$[#-1]'), 0) < ?
              AND COALESCE(json_extract(cooldown_timestamps, '$[#-1]'), 0) < ?
              AND COALESCE(last_failure_at, 0) < ?
              AND COALESCE(cooldown_until, 0) < ?
            """,
            (idle_before, idle_before, idle_before, idle_before),
        )

    return deleted


def seed_linked_rows(
    db: sqlite3.Connection,
    *,
    challenge_closed: float,
    token_closed: float,
    session_id: str = "seed-session",
    challenge_id: str = "seed-challenge",
    token: str = "seed-token",
) -> None:
    """Insert one closed challenge and one linked closed token with independent closed_at times."""
    ch_closed = float(challenge_closed)
    tk_closed = float(token_closed)
    default_preset = build_default_presets()[_get_config_default_mode()]
    default_pow = PowConfig()
    ch_expires = ch_closed + float(default_preset.challenge_ttl_sec)
    tk_expires = max(ch_closed + float(default_preset.token_ttl_sec), tk_closed)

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
            (
                challenge_id,
                session_id,
                default_preset.name,
                120.0,
                default_preset.tolerance,
                "00" * default_pow.salt_bytes,
                default_preset.pow_k_base,
                default_pow.mem_kb,
                1,
                default_preset.max_attempts,
                default_preset.token_ttl_sec,
                "verified",
                ch_expires,
                ch_closed,
                ch_closed,
            ),
        )
        db.execute(
            """
            INSERT INTO tokens (
                token, session_id, challenge_id,
                status, expires_at, created_at, closed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                token,
                session_id,
                challenge_id,
                "consumed",
                tk_expires,
                ch_closed,
                tk_closed,
            ),
        )
