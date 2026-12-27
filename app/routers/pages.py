"""Demo Login page and form submission router (GET /, POST /submit)."""

from __future__ import annotations

import logging
import secrets
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, field_validator

from app.config import Settings
from app.database import cleanup, connect, transaction
from app.engines import verification
from app.middleware import session_id

router = APIRouter(tags=["pages"])
logger = logging.getLogger("hybrid_captcha")

_DEFAULT_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"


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
        return value

    @field_validator("username", "password", mode="before")
    @classmethod
    def _require_optional_str(cls, value: Any) -> str | None:
        if value is not None and not isinstance(value, str):
            raise ValueError("field must be a string")
        return value


class SubmitResponse(BaseModel):
    """Response schema for POST /submit (ARCHITECTURE.md §3.2)."""

    model_config = ConfigDict(extra="forbid")

    ok: bool


def _get_now(request: Request) -> float:
    clock_fn = getattr(request.app.state, "clock", None)
    return float(clock_fn()) if clock_fn is not None else time.time()


def _maybe_lazy_cleanup(request: Request, db, now: float) -> None:
    settings: Settings = request.app.state.settings
    last_run = getattr(request.app.state, "last_cleanup_at", None)
    if last_run is None or (now - float(last_run)) >= settings.retention.cleanup_interval_sec:
        cleanup(db, now, settings.retention)
        request.app.state.last_cleanup_at = now


def _templates_for_request(request: Request) -> Jinja2Templates:
    settings: Settings = request.app.state.settings
    candidate = settings.base_dir / "app" / "templates"
    templates_dir = candidate if candidate.is_dir() else _DEFAULT_TEMPLATES_DIR
    return Jinja2Templates(directory=str(templates_dir))


@router.get("/", response_class=HTMLResponse)
def demo_login_page(request: Request) -> HTMLResponse:
    """Render the Demo Login page with an uninitialized CAPTCHA widget."""
    templates = _templates_for_request(request)
    return templates.TemplateResponse(request, "index.html")


@router.get("/welcome", response_class=HTMLResponse)
def welcome_page(request: Request) -> HTMLResponse:
    """Render the post-login landing page."""
    templates = _templates_for_request(request)
    return templates.TemplateResponse(request, "welcome.html")


@router.post(
    "/submit",
    response_model=SubmitResponse,
    responses={400: {"description": "Invalid, expired, revoked, or already consumed token"}},
)
def submit_demo_form(
    request: Request,
    payload: SubmitRequest,
) -> Any:
    """Validate and atomically consume the single-use CAPTCHA token; never store credentials."""
    settings: Settings = request.app.state.settings
    sid = session_id(request)
    now = _get_now(request)
    t0 = time.perf_counter()

    db = connect(settings.db_path)
    try:
        _maybe_lazy_cleanup(request, db, now)
        accepted = verification.consume(db, sid, payload.captcha_token, now)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        with transaction(db):
            db.execute(
                """
                INSERT INTO events (id, event_type, success, pow_ms, total_ms, created_at)
                VALUES (?, 'submit', ?, NULL, ?, ?)
                """,
                (secrets.token_hex(16), 1 if accepted else 0, elapsed_ms, now),
            )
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
    return SubmitResponse(ok=True)
