"""Standalone Frontend Client server for Hybrid CAPTCHA (connects to the backend API server)."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from app.config import Settings, load_settings

_DIM = "\x1b[90m"
_CYAN = "\x1b[36m"
_GREEN = "\x1b[32m"
_YELLOW = "\x1b[33m"
_RESET = "\x1b[0m"


def _get_client_logger() -> logging.Logger:
    log = logging.getLogger("hybrid_captcha.client")
    log.setLevel(logging.INFO)
    log.propagate = False
    if not log.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        log.addHandler(handler)
    return log


def format_client_page_line(
    path: str,
    client_ip: str,
    status_code: int,
    elapsed_ms: float,
    *,
    use_color: bool = False,
) -> str:
    """Format a compact single-line client navigation log entry."""
    ts = time.strftime("%H:%M:%S")
    page = f"{path:<9}"[:9]
    ip = f"{client_ip:<15}"[:15]
    if use_color:
        st_color = _GREEN if status_code < 400 else _YELLOW
        return (
            f"{_DIM}{ts}{_RESET} {_CYAN}PAGE{ _RESET} {page} "
            f"{ip} {st_color}{status_code}{_RESET} {_DIM}({elapsed_ms:.1f}ms){_RESET}"
        )
    return f"{ts} PAGE {page} {ip} {status_code} ({elapsed_ms:.1f}ms)"


def create_client_app(
    settings: Settings | None = None,
    *,
    api_url: str | None = None,
) -> FastAPI:
    """Create a standalone frontend server app serving /, /admin, /welcome, and /static/*."""
    resolved = settings if settings is not None else load_settings()
    templates_dir = resolved.base_dir / "app" / "templates"
    index_html = (templates_dir / "index.html").read_text(encoding="utf-8")
    admin_html = (templates_dir / "admin.html").read_text(encoding="utf-8")
    welcome_html = (templates_dir / "welcome.html").read_text(encoding="utf-8")

    explicit_api = (
        api_url
        if api_url is not None
        else (os.environ.get("HYBRID_CAPTCHA_API_URL") or resolved.client.api_url)
    ).strip().rstrip("/")

    client_app = FastAPI(title="Hybrid CAPTCHA Client", docs_url=None, redoc_url=None, openapi_url=None)
    client_logger = _get_client_logger()
    use_color = bool(getattr(sys.stderr, "isatty", lambda: False)())

    @client_app.middleware("http")
    async def log_page_requests(request: Request, call_next):
        t0 = time.perf_counter()
        response = await call_next(request)
        if request.url.path in ("/", "/admin", "/welcome"):
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            ip = request.client.host if request.client else "-"
            client_logger.info(
                format_client_page_line(
                    request.url.path,
                    ip,
                    response.status_code,
                    elapsed_ms,
                    use_color=use_color,
                )
            )
        return response

    @client_app.get("/", response_class=HTMLResponse)
    def client_index() -> HTMLResponse:
        return HTMLResponse(content=index_html)

    @client_app.get("/admin", response_class=HTMLResponse)
    def client_admin() -> HTMLResponse:
        return HTMLResponse(content=admin_html)

    @client_app.get("/welcome", response_class=HTMLResponse)
    def client_welcome() -> HTMLResponse:
        return HTMLResponse(content=welcome_html)

    @client_app.get("/favicon.ico")
    def client_favicon() -> Response:
        return Response(status_code=204)

    @client_app.get("/static/js/client-config.js")
    def client_config_js() -> Response:
        if explicit_api:
            body = f"window.HYBRID_CAPTCHA_API_BASE = {json.dumps(explicit_api)};\n"
        else:
            body = (
                "(function () {\n"
                "  var proto = window.location.protocol || 'http:';\n"
                "  var host = window.location.hostname || '127.0.0.1';\n"
                f"  window.HYBRID_CAPTCHA_API_BASE = proto + '//' + host + ':{resolved.server.port}';\n"
                "})();\n"
            )
        return Response(content=body, media_type="application/javascript")

    client_app.mount(
        "/static",
        StaticFiles(directory=str(resolved.static_dir)),
        name="static",
    )
    return client_app


def main() -> None:
    settings = load_settings()
    parser = argparse.ArgumentParser(description="Start the standalone Hybrid CAPTCHA frontend client.")
    parser.add_argument("--host", default=settings.client.host, help="Bind host (default from config.toml)")
    parser.add_argument("--port", type=int, default=settings.client.port, help="Bind port (default from config.toml)")
    parser.add_argument(
        "--api-url",
        default=None,
        help="Backend API base URL (e.g. http://192.168.1.104:8000). Defaults to current host + server port.",
    )
    parser.add_argument("--access-log", action="store_true", help="Show raw static asset HTTP access logs")
    args = parser.parse_args()
    target = args.api_url or f"port :{settings.server.port} (auto host)"
    print(f"Hybrid CAPTCHA Client  http://{args.host}:{args.port}  ->  API {target}")
    app = create_client_app(settings, api_url=args.api_url)
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        access_log=args.access_log,
        log_level="info" if args.access_log else "warning",
    )


if __name__ == "__main__":
    main()
