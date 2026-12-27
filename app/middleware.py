"""Signed HttpOnly session cookie middleware."""

from __future__ import annotations

import hashlib
import hmac
import secrets

from fastapi import FastAPI, Request, Response

from app.config import Settings


def sign_session_id(sid: str, secret: str) -> str:
    """Sign a session identifier with HMAC-SHA256."""
    mac = hmac.new(
        secret.encode("utf-8"),
        sid.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{sid}.{mac}"


def verify_session_cookie(cookie_value: str | None, secret: str) -> str | None:
    """Verify a signed session cookie value and return the session_id if valid."""
    if not cookie_value or "." not in cookie_value:
        return None
    sid, mac = cookie_value.rsplit(".", 1)
    if not sid or not mac:
        return None
    expected = hmac.new(
        secret.encode("utf-8"),
        sid.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(mac, expected):
        return None
    return sid


def session_id(request: Request) -> str:
    """Return the verified or newly issued widget session_id for the current request."""
    existing = getattr(request.state, "session_id", None)
    if existing:
        return str(existing)
    settings: Settings = request.app.state.settings
    cookie_val = request.cookies.get(settings.session.cookie_name)
    verified = verify_session_cookie(cookie_val, settings.session.session_secret)
    if verified is not None:
        request.state.session_id = verified
        request.state.session_is_new = False
        return verified
    new_sid = secrets.token_urlsafe(24)
    request.state.session_id = new_sid
    request.state.session_is_new = True
    return new_sid


def register_session_middleware(app: FastAPI) -> None:
    """Attach signed HttpOnly widget session cookie handling to the FastAPI app."""

    @app.middleware("http")
    async def widget_session_middleware(request: Request, call_next) -> Response:
        settings: Settings = request.app.state.settings
        cookie_val = request.cookies.get(settings.session.cookie_name)
        verified = verify_session_cookie(cookie_val, settings.session.session_secret)
        if verified is None:
            sid = secrets.token_urlsafe(24)
            is_new = True
        else:
            sid = verified
            is_new = False

        request.state.session_id = sid
        request.state.session_is_new = is_new

        response: Response = await call_next(request)
        if getattr(request.state, "session_is_new", is_new):
            signed = sign_session_id(request.state.session_id, settings.session.session_secret)
            response.set_cookie(
                key=settings.session.cookie_name,
                value=signed,
                httponly=True,
                samesite="lax",
                path="/",
            )
        return response
