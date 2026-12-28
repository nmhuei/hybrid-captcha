"""Cross-browser and LAN E2E tests for Demo Login and Admin dashboards."""

from __future__ import annotations

import random
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from app.config import Settings
from app.database import connect
from app.main import create_app
from tests.conftest import CHROMIUM_EXECUTABLE, TEST_ADMIN_PIN

ADMIN_SCREENSHOT = Path(
    "/tmp/hybrid_captcha_admin_demo.png"
)
FIREFOX_EXECUTABLE = "/usr/bin/firefox"


def _detect_lan_ip() -> str | None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        return None
    finally:
        sock.close()
    return None


@pytest.fixture
def live_server(settings: Settings):
    """Run a real Uvicorn server bound to 0.0.0.0 for localhost + LAN browser testing."""
    application = create_app(settings)
    application.state.slider_rng = random.Random(101)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("0.0.0.0", 0))
    port = sock.getsockname()[1]
    sock.close()

    config = uvicorn.Config(
        application,
        host="0.0.0.0",
        port=port,
        log_level="warning",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.monotonic() + 5.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started, "Live Uvicorn server failed to start"

    try:
        yield {"port": port, "settings": settings, "lan_ip": _detect_lan_ip()}
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


def _read_target_x(db_path: Path, challenge_id: str) -> float:
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT target_x FROM challenges WHERE id = ?", (challenge_id,)).fetchone()
        assert row is not None
        return float(row["target_x"])
    finally:
        conn.close()


def _solve_home_mouse(page, base_url: str, db_path: Path) -> None:
    page.goto(f"{base_url}/", wait_until="networkidle")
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
    target = _read_target_x(db_path, cid)

    canvas = page.locator(".hc-canvas")
    box = canvas.bounding_box()
    assert box is not None and box["width"] > 0
    start_x = box["x"] + 16.0
    start_y = box["y"] + box["height"] / 2.0
    piece_x = float(page.locator(".captcha-widget").get_attribute("data-piece-x") or 0.0)
    delta_px = ((target - piece_x) * box["width"]) / 360.0
    page.mouse.move(start_x, start_y)
    page.mouse.down()
    page.mouse.move(start_x + delta_px, start_y, steps=8)
    page.mouse.up()

    page.wait_for_function(
        "() => document.querySelector('.captcha-widget')?.getAttribute('data-state') === 'verified'",
        timeout=10_000,
    )
    page.fill("#username", "browser-demo")
    page.fill("#password", "browser-pass")
    page.click("#login-submit-btn")
    page.wait_for_url("**/welcome", timeout=10_000)
    assert "welcome to try my captcha website" in page.locator("#welcome-heading").inner_text().lower()
    page.click("#logout-btn")
    page.wait_for_url(f"{base_url}/", timeout=10_000)


def _solve_home_keyboard(page, base_url: str, db_path: Path) -> None:
    page.goto(f"{base_url}/", wait_until="networkidle")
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
    target = round(_read_target_x(db_path, cid))
    thumb = page.locator(".hc-slider-thumb")
    thumb.focus()
    for _ in range(target // 10):
        page.keyboard.press("Shift+ArrowRight")
    for _ in range(target % 10):
        page.keyboard.press("ArrowRight")
    page.keyboard.press("Enter")

    page.wait_for_function(
        "() => document.querySelector('.captcha-widget')?.getAttribute('data-state') === 'verified'",
        timeout=10_000,
    )
    page.fill("#username", "kbd-demo")
    page.fill("#password", "kbd-pass")
    page.click("#login-submit-btn")
    page.wait_for_url("**/welcome", timeout=10_000)
    assert "welcome to try my captcha website" in page.locator("#welcome-heading").inner_text().lower()
    page.click("#logout-btn")
    page.wait_for_url(f"{base_url}/", timeout=10_000)


def _exercise_admin(page, base_url: str, *, capture_screenshot: bool = False) -> None:
    page.goto(f"{base_url}/admin", wait_until="networkidle")
    assert page.locator("#admin-login-card").is_visible()
    page.fill("#admin-pin", TEST_ADMIN_PIN)
    page.click("#admin-login-btn")
    page.wait_for_function(
        "() => document.querySelector('#admin-dashboard')?.hidden === false",
        timeout=10_000,
    )

    # Switch Easy -> Hard -> Adaptive
    for mode in ("Hard", "Adaptive"):
        page.locator(f"input[name='preset'][value='{mode}']").check()
        page.click("#admin-save-btn")
        page.wait_for_function(
            "(m) => (document.querySelector('#admin-config-result')?.textContent || '').includes(m)",
            arg=mode,
            timeout=10_000,
        )

    # Mode-only admin UI: stats/events UI removed; verify GET /admin/stats JSON API remains available
    assert page.locator("#stat-init").count() == 0
    stats_res = page.request.get(f"{base_url}/admin/stats")
    assert stats_res.status == 200
    assert stats_res.json()["total_init"] >= 1

    if capture_screenshot:
        ADMIN_SCREENSHOT.parent.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(ADMIN_SCREENSHOT), full_page=True)
        assert ADMIN_SCREENSHOT.is_file() and ADMIN_SCREENSHOT.stat().st_size > 10_000

    # Logout returns to login gate
    page.click("#admin-logout-btn")
    page.wait_for_function(
        "() => document.querySelector('#admin-login-card')?.hidden === false",
        timeout=10_000,
    )


def test_desktop_chromium_localhost_mouse_keyboard_and_admin(live_server, _chromium_browser) -> None:
    port = live_server["port"]
    db_path = live_server["settings"].db_path
    base_url = f"http://127.0.0.1:{port}"

    ctx = _chromium_browser.new_context(viewport={"width": 1280, "height": 800})
    try:
        page = ctx.new_page()
        _solve_home_mouse(page, base_url, db_path)
        _solve_home_keyboard(page, base_url, db_path)
        _exercise_admin(page, base_url, capture_screenshot=True)
    finally:
        ctx.close()


def test_desktop_chromium_lan_ip_flow(live_server, _chromium_browser) -> None:
    lan_ip = live_server["lan_ip"]
    if not lan_ip:
        pytest.skip("No non-loopback LAN IPv4 detected on host")

    port = live_server["port"]
    db_path = live_server["settings"].db_path
    lan_url = f"http://{lan_ip}:{port}"

    ctx = _chromium_browser.new_context(viewport={"width": 1280, "height": 800})
    try:
        page = ctx.new_page()
        _solve_home_mouse(page, lan_url, db_path)
        _exercise_admin(page, lan_url, capture_screenshot=False)
    finally:
        ctx.close()


def test_desktop_firefox_flow(live_server, _playwright) -> None:
    from playwright.sync_api import Error as PlaywrightError

    if not Path(FIREFOX_EXECUTABLE).exists():
        pytest.skip(f"{FIREFOX_EXECUTABLE} not found")

    port = live_server["port"]
    db_path = live_server["settings"].db_path
    base_url = f"http://127.0.0.1:{port}"

    try:
        browser = _playwright.firefox.launch(
            executable_path=FIREFOX_EXECUTABLE,
            headless=True,
        )
    except PlaywrightError as exc:
        pytest.skip(f"System Firefox cannot launch under Playwright Juggler: {str(exc).splitlines()[0]}")
        return

    try:
        ctx = browser.new_context(viewport={"width": 1280, "height": 800})
        page = ctx.new_page()
        _solve_home_mouse(page, base_url, db_path)
        _exercise_admin(page, base_url, capture_screenshot=False)
        ctx.close()
    finally:
        browser.close()
