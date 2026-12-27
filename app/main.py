"""FastAPI application factory with SQLite initialization, session middleware, routers, and offline Swagger UI."""

from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler as http_exception_handler_default
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import Settings, load_settings
from app.database import connect, init_db
from app.engines.slider import count_images
from app.middleware import register_session_middleware
from app.logs import client_address, get_app_logger, setup_server_logs
from app.pages import render_error
from app.routers import admin as admin_router
from app.routers import captcha as captcha_router
from app.routers import pages as pages_router
from app.security import apply_security_headers, is_allowed_origin

logger = get_app_logger()

_MUTATING_METHODS = frozenset({"POST", "PUT", "DELETE", "PATCH"})
_HTML_ROUTES = frozenset({"/", "/welcome", "/admin", "/docs", "/redoc"})


def _ensure_database(settings: Settings, now: float | None = None) -> None:
    conn = connect(settings.db_path)
    try:
        init_db(conn, default_mode=settings.default_mode, now=now)
    finally:
        conn.close()


def _log_startup(settings: Settings) -> None:
    """Say what is running and warn about setup mistakes that otherwise only show up later."""
    pictures = count_images(settings.dataset_dir)
    logger.info("Ready: default mode %s, %d pictures, database %s", settings.default_mode, pictures, settings.db_path)
    if pictures == 0:
        logger.error("No pictures in %s: puzzles cannot be created. Check DATASET_DIR.", settings.dataset_dir)
    if not settings.admin.pin:
        logger.warning("ADMIN_PIN is not set: nobody can sign in at /admin. Set it in .env.")
    elif len(settings.admin.pin) < 6:
        logger.warning("ADMIN_PIN is shorter than 6 characters and easy to guess. Use a longer one in .env.")
    missing = [
        name
        for name, temporary in (
            ("SESSION_SECRET", settings.session.secret_is_temporary),
            ("ADMIN_SESSION_SECRET", settings.admin.secret_is_temporary),
        )
        if temporary
    ]
    if missing:
        logger.warning("%s not set: everyone is signed out when the server restarts. Set in .env.", " and ".join(missing))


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
        setup_server_logs()
        _log_startup(resolved_settings)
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

    @application.middleware("http")
    async def origin_enforcement_middleware(request: Request, call_next) -> Response:
        if request.method.upper() in _MUTATING_METHODS:
            origin = request.headers.get("origin")
            if origin is not None and not is_allowed_origin(
                origin,
                request.headers.get("host"),
                resolved_settings.cors.allow_origins,
                resolved_settings.cors.allow_origin_regex,
            ):
                logger.warning(
                    "event=origin_denied method=%s path=%s origin=%s",
                    request.method,
                    request.url.path,
                    origin,
                )
                return JSONResponse(
                    status_code=403,
                    content={"reason": "forbidden_origin"},
                )
        return await call_next(request)

    application.add_middleware(
        CORSMiddleware,
        allow_origins=list(resolved_settings.cors.allow_origins),
        allow_origin_regex=resolved_settings.cors.allow_origin_regex or None,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type"],
    )

    @application.middleware("http")
    async def security_headers_middleware(request: Request, call_next) -> Response:
        response: Response = await call_next(request)
        path = request.url.path
        content_type = (response.headers.get("content-type") or "").lower()
        if path.startswith("/static/"):
            apply_security_headers(response, no_store=False, csp_mode="static")
        elif path in _HTML_ROUTES or "text/html" in content_type:
            apply_security_headers(response, no_store=True, csp_mode="html")
        else:
            apply_security_headers(response, no_store=True, csp_mode="api")
        return response

    @application.middleware("http")
    async def log_address_middleware(request: Request, call_next) -> Response:
        client_address.set(request.client.host if request.client else "")
        return await call_next(request)

    @application.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Field names only: the values may hold passwords or tokens.
        known = {"challenge_id", "x", "pow_nonce", "captcha_token", "username", "password", "pin", "preset"}
        parts = {str(error["loc"][-1]) for error in exc.errors() if error.get("loc")}
        fields = ",".join(sorted(part if part in known else "other" for part in parts)) or "body"
        logger.warning("event=invalid_request method=%s path=%s fields=%s", request.method, request.url.path, fields)
        return JSONResponse(status_code=422, content={"reason": "validation_error"})

    @application.exception_handler(StarletteHTTPException)
    async def unknown_route_handler(request: Request, exc: StarletteHTTPException) -> Response:
        if (
            exc.status_code == 404
            and request.method == "GET"
            and "text/html" in request.headers.get("accept", "")
        ):
            return render_error(request, "not_found", 404)
        return await http_exception_handler_default(request, exc)

    @application.exception_handler(Exception)
    async def unexpected_error_handler(_request: Request, _exc: Exception) -> JSONResponse:
        return JSONResponse(status_code=500, content={"reason": "server_error"})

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
