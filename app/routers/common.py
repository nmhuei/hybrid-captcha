"""Helpers shared by the routers."""

from __future__ import annotations

import secrets
import sqlite3
import time

from fastapi import Request

from app.config import Settings
from app.database import cleanup


def current_time(request: Request) -> float:
    """Return the application clock (tests replace it with a controllable one)."""
    clock_fn = getattr(request.app.state, "clock", None)
    return float(clock_fn()) if clock_fn is not None else time.time()


def lazy_cleanup(request: Request, db: sqlite3.Connection, now: float) -> None:
    """Delete outdated records, at most once per cleanup interval."""
    settings: Settings = request.app.state.settings
    last_run = getattr(request.app.state, "last_cleanup_at", None)
    if last_run is None or (now - float(last_run)) >= settings.retention.cleanup_interval_sec:
        cleanup(db, now, settings.retention)
        request.app.state.last_cleanup_at = now


def record_event(
    db: sqlite3.Connection, *, event_type: str, success: bool, total_ms: float | None, now: float
) -> None:
    """Store one row for the admin statistics."""
    db.execute(
        """
        INSERT INTO events (id, event_type, success, pow_ms, total_ms, created_at)
        VALUES (?, ?, ?, NULL, ?, ?)
        """,
        (secrets.token_hex(16), event_type, 1 if success else 0, total_ms, now),
    )
