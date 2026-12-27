"""Admin authentication, mode configuration, and statistics router (ARCHITECTURE.md §3.2 & §7, D3, D5)."""

from __future__ import annotations

import hmac
import logging
import math
import secrets
from dataclasses import dataclass, field
from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, field_validator

from app.config import Settings
from app.database import connect, transaction
from app.engines.ratelimit import get_active_mode
from app.middleware import sign_session_id, verify_session_cookie
from app.pages import render
from app.routers.common import current_time
from app.security import compute_context_hash, require_clean_text

router = APIRouter(tags=["admin"])
logger = logging.getLogger("hybrid_captcha")


class AdminLoginRequest(BaseModel):
    """PIN login payload for POST /admin/session."""

    model_config = ConfigDict(extra="forbid")

    pin: str

    @field_validator("pin")
    @classmethod
    def _require_clean_pin(cls, value: str) -> str:
        return require_clean_text(value, 256)


class AdminConfigRequest(BaseModel):
    """Mode selection payload for PUT /admin/config (preset only)."""

    model_config = ConfigDict(extra="forbid")

    preset: Literal["Easy", "Medium", "Hard", "Adaptive"]


@dataclass(frozen=True)
class AdminSession:
    """Authenticated admin session bound to expiration and client context."""

    expires_at: float
    context_hash: str


@dataclass
class LoginAttempts:
    """Wrong-PIN counter and lockout of one client address."""

    failed: int = 0
    last_failed_at: float = 0.0
    lockout_until: float | None = None


@dataclass
class AdminAuthState:
    """In-memory admin sessions and PIN lockout state (single-process, D5)."""

    attempts: dict[str, LoginAttempts] = field(default_factory=dict)
    active_sessions: dict[str, AdminSession] = field(default_factory=dict)

    def attempts_for(self, client: str, now: float, kept_sec: float) -> LoginAttempts:
        """Return the counter of one client, dropping counters and sessions that no longer matter."""
        for key, entry in list(self.attempts.items()):
            # A served lockout starts over; an unfinished count is kept, so slow guessing still locks.
            over_at = entry.lockout_until if entry.lockout_until is not None else entry.last_failed_at + kept_sec
            if now >= over_at:
                self.attempts.pop(key, None)
        for sid, session in list(self.active_sessions.items()):
            if now >= session.expires_at:
                self.active_sessions.pop(sid, None)
        return self.attempts.setdefault(client, LoginAttempts(last_failed_at=now))


def _get_auth_state(request: Request) -> AdminAuthState:
    state = getattr(request.app.state, "admin_auth", None)
    if state is None:
        state = AdminAuthState()
        request.app.state.admin_auth = state
    return state


def _require_admin_session(request: Request, now: float) -> str | None:
    """Return active admin session ID if cookie is valid, unexpired, and matches client context."""
    settings: Settings = request.app.state.settings
    auth = _get_auth_state(request)
    cookie_val = request.cookies.get(settings.admin.cookie_name)
    sid = verify_session_cookie(cookie_val, settings.admin.session_secret)
    if sid is None:
        return None
    entry = auth.active_sessions.get(sid)
    if entry is None:
        return None
    if now >= entry.expires_at:
        auth.active_sessions.pop(sid, None)
        return None
    context_hash = compute_context_hash(request.headers.get("user-agent"))
    if not hmac.compare_digest(
        entry.context_hash.encode("utf-8"),
        context_hash.encode("utf-8"),
    ):
        auth.active_sessions.pop(sid, None)
        logger.warning("event=admin_context_mismatch")
        return None
    return sid


def _unauthorized_response() -> JSONResponse:
    return JSONResponse(status_code=401, content={"reason": "unauthorized"})


@router.get("/admin", response_class=HTMLResponse, include_in_schema=False)
def admin_page(request: Request) -> HTMLResponse:
    """Serve the Admin dashboard page (login gate handled client-side via API)."""
    return render(request, "admin")


@router.post("/admin/session")
def login_admin(request: Request, payload: AdminLoginRequest) -> Any:
    """Authenticate administrator PIN with in-memory 5-attempt / 300s lockout per client address."""
    settings: Settings = request.app.state.settings
    auth = _get_auth_state(request)
    now = current_time(request)

    # Counted per address, so a stranger's wrong PINs cannot lock the real administrator out.
    client = request.client.host if request.client else "unknown"
    entry = auth.attempts_for(client, now, settings.admin.attempts_kept_sec)

    if entry.lockout_until is not None:
        if now < entry.lockout_until:
            retry_after = max(1, math.ceil(entry.lockout_until - now))
            logger.warning("event=admin_login_locked retry_after=%s", retry_after)
            return JSONResponse(
                status_code=429,
                content={"reason": "admin_locked_out", "retry_after": retry_after},
            )
        entry.lockout_until = None
        entry.failed = 0

    configured_pin = settings.admin.pin
    pin_valid = bool(configured_pin) and hmac.compare_digest(
        payload.pin.encode("utf-8"),
        configured_pin.encode("utf-8"),
    )

    if not pin_valid:
        entry.failed += 1
        entry.last_failed_at = now
        if entry.failed >= settings.admin.max_failed_attempts:
            entry.lockout_until = now + settings.admin.lockout_sec
            logger.warning(
                "event=admin_login_failed attempts=%s locked=true retry_after=%s",
                entry.failed,
                int(settings.admin.lockout_sec),
            )
            return JSONResponse(
                status_code=429,
                content={
                    "reason": "admin_locked_out",
                    "retry_after": int(settings.admin.lockout_sec),
                },
            )
        logger.warning(
            "event=admin_login_failed attempts=%s locked=false",
            entry.failed,
        )
        return JSONResponse(status_code=401, content={"reason": "invalid_pin"})

    auth.attempts.pop(client, None)
    admin_sid = secrets.token_urlsafe(24)
    auth.active_sessions[admin_sid] = AdminSession(
        expires_at=now + settings.admin.session_ttl_sec,
        context_hash=compute_context_hash(request.headers.get("user-agent")),
    )
    logger.info("event=admin_login_ok")

    signed = sign_session_id(admin_sid, settings.admin.session_secret)
    response = JSONResponse(status_code=200, content={"ok": True})
    response.set_cookie(
        key=settings.admin.cookie_name,
        value=signed,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
        path="/",
    )
    return response


