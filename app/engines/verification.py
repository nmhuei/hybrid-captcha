"""Verification engine for Hybrid CAPTCHA challenges and atomic token consumption (§3.5–3.6)."""

from __future__ import annotations

import json
import math
import secrets
import sqlite3
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.config import Settings, load_settings
from app.database import transaction
from app.engines.adaptive import score as compute_adaptive_score
from app.engines.pow import PowSpec, verify_pow
from app.engines.slider import accepts


@dataclass(frozen=True)
class VerifyPayload:
    """Validated input for challenge verification."""

    challenge_id: str
    x: float
    pow_nonce: str


@dataclass(frozen=True)
class Verdict:
    """Result of verifying a challenge submission."""

    http_status: int
    verified: bool
    reason: str | None = None
    attempts_left: int | None = None
    token: str | None = None
    expires_in: int | None = None
    snap_x: float | None = None

    def to_response_dict(self) -> dict[str, Any]:
        """Serialize verdict to the strict §3.2 / D3 JSON contract."""
        if self.verified:
            return {
                "verified": True,
                "token": self.token,
                "expires_in": self.expires_in,
                "snap_x": self.snap_x,
            }
        if self.http_status == 200:
            return {
                "verified": False,
                "reason": self.reason,
                "attempts_left": self.attempts_left,
            }
        return {"reason": self.reason or "invalid_request"}


def _parse_payload(payload: VerifyPayload | Mapping[str, Any]) -> VerifyPayload | None:
    if isinstance(payload, VerifyPayload):
        cid = payload.challenge_id
        x_raw = payload.x
        nonce = payload.pow_nonce
    elif isinstance(payload, Mapping):
        cid = payload.get("challenge_id")
        x_raw = payload.get("x")
        nonce = payload.get("pow_nonce")
    else:
        return None

    if not isinstance(cid, str) or not cid:
        return None
    if not isinstance(nonce, str):
        return None
    if isinstance(x_raw, bool) or not isinstance(x_raw, (int, float)):
        return None
    x_val = float(x_raw)
    if not math.isfinite(x_val):
        return None
    return VerifyPayload(challenge_id=cid, x=x_val, pow_nonce=nonce)


def _record_verify_event(
    db: sqlite3.Connection,
    *,
    success: bool,
    total_ms: float,
    created_at: float,
) -> None:
    db.execute(
        """
        INSERT INTO events (id, event_type, success, pow_ms, total_ms, created_at)
        VALUES (?, 'verify', ?, NULL, ?, ?)
        """,
        (secrets.token_urlsafe(16), 1 if success else 0, round(total_ms, 3), created_at),
    )


def _update_fail_streak(
    db: sqlite3.Connection,
    *,
    sid: str,
    ts: float,
    failed: bool,
    cfg: Settings,
) -> None:
    adp = cfg.adaptive
    row = db.execute(
        "SELECT * FROM rate_limit_state WHERE session_id = ?",
        (sid,),
    ).fetchone()

    if row is None:
        init_ts: list[float] = []
        cooldown_ts: list[float] = []
        cooldown_until: float | None = None
        current_streak = 0
        last_failure_at: float | None = None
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
        raw_cd = row["cooldown_until"]
        cooldown_until = float(raw_cd) if raw_cd is not None else None
        current_streak = int(row["fail_streak"])
        last_failure_at = (
            float(row["last_failure_at"])
            if row["last_failure_at"] is not None
            else None
        )
        if (
            current_streak > 0
            and last_failure_at is not None
            and (ts - last_failure_at) >= adp.fail_streak_reset_sec
        ):
            current_streak = 0
            last_failure_at = None

    if failed:
        new_streak = current_streak + 1
        new_last_failure = ts
    else:
        new_streak = 0
        new_last_failure = None

    new_score = compute_adaptive_score(len(init_ts), new_streak, len(cooldown_ts), adp)

    db.execute(
        """
        INSERT INTO rate_limit_state (
            session_id, init_timestamps, fail_streak, last_failure_at,
            cooldown_until, cooldown_timestamps, adaptive_score
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(session_id) DO UPDATE SET
            fail_streak = excluded.fail_streak,
            last_failure_at = excluded.last_failure_at,
            adaptive_score = excluded.adaptive_score
        """,
        (
            sid,
            json.dumps(init_ts),
            new_streak,
            new_last_failure,
            cooldown_until,
            json.dumps(cooldown_ts),
            new_score,
        ),
    )


