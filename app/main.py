"""FastAPI application factory with SQLite initialization, session middleware, routers, and offline Swagger UI."""

from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from app.config import Settings, load_settings
from app.database import connect, init_db
from app.middleware import register_session_middleware
from app.routers import admin as admin_router
from app.routers import captcha as captcha_router
from app.routers import pages as pages_router


def _ensure_database(settings: Settings, now: float | None = None) -> None:
    conn = connect(settings.db_path)
    try:
        init_db(conn, default_mode=settings.default_mode, now=now)
    finally:
        conn.close()


def create_app(
    settings: Settings | None = None,
    *,
    clock: Callable[[], float] | None = None,
) -> FastAPI:
    """Create and configure the Hybrid CAPTCHA FastAPI application."""
    resolved_settings = settings if settings is not None else load_settings()
    resolved_clock = clock if clock is not None else time.time

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        _ensure_database(resolved_settings, now=resolved_clock())
        yield

    application = FastAPI(
        title="Hybrid CAPTCHA",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    application.state.settings = resolved_settings
    application.state.clock = resolved_clock
    application.state.last_cleanup_at = None
    _ensure_database(resolved_settings, now=resolved_clock())
    register_session_middleware(application)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=list(resolved_settings.cors.allow_origins),
        allow_origin_regex=resolved_settings.cors.allow_origin_regex or None,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type"],
    )

    @application.exception_handler(RequestValidationError)
    async def validation_error_handler(_request: Request, _exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"reason": "validation_error"})

    @application.exception_handler(HTTPException)
    async def http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
        reason = exc.detail if isinstance(exc.detail, str) else "http_error"
        return JSONResponse(status_code=exc.status_code, content={"reason": reason})

    application.include_router(captcha_router.router)
    application.include_router(pages_router.router)
    application.include_router(admin_router.router)

    @application.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        return Response(status_code=204)

    @application.get("/static/js/client-config.js", include_in_schema=False)
    def same_origin_client_config() -> Response:
        return Response(
            content='window.HYBRID_CAPTCHA_API_BASE = "";\n',
            media_type="application/javascript",
        )

    application.mount(
        "/static",
        StaticFiles(directory=str(resolved_settings.static_dir)),
        name="static",
    )

    @application.get("/docs", include_in_schema=False)
    def offline_swagger_ui() -> HTMLResponse:
        return get_swagger_ui_html(
            openapi_url=application.openapi_url or "/openapi.json",
            title=f"{application.title} - Swagger UI",
            swagger_js_url="/static/vendor/swagger-ui-bundle.js",
            swagger_css_url="/static/vendor/swagger-ui.css",
            swagger_favicon_url="",
        )

    return application


app = create_app()
