"""Admin authentication, mode configuration, and statistics router (ARCHITECTURE.md §3.2 & §7, D3, D5)."""

from __future__ import annotations

import hmac
import logging
import math
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict

from app.config import Settings
from app.database import connect, transaction
from app.engines.ratelimit import get_active_mode
from app.middleware import sign_session_id, verify_session_cookie

router = APIRouter(tags=["admin"])
logger = logging.getLogger("hybrid_captcha")


class AdminLoginRequest(BaseModel):
    """PIN login payload for POST /admin/session."""

    model_config = ConfigDict(extra="forbid")

    pin: str


class AdminConfigRequest(BaseModel):
    """Mode selection payload for PUT /admin/config (preset only)."""

    model_config = ConfigDict(extra="forbid")

    preset: Literal["Easy", "Medium", "Hard", "Adaptive"]


@dataclass
class AdminAuthState:
    """In-memory admin sessions and PIN lockout state (single-process, D5)."""

    failed_attempts: int = 0
    lockout_until: float | None = None
    active_sessions: dict[str, float] = field(default_factory=dict)


def _get_now(request: Request) -> float:
    clock_fn = getattr(request.app.state, "clock", None)
    return float(clock_fn()) if clock_fn is not None else time.time()


def _get_auth_state(request: Request) -> AdminAuthState:
    state = getattr(request.app.state, "admin_auth", None)
    if state is None:
        state = AdminAuthState()
        request.app.state.admin_auth = state
    return state


def _get_templates(settings: Settings) -> Jinja2Templates:
    return Jinja2Templates(directory=str(settings.base_dir / "app" / "templates"))


def _require_admin_session(request: Request, now: float) -> str | None:
    """Return active admin session ID if cookie is valid and unexpired, else None."""
    settings: Settings = request.app.state.settings
    auth = _get_auth_state(request)
    cookie_val = request.cookies.get(settings.admin.cookie_name)
    sid = verify_session_cookie(cookie_val, settings.admin.session_secret)
    if sid is None:
        return None
    expires_at = auth.active_sessions.get(sid)
    if expires_at is None:
        return None
    if now >= expires_at:
        auth.active_sessions.pop(sid, None)
        return None
    return sid


def _unauthorized_response() -> JSONResponse:
    return JSONResponse(status_code=401, content={"reason": "unauthorized"})


@router.get("/admin", response_class=HTMLResponse, include_in_schema=False)
def admin_page(request: Request) -> HTMLResponse:
    """Serve the Admin dashboard page (login gate handled client-side via API)."""
    settings: Settings = request.app.state.settings
    templates = _get_templates(settings)
    return templates.TemplateResponse(request, "admin.html")


@router.post("/admin/session")
def login_admin(request: Request, payload: AdminLoginRequest) -> Any:
    """Authenticate administrator PIN with in-memory 5-attempt / 300s lockout."""
    settings: Settings = request.app.state.settings
    auth = _get_auth_state(request)
    now = _get_now(request)

    if auth.lockout_until is not None:
        if now < auth.lockout_until:
            retry_after = max(1, math.ceil(auth.lockout_until - now))
            logger.warning("event=admin_login_locked retry_after=%s", retry_after)
            return JSONResponse(
                status_code=429,
                content={"reason": "admin_locked_out", "retry_after": retry_after},
            )
        auth.lockout_until = None
        auth.failed_attempts = 0

    configured_pin = settings.admin.pin
    pin_valid = bool(configured_pin) and hmac.compare_digest(
        payload.pin.encode("utf-8"),
        configured_pin.encode("utf-8"),
    )

    if not pin_valid:
        auth.failed_attempts += 1
        if auth.failed_attempts >= settings.admin.max_failed_attempts:
            auth.lockout_until = now + settings.admin.lockout_sec
            logger.warning(
                "event=admin_login_failed attempts=%s locked=true retry_after=%s",
                auth.failed_attempts,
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
            auth.failed_attempts,
        )
        return JSONResponse(status_code=401, content={"reason": "invalid_pin"})

    auth.failed_attempts = 0
    auth.lockout_until = None
    admin_sid = secrets.token_urlsafe(24)
    auth.active_sessions[admin_sid] = now + settings.admin.session_ttl_sec
    logger.info("event=admin_login_ok")

    signed = sign_session_id(admin_sid, settings.admin.session_secret)
    response = JSONResponse(status_code=200, content={"ok": True})
    response.set_cookie(
        key=settings.admin.cookie_name,
        value=signed,
        httponly=True,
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
    now = _get_now(request)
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
    now = _get_now(request)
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
    now = _get_now(request)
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