def verify(
    db: sqlite3.Connection,
    sid: str,
    payload: VerifyPayload | Mapping[str, Any],
    now: float,
    settings: Settings | None = None,
) -> Verdict:
    """Verify PoW and slider answer for a pending challenge following §3.5 order."""
    started = time.perf_counter()
    if not isinstance(sid, str) or not sid:
        return Verdict(http_status=400, verified=False, reason="invalid_session")

    parsed = _parse_payload(payload)
    if parsed is None:
        return Verdict(http_status=422, verified=False, reason="invalid_payload")

    cfg = settings if settings is not None else load_settings(load_env=False)
    ts = float(now)

    # Pre-check outside write lock so Argon2id runs without holding BEGIN IMMEDIATE.
    preview = db.execute(
        "SELECT * FROM challenges WHERE id = ?",
        (parsed.challenge_id,),
    ).fetchone()

    if preview is None or preview["session_id"] != sid or preview["status"] != "pending":
        return Verdict(http_status=400, verified=False, reason="challenge_unavailable")

    run_checks = ts < float(preview["expires_at"]) and int(preview["attempts"]) < int(preview["max_attempts"])
    pow_ok = False
    slider_ok = False
    if run_checks:
        pow_spec = PowSpec(
            challenge_id=str(preview["id"]),
            salt=str(preview["pow_salt"]),
            difficulty=int(preview["pow_difficulty"]),
            mem_kb=int(preview["pow_mem_kb"]),
            time_cost=cfg.pow.time_cost,
            parallelism=cfg.pow.parallelism,
            hash_len=cfg.pow.hash_len,
        )
        pow_ok = verify_pow(pow_spec, parsed.pow_nonce)
        slider_ok = accepts(parsed.x, float(preview["target_x"]), float(preview["tolerance"]))

    with transaction(db):
        row = db.execute(
            "SELECT * FROM challenges WHERE id = ?",
            (parsed.challenge_id,),
        ).fetchone()

        # 1. Missing, closed, or owned by another session.
        if row is None or row["session_id"] != sid or row["status"] != "pending":
            return Verdict(http_status=400, verified=False, reason="challenge_unavailable")

        expires_at = float(row["expires_at"])
        attempts = int(row["attempts"])
        max_attempts = int(row["max_attempts"])

        # 2. Expired or already out of attempts.
        if ts >= expires_at:
            db.execute(
                "UPDATE challenges SET status = 'expired', closed_at = expires_at WHERE id = ? AND status = 'pending'",
                (parsed.challenge_id,),
            )
            _record_verify_event(
                db,
                success=False,
                total_ms=(time.perf_counter() - started) * 1000.0,
                created_at=ts,
            )
            return Verdict(http_status=200, verified=False, reason="reset", attempts_left=0)

        if attempts >= max_attempts:
            db.execute(
                "UPDATE challenges SET status = 'exhausted', closed_at = ? WHERE id = ? AND status = 'pending'",
                (ts, parsed.challenge_id),
            )
            _record_verify_event(
                db,
                success=False,
                total_ms=(time.perf_counter() - started) * 1000.0,
                created_at=ts,
            )
            return Verdict(http_status=200, verified=False, reason="reset", attempts_left=0)

        # 3. PoW first, then slider; at most one attempts/fail_streak increment per call.
        if not pow_ok or not slider_ok:
            new_attempts = attempts + 1
            attempts_left = max(0, max_attempts - new_attempts)
            if new_attempts >= max_attempts:
                db.execute(
                    """
                    UPDATE challenges
                    SET attempts = ?, status = 'exhausted', closed_at = ?
                    WHERE id = ? AND status = 'pending'
                    """,
                    (new_attempts, ts, parsed.challenge_id),
                )
                reason = "reset"
            else:
                db.execute(
                    """
                    UPDATE challenges
                    SET attempts = ?
                    WHERE id = ? AND status = 'pending'
                    """,
                    (new_attempts, parsed.challenge_id),
                )
                reason = "retry_pow" if not pow_ok else "retry_slider"

            _update_fail_streak(db, sid=sid, ts=ts, failed=True, cfg=cfg)
            _record_verify_event(
                db,
                success=False,
                total_ms=(time.perf_counter() - started) * 1000.0,
                created_at=ts,
            )
            return Verdict(
                http_status=200,
                verified=False,
                reason=reason,
                attempts_left=attempts_left,
            )

        # 4. Both passed: atomically close challenge, reset fail_streak, and issue one token.
        cur = db.execute(
            """
            UPDATE challenges
            SET status = 'verified', closed_at = ?
            WHERE id = ? AND status = 'pending'
            """,
            (ts, parsed.challenge_id),
        )
        if cur.rowcount != 1:
            return Verdict(http_status=400, verified=False, reason="challenge_unavailable")

        _update_fail_streak(db, sid=sid, ts=ts, failed=False, cfg=cfg)

        token = secrets.token_urlsafe(32)
        token_ttl_sec = int(row["token_ttl_sec"])
        db.execute(
            """
            INSERT INTO tokens (
                token, session_id, challenge_id, status,
                expires_at, created_at, closed_at
            ) VALUES (?, ?, ?, 'active', ?, ?, NULL)
            """,
            (token, sid, parsed.challenge_id, ts + token_ttl_sec, ts),
        )
        _record_verify_event(
            db,
            success=True,
            total_ms=(time.perf_counter() - started) * 1000.0,
            created_at=ts,
        )
        return Verdict(
            http_status=200,
            verified=True,
            token=token,
            expires_in=token_ttl_sec,
            snap_x=float(row["target_x"]),
        )


def consume(
    db: sqlite3.Connection,
    sid: str,
    token: str,
    now: float,
) -> bool:
    """Atomically consume an active, unexpired token owned by sid (§3.6 & D4)."""
    if not isinstance(sid, str) or not sid:
        return False
    if not isinstance(token, str) or not token:
        return False
    ts = float(now)

    with transaction(db):
        cur = db.execute(
            """
            UPDATE tokens
            SET status = 'consumed', closed_at = ?
            WHERE token = ? AND session_id = ? AND status = 'active' AND expires_at > ?
            """,
            (ts, token, sid, ts),
        )
        return cur.rowcount == 1
