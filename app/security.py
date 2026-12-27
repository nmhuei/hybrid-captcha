"""Security utilities: key derivation, context hashing, user auth sessions, origin validation, and headers."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import unicodedata
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlsplit

from fastapi import Response

_HTML_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "worker-src 'self' blob:; "
    "connect-src 'self' http: https:; "
    "frame-ancestors 'none'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)
_API_CSP = "default-src 'none'; frame-ancestors 'none'"


def derive_purpose_secret(secret: str, purpose: str) -> str:
    """Derive a domain-separated secret string using HMAC-SHA256."""
    return hmac.new(
        secret.encode("utf-8"),
        purpose.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def require_clean_text(value: str, max_length: int) -> str:
    """Reject text that is too long or cannot be encoded as UTF-8 (lone surrogates)."""
    if len(value) > max_length:
        raise ValueError(f"must be at most {max_length} characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("must be valid Unicode text") from exc
    return value


def strip_control_chars(value: str) -> str:
    """Drop control and text-direction characters that could disguise a displayed name."""
    return "".join(
        ch
        for ch in value
        if unicodedata.category(ch) != "Cc"
        and ch not in "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
    )


def compute_context_hash(user_agent: str | None) -> str:
    """Compute a SHA-256 hex digest of the stripped User-Agent string."""
    normalized = (user_agent or "").strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AuthSession:
    """Immutable authenticated user session bound to widget session and client context."""

    auth_sid: str
    widget_session_id: str
    username: str
    context_hash: str
    expires_at: float


@dataclass
class UserAuthState:
    """In-memory store of authenticated user sessions."""

    sessions: dict[str, AuthSession] = field(default_factory=dict)

    def _purge_expired(self, now: float) -> None:
        expired = [sid for sid, sess in list(self.sessions.items()) if now >= sess.expires_at]
        for sid in expired:
            self.sessions.pop(sid, None)

    def issue(
        self,
        widget_session_id: str,
        username: str,
        context_hash: str,
        now: float,
        ttl_sec: int,
    ) -> str:
        """Issue a new authenticated session, revoking prior ones for the widget session and purging expired."""
        self._purge_expired(now)
        prior = [
            sid
            for sid, sess in list(self.sessions.items())
            if sess.widget_session_id == widget_session_id
        ]
        for sid in prior:
            self.sessions.pop(sid, None)

        auth_sid = secrets.token_urlsafe(24)
        self.sessions[auth_sid] = AuthSession(
            auth_sid=auth_sid,
            widget_session_id=widget_session_id,
            username=username,
            context_hash=context_hash,
            expires_at=float(now) + float(ttl_sec),
        )
        return auth_sid

    def verify(
        self,
        auth_sid: str,
        widget_session_id: str,
        context_hash: str,
        now: float,
    ) -> AuthSession | None:
        """Verify an auth session, failing closed and deleting on expiry or binding mismatch."""
        if not auth_sid:
            return None
        session = self.sessions.get(auth_sid)
        if session is None:
            return None
        if now >= session.expires_at:
            self.sessions.pop(auth_sid, None)
            return None

        wid_ok = isinstance(widget_session_id, str) and hmac.compare_digest(
            session.widget_session_id.encode("utf-8"),
            widget_session_id.encode("utf-8"),
        )
        ctx_ok = isinstance(context_hash, str) and hmac.compare_digest(
            session.context_hash.encode("utf-8"),
            context_hash.encode("utf-8"),
        )
        if not (wid_ok and ctx_ok):
            self.sessions.pop(auth_sid, None)
            return None
        return session

    def revoke(self, auth_sid: str) -> bool:
        """Revoke an authenticated session if present; returns True if removed."""
        return self.sessions.pop(auth_sid, None) is not None


def is_allowed_origin(
    origin: str,
    request_host: str | None,
    allow_origins: tuple[str, ...],
    allow_origin_regex: str,
) -> bool:
    """Validate an HTTP/HTTPS Origin against the request host or configured CORS allowlists."""
    if not origin or not isinstance(origin, str):
        return False
    cleaned = origin.strip()
    if not cleaned or cleaned.lower() == "null":
        return False

    parsed = urlsplit(cleaned)
    if (
        parsed.scheme.lower() not in ("http", "https")
        or not parsed.netloc
        or parsed.path
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        return False

    if request_host and parsed.netloc.lower() == request_host.strip().lower():
        return True
    if cleaned.lower() in {allowed.lower() for allowed in allow_origins}:
        return True
    if allow_origin_regex and re.fullmatch(allow_origin_regex, cleaned) is not None:
        return True
    return False


def apply_security_headers(
    response: Response,
    *,
    no_store: bool,
    csp_mode: Literal["html", "api", "static"],
) -> None:
    """Apply baseline security, cache-control, and CSP headers to an HTTP response."""
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"

    if no_store:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"

    if csp_mode == "html":
        response.headers["Content-Security-Policy"] = _HTML_CSP
    elif csp_mode == "api":
        response.headers["Content-Security-Policy"] = _API_CSP
    elif csp_mode != "static":
        raise ValueError(f"Unsupported csp_mode: {csp_mode!r}")
