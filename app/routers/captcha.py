"""Widget CAPTCHA API router (POST /captcha/init)."""

from __future__ import annotations

import logging
import math
import secrets
import time
from typing import Any

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, field_validator

from app.config import Settings
from app.database import connect, transaction
from app.engines import slider, verification
from app.engines.pow import generate_salt
from app.engines.ratelimit import get_active_mode, reserve
from app.middleware import session_id
from app.routers.common import current_time, lazy_cleanup, record_event
from app.security import require_clean_text

router = APIRouter(prefix="/captcha", tags=["captcha"])
logger = logging.getLogger("hybrid_captcha")


class InitRequest(BaseModel):
    """Optional empty JSON body; rejects undeclared fields with 422."""

    model_config = ConfigDict(extra="forbid")


class VerifyRequest(BaseModel):
    """Request schema for POST /captcha/verify (ARCHITECTURE.md §3.2 & D3)."""

    model_config = ConfigDict(extra="forbid")

    challenge_id: str
    x: float
    pow_nonce: str

    @field_validator("challenge_id", "pow_nonce", mode="before")
    @classmethod
    def _require_str(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("must be a string")
        return require_clean_text(value, 256)

    @field_validator("challenge_id")
    @classmethod
    def _require_non_empty_id(cls, value: str) -> str:
        if not value:
            raise ValueError("challenge_id must not be empty")
        return value

    @field_validator("x", mode="before")
    @classmethod
    def _require_finite_number(cls, value: Any) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("x must be a finite number")
        try:
            fx = float(value)
        except OverflowError as exc:
            raise ValueError("x must be a finite number") from exc
        if not math.isfinite(fx):
            raise ValueError("x must be a finite number")
        return fx


class PowInitPayload(BaseModel):
    """Public PoW parameters returned by POST /captcha/init."""

    model_config = ConfigDict(extra="forbid")

    salt: str
    difficulty: int
    mem_kb: int
    time_cost: int


class InitResponse(BaseModel):
    """Response schema for POST /captcha/init (ARCHITECTURE.md §3.2 & D3)."""

    model_config = ConfigDict(extra="forbid")

    challenge_id: str
    bg_image: str
    piece_image: str
    y: int
    width: int
    height: int
    expires_at: float | int
    pow: PowInitPayload


def _format_timestamp(ts: float) -> float | int:
    return int(ts) if float(ts).is_integer() else ts


@router.post(
    "/init",
    response_model=InitResponse,
    responses={
        429: {"description": "Rate limited"},
        500: {"description": "Internal puzzle generation failure"},
    },
)
def init_captcha(
    request: Request,
    _payload: InitRequest | None = Body(default=None),
) -> Any:
    """Initialize a new Hybrid CAPTCHA challenge after checking session quota."""
    settings: Settings = request.app.state.settings
    sid = session_id(request)
    now = current_time(request)
    t0 = time.perf_counter()

    db = connect(settings.db_path)
    try:
        lazy_cleanup(request, db, now)

        with transaction(db):
            mode = get_active_mode(db, settings.default_mode)
            decision = reserve(db, sid, now, mode, settings)
            if not decision.allowed:
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
                record_event(
                    db,
                    event_type="rate_limit",
                    success=False,
                    total_ms=elapsed_ms,
                    now=now,
                )
                retry_after = int(decision.retry_after or 1)
                logger.warning(
                    "event=rate_limit session=%s mode=%s retry_after=%s total_ms=%.2f",
                    sid[:8],
                    mode,
                    retry_after,
                    elapsed_ms,
                )
                return JSONResponse(
                    status_code=429,
                    content={
                        "reason": "rate_limit_exceeded",
                        "retry_after": retry_after,
                    },
                )
    finally:
        db.close()

    # Generate slider puzzle outside SQLite write lock.
    images = getattr(request.app.state, "slider_images", None) or settings.dataset_dir
    rng = getattr(request.app.state, "slider_rng", None)
    try:
        for round_left in range(max(1, settings.qc.generation_rounds) - 1, -1, -1):
            try:
                puzzle = slider.generate(decision.preset, images, rng, qc=settings.qc)
                break
            except slider.SliderGenerationError:
                if round_left == 0:
                    raise
    except (slider.SliderGenerationError, OSError, ValueError) as exc:
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        err_db = connect(settings.db_path)
        try:
            with transaction(err_db):
                record_event(
                    err_db,
                    event_type="init_error",
                    success=False,
                    total_ms=elapsed_ms,
                    now=now,
                )
        finally:
            err_db.close()
        logger.error(
            "event=init_error session=%s preset=%s reason=puzzle_generation_failed total_ms=%.2f detail=%s",
            sid[:8],
            decision.preset.name,
            elapsed_ms,
            repr(str(exc)[:160]),
        )
        return JSONResponse(
            status_code=500,
            content={"reason": "puzzle_generation_failed"},
        )

    challenge_id = secrets.token_hex(16)
    pow_salt = generate_salt(settings.pow.salt_bytes)
    expires_at = now + decision.preset.challenge_ttl_sec
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)

    save_db = connect(settings.db_path)
    try:
        with transaction(save_db):
            # Preserve newer-tab precedence if a concurrent init reserved after `now` (D4).
            newer_ch = save_db.execute(
                """
                SELECT 1 FROM challenges
                WHERE session_id = ? AND status = 'pending' AND created_at > ?
                LIMIT 1
                """,
                (sid, float(now)),
            ).fetchone()
            challenge_status = "invalidated" if newer_ch is not None else "pending"
            closed_at = float(now) if newer_ch is not None else None

            if newer_ch is None:
                save_db.execute(
                    """
                    UPDATE challenges
                    SET status = 'invalidated', closed_at = ?
                    WHERE session_id = ? AND status = 'pending'
                    """,
                    (now, sid),
                )
            save_db.execute(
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
                    sid,
                    decision.preset.name,
                    float(puzzle.target_x),
                    int(decision.preset.tolerance),
                    pow_salt,
                    int(decision.pow_difficulty),
                    int(settings.pow.mem_kb),
                    0,
                    int(decision.preset.max_attempts),
                    int(decision.preset.token_ttl_sec),
                    challenge_status,
                    float(expires_at),
                    float(now),
                    closed_at,
                ),
            )
            record_event(
                save_db,
                event_type="init",
                success=True,
                total_ms=elapsed_ms,
                now=now,
            )
    finally:
        save_db.close()

    logger.info(
        "event=init session=%s challenge=%s preset=%s pow_k=%s status=%s total_ms=%.2f",
        sid[:8],
        challenge_id[:8],
        decision.preset.name,
        decision.pow_difficulty,
        challenge_status,
        elapsed_ms,
    )

    return InitResponse(
        challenge_id=challenge_id,
        bg_image=puzzle.bg_image,
        piece_image=puzzle.piece_image,
        y=int(puzzle.y),
        width=int(puzzle.width),
        height=int(puzzle.height),
        expires_at=_format_timestamp(expires_at),
        pow=PowInitPayload(
            salt=pow_salt,
            difficulty=int(decision.pow_difficulty),
            mem_kb=int(settings.pow.mem_kb),
            time_cost=int(settings.pow.time_cost),
        ),
    )


