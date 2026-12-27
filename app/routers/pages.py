"""Demo Login page and form submission router (GET /, POST /submit)."""

from __future__ import annotations

import logging
import time
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationInfo, field_validator

from app.config import Settings
from app.database import connect, transaction
from app.engines import verification
from app.middleware import session_id, sign_session_id, verify_session_cookie
from app.pages import render, render_error
from app.routers.common import current_time, lazy_cleanup, record_event
from app.security import (
    AuthSession,
    UserAuthState,
    compute_context_hash,
    derive_purpose_secret,
    require_clean_text,
    strip_control_chars,
)

router = APIRouter(tags=["pages"])
logger = logging.getLogger("hybrid_captcha")


class SubmitRequest(BaseModel):
    """Demo login form submission payload; rejects extra fields with 422."""

    model_config = ConfigDict(extra="forbid")

    captcha_token: str
    username: str | None = None
    password: str | None = None

    @field_validator("captcha_token", mode="before")
    @classmethod
    def _require_str_token(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("captcha_token must be a string")
        return require_clean_text(value, 256)

    @field_validator("username", "password", mode="before")
    @classmethod
    def _require_optional_str(cls, value: Any, info: ValidationInfo) -> str | None:
        if value is not None and not isinstance(value, str):
            raise ValueError("field must be a string")
        if value is None:
            return None
        return require_clean_text(value, 64 if info.field_name == "username" else 256)


class SubmitResponse(BaseModel):
    """Response schema for POST /submit (ARCHITECTURE.md §3.2)."""

    model_config = ConfigDict(extra="forbid")

    ok: bool


def _get_user_auth_state(request: Request) -> UserAuthState:
    state = getattr(request.app.state, "user_auth", None)
    if state is None:
        state = UserAuthState()
        request.app.state.user_auth = state
    return state


def _user_auth_secret(settings: Settings) -> str:
    return derive_purpose_secret(settings.session.session_secret, "user-auth-v1")


def _require_user_session(request: Request, now: float) -> AuthSession | None:
    """Verify both signed widget cookie and context-bound user auth session cookie."""
    settings: Settings = request.app.state.settings
    widget_cookie = request.cookies.get(settings.session.cookie_name)
    widget_sid = verify_session_cookie(widget_cookie, settings.session.session_secret)
    if widget_sid is None:
        return None
    auth_cookie = request.cookies.get(settings.user_auth.cookie_name)
    auth_sid = verify_session_cookie(auth_cookie, _user_auth_secret(settings))
    if auth_sid is None:
        return None
    context_hash = compute_context_hash(request.headers.get("user-agent"))
    return _get_user_auth_state(request).verify(auth_sid, widget_sid, context_hash, now)


@router.get("/", response_class=HTMLResponse)
def demo_login_page(request: Request) -> HTMLResponse:
    """Render the Demo Login page with an uninitialized CAPTCHA widget."""
    return render(request, "index")


@router.get("/welcome", response_class=HTMLResponse)
def welcome_page(request: Request) -> HTMLResponse:
    """Render the post-login landing page only for authenticated sessions."""
    now = current_time(request)
    entry = _require_user_session(request, now)
    if entry is None:
        logger.warning("event=auth_denied path=/welcome")
        return render_error(request, "unauthorized", 401)
    return render(request, "welcome", username=entry.username)


@router.get("/auth/session")
def get_auth_session(request: Request) -> JSONResponse:
    """Return current user auth session status and remaining TTL."""
    now = current_time(request)
    entry = _require_user_session(request, now)
    if entry is None:
        return JSONResponse(status_code=401, content={"reason": "unauthorized"})
    return JSONResponse(
        status_code=200,
        content={
            "authenticated": True,
            "username": entry.username,
            "expires_in": max(0, int(entry.expires_at - now)),
        },
    )


@router.post("/logout")
def logout_user(request: Request) -> JSONResponse:
    """Revoke the user auth session if valid and clear the user auth cookie."""
    settings: Settings = request.app.state.settings
    auth_cookie = request.cookies.get(settings.user_auth.cookie_name)
    auth_sid = verify_session_cookie(auth_cookie, _user_auth_secret(settings))
    if auth_sid is not None:
        _get_user_auth_state(request).revoke(auth_sid)
    response = JSONResponse(status_code=200, content={"ok": True})
    response.delete_cookie(key=settings.user_auth.cookie_name, path="/")
    logger.info("event=logout")
    return response


@router.post(
    "/submit",
    response_model=SubmitResponse,
    responses={400: {"description": "Invalid session or invalid, expired, revoked, or already consumed token"}},
)
def submit_demo_form(
    request: Request,
    payload: SubmitRequest,
) -> Any:
    """Validate and atomically consume the single-use CAPTCHA token; never store credentials."""
    if not getattr(request.state, "had_valid_session_cookie", False):
        return JSONResponse(status_code=400, content={"reason": "invalid_session"})

    settings: Settings = request.app.state.settings
    sid = session_id(request)
    now = current_time(request)
    t0 = time.perf_counter()

    db = connect(settings.db_path)
    try:
        lazy_cleanup(request, db, now)
        accepted = verification.consume(db, sid, payload.captcha_token, now)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        with transaction(db):
            record_event(db, event_type="submit", success=accepted, total_ms=elapsed_ms, now=now)
    finally:
        db.close()

    logger.info(
        "event=submit session=%s accepted=%s total_ms=%.2f",
        sid[:8],
        accepted,
        elapsed_ms,
    )

    if not accepted:
        return JSONResponse(
            status_code=400,
            content={"reason": "invalid_or_expired_token"},
        )

    username = strip_control_chars(payload.username or "").strip() or "user"
    context_hash = compute_context_hash(request.headers.get("user-agent"))
    auth_sid = _get_user_auth_state(request).issue(
        widget_session_id=sid,
        username=username,
        context_hash=context_hash,
        now=now,
        ttl_sec=settings.user_auth.session_ttl_sec,
    )
    signed_auth = sign_session_id(auth_sid, _user_auth_secret(settings))
    response = JSONResponse(status_code=200, content={"ok": True})
    response.set_cookie(
        key=settings.user_auth.cookie_name,
        value=signed_auth,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
        path="/",
    )
    return response
