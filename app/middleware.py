"""Signed HttpOnly session cookie middleware."""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets

from fastapi import FastAPI, Request, Response

from app.config import Settings

logger = logging.getLogger("hybrid_captcha")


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
        sid.encode("utf-8", "surrogatepass"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(mac.encode("utf-8", "surrogatepass"), expected.encode("utf-8")):
        return None
    return sid


def _resolve_widget_cookie(request: Request, settings: Settings) -> tuple[str, bool, bool, bool]:
    cookie_val = request.cookies.get(settings.session.cookie_name)
    verified = verify_session_cookie(cookie_val, settings.session.session_secret)
    if verified is not None:
        return verified, False, True, False
    tampered = bool(cookie_val)
    if tampered:
        logger.warning("event=tampered_cookie cookie=%s", settings.session.cookie_name)
    return secrets.token_urlsafe(24), True, False, tampered


def session_id(request: Request) -> str:
    """Return the verified or newly issued widget session_id for the current request."""
    existing = getattr(request.state, "session_id", None)
    if existing:
        return str(existing)
    settings: Settings = request.app.state.settings
    sid, is_new, had_valid, tampered = _resolve_widget_cookie(request, settings)
    request.state.session_id = sid
    request.state.session_is_new = is_new
    request.state.had_valid_session_cookie = had_valid
    request.state.tampered_session_cookie = tampered
    return sid


def register_session_middleware(app: FastAPI) -> None:
    """Attach signed HttpOnly widget session cookie handling to the FastAPI app."""

    @app.middleware("http")
    async def widget_session_middleware(request: Request, call_next) -> Response:
        settings: Settings = request.app.state.settings
        sid, is_new, had_valid, tampered = _resolve_widget_cookie(request, settings)

        request.state.session_id = sid
        request.state.session_is_new = is_new
        request.state.had_valid_session_cookie = had_valid
        request.state.tampered_session_cookie = tampered

        response: Response = await call_next(request)
        if getattr(request.state, "session_is_new", is_new):
            signed = sign_session_id(request.state.session_id, settings.session.session_secret)
            response.set_cookie(
                key=settings.session.cookie_name,
                value=signed,
                httponly=True,
                secure=request.url.scheme == "https",
                samesite="lax",
                path="/",
            )
        return response