@router.post(
    "/verify",
    responses={
        400: {"description": "Invalid session or unavailable challenge"},
        422: {"description": "Validation error"},
    },
)
def verify_captcha(
    request: Request,
    payload: VerifyRequest,
) -> JSONResponse:
    """Verify PoW and slider position for the session's active challenge."""
    if not getattr(request.state, "had_valid_session_cookie", False):
        return JSONResponse(status_code=400, content={"reason": "invalid_session"})

    settings: Settings = request.app.state.settings
    sid = session_id(request)
    now = current_time(request)

    db = connect(settings.db_path)
    try:
        lazy_cleanup(request, db, now)
        verdict = verification.verify(
            db,
            sid,
            {
                "challenge_id": payload.challenge_id,
                "x": payload.x,
                "pow_nonce": payload.pow_nonce,
            },
            now,
            settings,
        )
    finally:
        db.close()

    logger.info(
        "event=verify session=%s challenge=%s status=%s verified=%s reason=%s attempts_left=%s",
        sid[:8],
        "".join(ch if ch.isprintable() else "?" for ch in payload.challenge_id[:8]),
        verdict.http_status,
        verdict.verified,
        verdict.reason or "ok",
        verdict.attempts_left,
    )

    return JSONResponse(
        status_code=verdict.http_status,
        content=verdict.to_response_dict(),
    )
