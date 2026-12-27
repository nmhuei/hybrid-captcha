"""Shared pytest fixtures for Hybrid CAPTCHA tests."""

from __future__ import annotations

import random
import socket
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi.testclient import TestClient

from app.config import Settings, load_settings
from app.database import connect, init_db
from app.main import create_app

TEST_ADMIN_PIN = "test-pin-9999"
CHROMIUM_EXECUTABLE = "/usr/bin/chromium"


class FakeClock:
    """Deterministic controllable clock for time-dependent tests."""

    def __init__(self, initial: float = 1_700_000_000.0) -> None:
        self._now = float(initial)

    def __call__(self) -> float:
        return self._now

    def now(self) -> float:
        return self._now

    def set(self, seconds: float) -> float:
        self._now = float(seconds)
        return self._now

    def advance(self, seconds: float) -> float:
        self._now += float(seconds)
        return self._now


class WidgetHarness:
    """Playwright + local Uvicorn helper for T07 widget E2E tests."""

    def __init__(self, *, page, base_url: str, settings: Settings, clock: FakeClock) -> None:
        self.page = page
        self.base_url = base_url
        self.settings = settings
        self.clock = clock
        self.init_requests: list[str] = []
        self.verify_requests: list[dict[str, Any]] = []
        self.external_requests: list[str] = []
        self._stale_worker_ignored: bool = False

        def _on_request(req) -> None:
            url = req.url
            if not url.startswith(self.base_url) and not url.startswith("data:") and not url.startswith("blob:"):
                self.external_requests.append(url)
            if url == f"{self.base_url}/captcha/init" and req.method == "POST":
                self.init_requests.append(url)
            elif url == f"{self.base_url}/captcha/verify" and req.method == "POST":
                try:
                    self.verify_requests.append(req.post_data_json)
                except Exception:
                    self.verify_requests.append({})

        self.page.on("request", _on_request)

    def goto_home(self) -> None:
        self.page.goto(f"{self.base_url}/", wait_until="networkidle")

    def to_image_x(self, client_delta_x: float, rendered_width: float, logical_width: float = 360.0) -> float:
        return float(
            self.page.evaluate(
                "([dx, rw, lw]) => window.HybridCaptcha.toImageX(dx, rw, lw)",
                [client_delta_x, rendered_width, logical_width],
            )
        )

    def click_start(self) -> str:
        self.page.locator(".hc-btn-start").click()
        self.page.wait_for_function(
            "() => document.querySelector('.captcha-widget')?.getAttribute('data-state') === 'ready'",
            timeout=10_000,
        )
        return str(self.page.locator(".captcha-widget").get_attribute("data-challenge-id"))

    def wait_for_pow_ready(self, timeout_ms: int = 15_000) -> None:
        self.page.wait_for_function(
            "() => document.querySelector('.captcha-widget')?.getAttribute('data-pow-ready') === 'true'",
            timeout=timeout_ms,
        )

    def target_x(self, challenge_id: str | None = None) -> float:
        cid = challenge_id or self.page.locator(".captcha-widget").get_attribute("data-challenge-id")
        conn = connect(self.settings.db_path)
        try:
            row = conn.execute("SELECT target_x FROM challenges WHERE id = ?", (cid,)).fetchone()
            assert row is not None, f"Missing challenge {cid}"
            return float(row["target_x"])
        finally:
            conn.close()

    def drag_canvas_to(self, desired_x: float) -> None:
        canvas = self.page.locator(".hc-canvas")
        box = canvas.bounding_box()
        assert box is not None and box["width"] > 0
        current_x = float(self.page.locator(".captcha-widget").get_attribute("data-piece-x") or 0.0)
        start_x = box["x"] + (current_x * box["width"]) / 360.0 + 16.0
        start_y = box["y"] + box["height"] / 2.0
        delta_px = ((desired_x - current_x) * box["width"]) / 360.0
        self.page.mouse.move(start_x, start_y)
        self.page.mouse.down()
        self.page.mouse.move(start_x + delta_px, start_y, steps=8)
        self.page.mouse.up()

    def reset_while_running(self) -> None:
        self.goto_home()
        # Wrap Worker so the first Worker's response is delayed and arrives AFTER reset()
        self.page.evaluate(
            """() => {
                window.__staleWorkerDelivered = false;
                const OrigWorker = window.Worker;
                let workerIdx = 0;
                window.Worker = function(url) {
                    const real = new OrigWorker(url);
                    const idx = ++workerIdx;
                    let wrappedOnMessage = null;
                    Object.defineProperty(this, "onmessage", {
                        get() { return wrappedOnMessage; },
                        set(fn) {
                            wrappedOnMessage = fn;
                            real.onmessage = function(ev) {
                                if (idx === 1) {
                                    window.__staleWorkerMessage = ev.data;
                                    setTimeout(() => {
                                        window.__staleWorkerDelivered = true;
                                        if (wrappedOnMessage) wrappedOnMessage(ev);
                                    }, 150);
                                } else if (wrappedOnMessage) {
                                    wrappedOnMessage(ev);
                                }
                            };
                        }
                    });
                    this.postMessage = (msg) => real.postMessage(msg);
                    this.terminate = () => {
                        // Intentionally still deliver delayed stale event to verify generation+ID guard (RF3)
                        real.terminate();
                        if (idx === 1) {
                            setTimeout(() => {
                                window.__staleWorkerDelivered = true;
                                if (wrappedOnMessage) {
                                    wrappedOnMessage({
                                        data: {
                                            challenge_id: window.__firstChallengeId || "stale-id",
                                            nonce: "999999",
                                            duration_ms: 12,
                                            iterations: 1,
                                        }
                                    });
                                }
                            }, 80);
                        }
                    };
                };
            }"""
        )
        cid1 = self.click_start()
        self.page.evaluate("(cid) => { window.__firstChallengeId = cid; }", cid1)
        # Reset immediately while first worker is still running
        self.page.evaluate("() => window.HybridCaptcha.reset()")
        self.page.wait_for_function(
            "(cid1) => {"
            "  const w = document.querySelector('.captcha-widget');"
            "  return w && w.getAttribute('data-state') === 'ready' && w.getAttribute('data-challenge-id') && w.getAttribute('data-challenge-id') !== cid1;"
            "}",
            arg=cid1,
            timeout=10_000,
        )
        cid2 = self.page.locator(".captcha-widget").get_attribute("data-challenge-id")
        self.page.wait_for_function("() => window.__staleWorkerDelivered === true", timeout=5_000)
        self.wait_for_pow_ready()
        metrics = self.page.evaluate("() => window.HybridCaptcha.getMetrics()")
        self._stale_worker_ignored = (
            cid2 != cid1
            and metrics is not None
            and metrics["challengeId"] == cid2
            and metrics["powReady"] is True
            and self.page.evaluate("() => window.HybridCaptcha.getResponse()") == ""
        )

    def old_worker_result_ignored(self) -> bool:
        return self._stale_worker_ignored


