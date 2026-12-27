"""Standalone frontend server: serves the pages and talks to the API server."""

from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import asynccontextmanager

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import Settings, load_settings
from app.logs import get_app_logger, setup_server_logs
from app.pages import render, render_error
from app.security import apply_security_headers

logger = get_app_logger()


def _forwarded_headers(request: Request) -> dict[str, str]:
    """Pass on only what the API server needs to recognise the session."""
    return {name: value for name in ("cookie", "user-agent") if (value := request.headers.get(name)) is not None}


def _client_config_script(api_url: str, server_port: int) -> str:
    """Tell the browser where the API server is."""
    if api_url:
        return f"window.HYBRID_CAPTCHA_API_BASE = {json.dumps(api_url)};\n"
    return (
        "(function () {\n"
        "  var proto = window.location.protocol || 'http:';\n"
        "  var host = window.location.hostname || '127.0.0.1';\n"
        f"  window.HYBRID_CAPTCHA_API_BASE = proto + '//' + host + ':{server_port}';\n"
        "})();\n"
    )


def create_client_app(settings: Settings | None = None, *, api_url: str | None = None) -> FastAPI:
    """Create the frontend app serving /, /admin, /welcome and /static/*."""
    resolved = settings if settings is not None else load_settings()
    configured_url = api_url if api_url is not None else os.environ.get("HYBRID_CAPTCHA_API_URL") or resolved.client.api_url
    explicit_api = configured_url.strip().rstrip("/")
    backend_url = explicit_api or f"http://127.0.0.1:{resolved.server.port}"

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        setup_server_logs()
        logger.info("Ready: this client uses the API server at %s", backend_url)
        yield

    client_app = FastAPI(
        title="Hybrid CAPTCHA Client", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )

    @client_app.middleware("http")
    async def security_headers_middleware(request: Request, call_next) -> Response:
        response: Response = await call_next(request)
        is_static = request.url.path.startswith("/static/")
        apply_security_headers(response, no_store=not is_static, csp_mode="static" if is_static else "html")
        return response

    @client_app.exception_handler(StarletteHTTPException)
    async def unknown_route_handler(request: Request, exc: StarletteHTTPException) -> Response:
        if exc.status_code == 404 and not request.url.path.startswith("/static/"):
            return render_error(request, "not_found", 404)
        return await http_exception_handler(request, exc)

    @client_app.get("/", response_class=HTMLResponse)
    def client_index(request: Request) -> HTMLResponse:
        return render(request, "index")

    @client_app.get("/admin", response_class=HTMLResponse)
    def client_admin(request: Request) -> HTMLResponse:
        return render(request, "admin")

    @client_app.get("/welcome", response_class=HTMLResponse)
    def client_welcome(request: Request) -> HTMLResponse:
        if not {resolved.session.cookie_name, resolved.user_auth.cookie_name} <= request.cookies.keys():
            return render_error(request, "unauthorized", 401)
        try:
            backend_resp = httpx.get(
                f"{backend_url}/auth/session",
                headers=_forwarded_headers(request),
                timeout=resolved.client.api_timeout_sec,
            )
        except httpx.HTTPError as exc:
            # Access stays closed (401) while the server is away, but the page says why.
            logger.error("API server %s did not answer (%s). Is it running?", backend_url, type(exc).__name__)
            return render_error(request, "unavailable", 401)
        if backend_resp.status_code >= 500:
            logger.error("API server %s answered with error %s", backend_url, backend_resp.status_code)
            return render_error(request, "unavailable", 401)

        try:
            session = backend_resp.json() if backend_resp.status_code == 200 else None
        except ValueError:
            session = None
        if not isinstance(session, dict) or session.get("authenticated") is not True:
            return render_error(request, "unauthorized", 401)
        return render(request, "welcome", username=str(session.get("username") or "user"))

    @client_app.get("/favicon.ico")
    def client_favicon() -> Response:
        return Response(status_code=204)

    @client_app.get("/static/js/client-config.js")
    def client_config_js() -> Response:
        return Response(
            content=_client_config_script(explicit_api, resolved.server.port), media_type="application/javascript"
        )

    client_app.mount("/static", StaticFiles(directory=str(resolved.static_dir)), name="static")
    return client_app


def main() -> None:
    try:
        settings = load_settings()
    except (OSError, ValueError, KeyError) as exc:
        sys.exit(f"Cannot start the client: {exc}")
    parser = argparse.ArgumentParser(description="Start the standalone Hybrid CAPTCHA frontend client.")
    parser.add_argument("--host", default=settings.client.host, help="Bind host (default from config.toml)")
    parser.add_argument("--port", type=int, default=settings.client.port, help="Bind port (default from config.toml)")
    parser.add_argument(
        "--api-url",
        default=None,
        help="Backend API base URL (e.g. http://192.168.1.104:8000). Defaults to current host + server port.",
    )
    args = parser.parse_args()
    app = create_client_app(settings, api_url=args.api_url)
    shown_host = "localhost" if args.host in ("0.0.0.0", "::", "127.0.0.1") else args.host
    print(f"Open http://{shown_host}:{args.port} in a browser", flush=True)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
