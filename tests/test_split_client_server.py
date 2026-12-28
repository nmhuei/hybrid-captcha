"""Real split Client-Server cross-origin E2E tests (Client :client_port -> Server :server_port)."""

from __future__ import annotations

import random
import socket
import threading
import time
from dataclasses import replace

import uvicorn

from app.config import CorsConfig
from app.database import connect
from app.main import create_app
from client import create_client_app
from tests.conftest import TEST_ADMIN_PIN


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _start_uvicorn(app, port: int):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started
    return server, thread


def test_cors_allows_default_client_port_3000_with_credentials(client):
    for origin in ("http://localhost:3000", "http://127.0.0.1:3000", "http://192.168.1.104:3000"):
        res = client.options(
            "/captcha/init",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type",
            },
        )
        assert res.status_code == 200
        assert res.headers.get("access-control-allow-origin") == origin
        assert res.headers.get("access-control-allow-credentials") == "true"


def test_client_serves_pages_and_assets_cleanly(settings):
    from fastapi.testclient import TestClient

    client_app = create_client_app(settings, api_url="http://127.0.0.1:8000")
    with TestClient(client_app) as tc:
        res_index = tc.get("/")
        assert res_index.status_code == 200
        assert res_index.headers.get("x-frame-options") == "DENY"
        assert res_index.headers.get("x-content-type-options") == "nosniff"
        assert "no-store" in res_index.headers.get("cache-control", "").lower()

        res_welcome = tc.get("/welcome")
        assert res_welcome.status_code == 401
        assert "401 unauthorized" in res_welcome.text.lower()
        assert "welcome to try my captcha website" not in res_welcome.text.lower()
        assert res_welcome.headers.get("x-frame-options") == "DENY"
        assert res_welcome.headers.get("x-content-type-options") == "nosniff"
        assert "no-store" in res_welcome.headers.get("cache-control", "").lower()

        res_admin = tc.get("/admin")
        assert res_admin.status_code == 200
        assert res_admin.headers.get("x-frame-options") == "DENY"
        assert res_admin.headers.get("x-content-type-options") == "nosniff"
        assert "no-store" in res_admin.headers.get("cache-control", "").lower()

        assert tc.get("/static/captcha.js").status_code == 200
        assert tc.get("/favicon.ico").status_code == 204


def test_split_client_connects_to_separate_server_origin(_chromium_browser, settings):
    server_port = _free_port()
    client_port = _free_port()
    assert server_port != client_port

    split_settings = replace(
        settings,
        cors=CorsConfig(
            allow_origins=(f"http://127.0.0.1:{client_port}",),
            allow_origin_regex="",
        ),
    )

    api_app = create_app(split_settings)
    api_app.state.slider_rng = random.Random(77)
    client_app = create_client_app(split_settings, api_url=f"http://127.0.0.1:{server_port}")

    api_srv, api_thread = _start_uvicorn(api_app, server_port)
    cli_srv, cli_thread = _start_uvicorn(client_app, client_port)

    client_url = f"http://127.0.0.1:{client_port}"
    server_url = f"http://127.0.0.1:{server_port}"

    context = _chromium_browser.new_context(viewport={"width": 1100, "height": 820})
    page = context.new_page()
    api_requests: list[str] = []
    page.on("request", lambda req: api_requests.append(req.url) if req.url.startswith(server_url) else None)

    try:
        # 1. Open standalone Client / -> verify challenge against separate Server
        page.goto(f"{client_url}/", wait_until="networkidle")
        page.locator(".hc-btn-start").click()
        page.wait_for_function(
            "() => document.querySelector('.captcha-widget')?.getAttribute('data-state') === 'ready'",
            timeout=10_000,
        )
        cid = page.locator(".captcha-widget").get_attribute("data-challenge-id")
        page.wait_for_function(
            "() => document.querySelector('.captcha-widget')?.getAttribute('data-pow-ready') === 'true'",
            timeout=15_000,
        )

        conn = connect(split_settings.db_path)
        try:
            row = conn.execute("SELECT target_x FROM challenges WHERE id = ?", (cid,)).fetchone()
            assert row is not None
            target_x = float(row["target_x"])
        finally:
            conn.close()

        canvas = page.locator(".hc-canvas")
        box = canvas.bounding_box()
        assert box is not None and box["width"] > 0
        start_x = box["x"] + 20.0
        start_y = box["y"] + box["height"] / 2.0
        piece_x = float(page.locator(".captcha-widget").get_attribute("data-piece-x") or 0.0)
        delta_px = ((target_x - piece_x) * box["width"]) / 360.0
        page.mouse.move(start_x, start_y)
        page.mouse.down()
        page.mouse.move(start_x + delta_px, start_y, steps=8)
        page.mouse.up()

        page.wait_for_function(
            "() => document.querySelector('.captcha-widget')?.getAttribute('data-state') === 'verified'",
            timeout=10_000,
        )
        page.fill("#username", "alice")
        page.fill("#password", "password123")
        page.click("#login-submit-btn")
        page.wait_for_url("**/welcome", timeout=10_000)
        assert "welcome to try my captcha website" in page.locator("#welcome-heading").inner_text().lower()
        page.click("#logout-btn")
        page.wait_for_url(f"{client_url}/", timeout=10_000)

        assert any(u.endswith("/captcha/init") for u in api_requests)
        assert any(u.endswith("/captcha/verify") for u in api_requests)
        assert any(u.endswith("/submit") for u in api_requests)
        assert any(u.endswith("/logout") for u in api_requests)

        welcome_after_logout = page.goto(f"{client_url}/welcome", wait_until="networkidle")
        assert welcome_after_logout is not None
        assert welcome_after_logout.status == 401
        assert "401 unauthorized" in page.content().lower()
        assert "welcome to try my captcha website" not in page.content().lower()

        # 2. Open standalone Client /admin -> sign in, save Hard mode, log out against separate Server
        page.goto(f"{client_url}/admin", wait_until="networkidle")
        page.fill("#admin-pin", TEST_ADMIN_PIN)
        page.click("#admin-login-btn")
        page.wait_for_function(
            "() => document.querySelector('#admin-dashboard')?.hidden === false",
            timeout=10_000,
        )
        page.locator("input[name='preset'][value='Hard']").check()
        page.click("#admin-save-btn")
        page.wait_for_function(
            "() => (document.querySelector('#admin-config-result')?.textContent || '').includes('Hard')",
            timeout=10_000,
        )
        page.click("#admin-logout-btn")
        page.wait_for_function(
            "() => document.querySelector('#admin-login-card')?.hidden === false",
            timeout=10_000,
        )
    finally:
        context.close()
        cli_srv.should_exit = True
        api_srv.should_exit = True
        cli_thread.join(timeout=5.0)
        api_thread.join(timeout=5.0)