@pytest.fixture
def clock() -> FakeClock:
    """Return a controllable fake clock."""
    return FakeClock()


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """Return a temporary SQLite database path."""
    return tmp_path / "hybrid_captcha_test.db"


@pytest.fixture
def settings(db_path: Path) -> Settings:
    """Return isolated test Settings without reading local .env."""
    return load_settings(
        load_env=False,
        db_path=db_path,
        admin_pin=TEST_ADMIN_PIN,
        session_secret="test-widget-session-secret",
        admin_session_secret="test-admin-session-secret",
    )


@pytest.fixture
def db(settings: Settings, clock: FakeClock) -> sqlite3.Connection:
    """Open and initialize a temporary file-backed SQLite database."""
    conn = connect(settings.db_path)
    init_db(conn, default_mode=settings.default_mode, now=clock())
    try:
        yield conn
    finally:
        conn.close()


@pytest.fixture
def app(settings: Settings):
    """Create a FastAPI app configured with isolated test Settings."""
    return create_app(settings)


@pytest.fixture
def client(app) -> TestClient:
    """Return a FastAPI TestClient wired to the isolated test app."""
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(scope="session")
def _playwright():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        yield pw


@pytest.fixture(scope="session")
def _chromium_browser(_playwright):
    browser = _playwright.chromium.launch(
        executable_path=CHROMIUM_EXECUTABLE,
        headless=True,
        args=["--no-sandbox"],
    )
    try:
        yield browser
    finally:
        browser.close()


@pytest.fixture
def widget(settings: Settings, clock: FakeClock, _chromium_browser) -> WidgetHarness:
    """Spin up a real local Uvicorn server and Playwright page for widget E2E tests."""
    application = create_app(settings, clock=clock)
    application.state.slider_rng = random.Random(42)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    config = uvicorn.Config(
        application,
        host="127.0.0.1",
        port=port,
        log_level="warning",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.monotonic() + 5.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started, "Test Uvicorn server failed to start"

    context = _chromium_browser.new_context(viewport={"width": 1280, "height": 800}, has_touch=True)
    page = context.new_page()
    harness = WidgetHarness(
        page=page,
        base_url=f"http://127.0.0.1:{port}",
        settings=settings,
        clock=clock,
    )
    try:
        yield harness
    finally:
        context.close()
        server.should_exit = True
        thread.join(timeout=5.0)
