"""HTML pages shared by the API server and the standalone client."""

from __future__ import annotations

from pathlib import Path

from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent / "templates"))

_ERROR_PAGES: dict[str, dict[str, str]] = {
    "unauthorized": {
        "page": "unauthorized-page",
        "heading": "401 Unauthorized",
        "message": "Please sign in to access this page.",
        "action": "Sign in",
    },
    "not_found": {
        "page": "not-found-page",
        "heading": "Page not found",
        "message": "This address does not exist. Please check the link.",
        "action": "Go to sign in",
    },
    "unavailable": {
        "page": "not-found-page",
        "heading": "Service unavailable",
        "message": "The server is not answering right now. Please try again in a moment.",
        "action": "Back to sign in",
    },
}


def render(request: Request, name: str, status_code: int = 200, **context: str) -> HTMLResponse:
    """Render one of the site's pages."""
    return templates.TemplateResponse(request, f"{name}.html", context, status_code=status_code)


def render_error(request: Request, kind: str, status_code: int) -> HTMLResponse:
    """Render an error page: unauthorized, not_found or unavailable."""
    return render(request, "error", status_code, **_ERROR_PAGES[kind])
