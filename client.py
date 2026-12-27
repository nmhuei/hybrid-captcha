"""Standalone Frontend Client server for Hybrid CAPTCHA (connects to the backend API server)."""

from __future__ import annotations

import argparse
import json
import os

import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from app.config import Settings, load_settings


def create_client_app(
    settings: Settings | None = None,
    *,
    api_url: str | None = None,
) -> FastAPI:
    """Create a standalone frontend server app serving /, /admin, and /static/*."""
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
    app = create_client_app(settings, api_url=args.api_url)
    print(f"Hybrid CAPTCHA Client -> http://{args.host}:{args.port} (Login: /, Admin: /admin)")
    uvicorn.run(app, host=args.host, port=args.port, access_log=args.access_log)


if __name__ == "__main__":
    main()
