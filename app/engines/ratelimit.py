"""Session-scoped rate limiting, cooldown enforcement, and prior-widget revocation (D1, D4, RF2)."""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass

from app.config import PresetConfig, Settings, get_default_mode, load_settings
from app.database import transaction
from app.engines.adaptive import resolve_difficulty, score


@dataclass(frozen=True)
class Decision:
    """Result of evaluating quota and adaptive difficulty before issuing a challenge."""

    allowed: bool
    preset: PresetConfig
    pow_difficulty: int
    risk_score: int
    retry_after: int | None
    remaining_quota: int
    revoked_challenges: int = 0
    revoked_tokens: int = 0


def get_active_mode(db: sqlite3.Connection, default_mode: str | None = None) -> str:
    """Read the persisted admin mode from app_config."""
    fallback = default_mode if default_mode is not None else get_default_mode()
    row = db.execute("SELECT value FROM app_config WHERE key = 'preset'").fetchone()
    if row is None:
        return fallback
    return str(row["value"])


def _revoke_session_artifacts(
    db: sqlite3.Connection,
    sid: str,
    ts: float,
) -> tuple[int, int]:
    """Invalidate any active challenge and revoke any active token for the session."""
    cur_ch_exp = db.execute(
        """
        UPDATE challenges
        SET status = 'expired', closed_at = expires_at
        WHERE session_id = ? AND status = 'pending' AND expires_at <= ?
        """,
        (sid, ts),
    )
    cur_ch_inv = db.execute(
        """
        UPDATE challenges
        SET status = 'invalidated', closed_at = ?
        WHERE session_id = ? AND status = 'pending'
        """,
        (ts, sid),
    )
    cur_tk_exp = db.execute(
        """
        UPDATE tokens
        SET status = 'expired', closed_at = expires_at
        WHERE session_id = ? AND status = 'active' AND expires_at <= ?
        """,
        (sid, ts),
    )
    cur_tk_rev = db.execute(
        """
        UPDATE tokens
        SET status = 'revoked', closed_at = ?
        WHERE session_id = ? AND status = 'active'
        """,
        (ts, sid),
    )
    return (
        cur_ch_exp.rowcount + cur_ch_inv.rowcount,
        cur_tk_exp.rowcount + cur_tk_rev.rowcount,
    )


def _upsert_rate_limit_state(
    db: sqlite3.Connection,
    *,
    sid: str,
    init_timestamps: list[float],
    fail_streak: int,
    last_failure_at: float | None,
    cooldown_until: float | None,
    cooldown_timestamps: list[float],
    adaptive_score: int,
) -> None:
    db.execute(
        """
        INSERT INTO rate_limit_state (
            session_id, init_timestamps, fail_streak, last_failure_at,
            cooldown_until, cooldown_timestamps, adaptive_score
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(session_id) DO UPDATE SET
            init_timestamps = excluded.init_timestamps,
            fail_streak = excluded.fail_streak,
            last_failure_at = excluded.last_failure_at,
            cooldown_until = excluded.cooldown_until,
            cooldown_timestamps = excluded.cooldown_timestamps,
            adaptive_score = excluded.adaptive_score
        """,
        (
            sid,
            json.dumps(init_timestamps),
            fail_streak,
            last_failure_at,
            cooldown_until,
            json.dumps(cooldown_timestamps),
            adaptive_score,
        ),
    )


def reserve(
    db: sqlite3.Connection,
    sid: str,
    now: float,
    mode: str,
    settings: Settings | None = None,
) -> Decision:
    """Evaluate adaptive score and quota in a short transaction, revoking old active artifacts."""
    cfg = settings if settings is not None else load_settings(load_env=False)
    ts = float(now)
    adp = cfg.adaptive

    with transaction(db):
        revoked_ch, revoked_tk = _revoke_session_artifacts(db, sid, ts)

        row = db.execute(
            "SELECT * FROM rate_limit_state WHERE session_id = ?",
            (sid,),
        ).fetchone()

        if row is None:
            init_ts: list[float] = []
            fail_streak = 0
            last_failure_at: float | None = None
            cooldown_until: float | None = None
            cooldown_ts: list[float] = []
        else:
            init_ts = [
                float(t)
                for t in json.loads(row["init_timestamps"])
                if (ts - adp.rate_window_sec) < float(t) <= ts
            ]
            cooldown_ts = [
                float(t)
                for t in json.loads(row["cooldown_timestamps"])
                if (ts - adp.cooldown_history_window_sec) < float(t) <= ts
            ]
            fail_streak = int(row["fail_streak"])
            last_failure_at = (
                float(row["last_failure_at"])
                if row["last_failure_at"] is not None
                else None
            )
            if (
                fail_streak > 0
                and last_failure_at is not None
                and (ts - last_failure_at) >= adp.fail_streak_reset_sec
            ):
                fail_streak = 0
                last_failure_at = None

            raw_cd = row["cooldown_until"]
            cooldown_until = float(raw_cd) if raw_cd is not None else None

        risk_score = score(len(init_ts), fail_streak, len(cooldown_ts), adp)
        preset, pow_k = resolve_difficulty(mode, risk_score, cfg)

        # Already inside an active cooldown: reject without extending cooldown or adding history.
        if cooldown_until is not None and ts < cooldown_until:
            _upsert_rate_limit_state(
                db,
                sid=sid,
                init_timestamps=init_ts,
                fail_streak=fail_streak,
                last_failure_at=last_failure_at,
                cooldown_until=cooldown_until,
                cooldown_timestamps=cooldown_ts,
                adaptive_score=risk_score,
            )
            retry_after = max(1, math.ceil(cooldown_until - ts))
            return Decision(
                allowed=False,
                preset=preset,
                pow_difficulty=pow_k,
                risk_score=risk_score,
                retry_after=retry_after,
                remaining_quota=0,
                revoked_challenges=revoked_ch,
                revoked_tokens=revoked_tk,
            )

        # Cooldown ended or absent: clear expired cooldown_until and evaluate quota.
        cooldown_until = None
        if len(init_ts) >= preset.init_limit_per_min:
            cooldown_until = ts + preset.cooldown_sec
            cooldown_ts.append(ts)
            _upsert_rate_limit_state(
                db,
                sid=sid,
                init_timestamps=init_ts,
                fail_streak=fail_streak,
                last_failure_at=last_failure_at,
                cooldown_until=cooldown_until,
                cooldown_timestamps=cooldown_ts,
                adaptive_score=risk_score,
            )
            return Decision(
                allowed=False,
                preset=preset,
                pow_difficulty=pow_k,
                risk_score=risk_score,
                retry_after=int(preset.cooldown_sec),
                remaining_quota=0,
                revoked_challenges=revoked_ch,
                revoked_tokens=revoked_tk,
            )

        # Quota passed: record accepted init timestamp immediately (D1).
        init_ts.append(ts)
        _upsert_rate_limit_state(
            db,
            sid=sid,
            init_timestamps=init_ts,
            fail_streak=fail_streak,
            last_failure_at=last_failure_at,
            cooldown_until=None,
            cooldown_timestamps=cooldown_ts,
            adaptive_score=risk_score,
        )
        remaining = preset.init_limit_per_min - len(init_ts)
        return Decision(
            allowed=True,
            preset=preset,
            pow_difficulty=pow_k,
            risk_score=risk_score,
            retry_after=None,
            remaining_quota=remaining,
            revoked_challenges=revoked_ch,
            revoked_tokens=revoked_tk,
        )