@router.delete("/admin/session")
def logout_admin(request: Request) -> JSONResponse:
    """Invalidate the current admin session and clear the admin cookie."""
    settings: Settings = request.app.state.settings
    auth = _get_auth_state(request)
    cookie_val = request.cookies.get(settings.admin.cookie_name)
    sid = verify_session_cookie(cookie_val, settings.admin.session_secret)
    if sid is not None:
        auth.active_sessions.pop(sid, None)

    response = JSONResponse(status_code=200, content={"ok": True})
    response.delete_cookie(key=settings.admin.cookie_name, path="/")
    logger.info("event=admin_logout")
    return response


@router.get("/admin/config")
def get_admin_config(request: Request) -> Any:
    """Return current persisted mode and supported mode list."""
    now = current_time(request)
    if _require_admin_session(request, now) is None:
        return _unauthorized_response()

    settings: Settings = request.app.state.settings
    db = connect(settings.db_path)
    try:
        current = get_active_mode(db, settings.default_mode)
    finally:
        db.close()

    return {
        "preset": current,
        "supported_presets": list(settings.supported_modes),
    }


@router.put("/admin/config")
def update_admin_config(request: Request, payload: AdminConfigRequest) -> Any:
    """Persist selected difficulty mode in SQLite app_config."""
    now = current_time(request)
    if _require_admin_session(request, now) is None:
        return _unauthorized_response()

    settings: Settings = request.app.state.settings
    db = connect(settings.db_path)
    try:
        with transaction(db):
            db.execute(
                """
                INSERT INTO app_config (key, value, updated_at)
                VALUES ('preset', ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (payload.preset, now),
            )
    finally:
        db.close()

    logger.info("event=admin_config_updated preset=%s", payload.preset)
    return {
        "preset": payload.preset,
        "supported_presets": list(settings.supported_modes),
    }


@router.get("/admin/stats")
def get_admin_stats(request: Request) -> Any:
    """Compute aggregate CAPTCHA statistics and recent events from SQLite."""
    now = current_time(request)
    if _require_admin_session(request, now) is None:
        return _unauthorized_response()

    settings: Settings = request.app.state.settings
    db = connect(settings.db_path)
    try:
        counts = db.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN event_type = 'init' AND success = 1 THEN 1 ELSE 0 END), 0) AS total_init,
                COALESCE(SUM(CASE WHEN event_type = 'verify' AND success = 1 THEN 1 ELSE 0 END), 0) AS verify_passed,
                COALESCE(SUM(CASE WHEN event_type = 'verify' AND success = 0 THEN 1 ELSE 0 END), 0) AS verify_failed,
                COALESCE(SUM(CASE WHEN event_type = 'rate_limit' THEN 1 ELSE 0 END), 0) AS rate_limited,
                AVG(pow_ms) AS avg_pow_ms,
                AVG(total_ms) AS avg_total_ms
            FROM events
            """
        ).fetchone()

        recent_rows = db.execute(
            """
            SELECT id, event_type, success, pow_ms, total_ms, created_at
            FROM events
            ORDER BY created_at DESC, rowid DESC
            LIMIT 20
            """
        ).fetchall()
    finally:
        db.close()

    total_init = int(counts["total_init"])
    verify_passed = int(counts["verify_passed"])
    verify_failed = int(counts["verify_failed"])
    verify_total = verify_passed + verify_failed
    pass_rate = (verify_passed / verify_total) if verify_total > 0 else None

    return {
        "total_init": total_init,
        "verify_passed": verify_passed,
        "verify_failed": verify_failed,
        "pass_rate": pass_rate,
        "rate_limited": int(counts["rate_limited"]),
        "avg_pow_ms": float(counts["avg_pow_ms"]) if counts["avg_pow_ms"] is not None else None,
        "avg_total_ms": float(counts["avg_total_ms"]) if counts["avg_total_ms"] is not None else None,
        "recent_events": [
            {
                "id": row["id"],
                "event_type": row["event_type"],
                "success": bool(row["success"]),
                "pow_ms": row["pow_ms"],
                "total_ms": row["total_ms"],
                "created_at": row["created_at"],
            }
            for row in recent_rows
        ],
    }
