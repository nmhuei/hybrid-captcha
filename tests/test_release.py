"""Release verification tests: offline run, benchmark smoke, pipeline SVG sync, and secret hygiene (T11)."""

from __future__ import annotations

import random
import socket
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import pytest
import uvicorn

from app.config import BASE_DIR
from app.main import create_app
from tests import benchmark
from tests.conftest import TEST_ADMIN_PIN


@dataclass(frozen=True)
class OfflineRunResult:
    """Observed outcomes from running the full app with external network blocked."""

    form_accepted: bool
    external_requests: list[str]
    docs_loaded: bool
    admin_loaded: bool


@pytest.fixture
def offline_run(settings, clock, _chromium_browser) -> OfflineRunResult:
    """Boot local Uvicorn server and execute /, /admin, /docs in Chromium with external URLs blocked."""
    application = create_app(settings, clock=clock)
    application.state.slider_rng = random.Random(42)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    server = uvicorn.Server(
        uvicorn.Config(application, host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.monotonic() + 5.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started, "Release test server failed to start"

    base_url = f"http://127.0.0.1:{port}"
    external_requests: list[str] = []

    context = _chromium_browser.new_context(viewport={"width": 1280, "height": 800})
    page = context.new_page()

    def intercept_route(route):
        url = route.request.url
        parsed = urlparse(url)
        if parsed.scheme in ("http", "https") and parsed.hostname not in ("127.0.0.1", "localhost"):
            external_requests.append(url)
            route.abort()
            return
        route.continue_()

    context.route("**/*", intercept_route)

    try:
        # 1. Load / without auto-init, solve slider + PoW, and submit form
        page.goto(f"{base_url}/", wait_until="networkidle")
        assert page.locator(".captcha-widget").get_attribute("data-state") == "idle"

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

        from app.database import connect

        conn = connect(settings.db_path)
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
        delta_px = (target_x * box["width"]) / 360.0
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
        form_accepted = (
            "welcome to try my captcha website"
            in page.locator("#welcome-heading").inner_text().lower()
        )
        page.click("#logout-btn")
        page.wait_for_url(f"{base_url}/", timeout=10_000)

        # 2. Load /admin offline and sign in
        page.goto(f"{base_url}/admin", wait_until="networkidle")
        page.fill("#admin-pin", TEST_ADMIN_PIN)
        page.click("#admin-login-btn")
        page.wait_for_function(
            "() => !document.getElementById('admin-dashboard').hidden",
            timeout=10_000,
        )
        admin_loaded = not page.locator("#admin-dashboard").is_hidden()

        # 3. Load /docs offline and confirm Swagger UI renders from local vendor assets
        page.goto(f"{base_url}/docs", wait_until="networkidle")
        page.wait_for_function(
            "() => Boolean(document.querySelector('#swagger-ui .topbar, #swagger-ui .information-container'))",
            timeout=10_000,
        )
        docs_loaded = page.locator("#swagger-ui").count() == 1

        return OfflineRunResult(
            form_accepted=form_accepted,
            external_requests=external_requests,
            docs_loaded=docs_loaded,
            admin_loaded=admin_loaded,
        )
    finally:
        context.close()
        server.should_exit = True
        thread.join(timeout=5.0)


def test_offline_release(offline_run):
    assert offline_run.form_accepted
    assert offline_run.external_requests == []
    assert offline_run.docs_loaded
    assert offline_run.admin_loaded


def test_pipeline_svg_synced_with_spec():
    svg_text = (BASE_DIR / "docs" / "pipeline.svg").read_text(encoding="utf-8")
    assert "Session + IP" not in svg_text
    assert "hc_session" in svg_text
    assert "300s / 300s / 180s" in svg_text
    assert "Chọn mức" in svg_text


def test_benchmark_measure_smoke():
    sample = benchmark.measure("Easy", device="test-ci", warmup=1, runs=3)
    assert sample.mode == "Easy"
    assert sample.warmup_runs == 1
    assert sample.measured_runs == 3
    assert sample.p50_ms >= 0.0
    assert sample.p95_ms >= sample.p50_ms
    assert 0.0 <= sample.qc_retry_rate <= 1.0
    assert 0.0 <= sample.failure_rate <= 1.0
    assert sample.pow_verify_p50_ms >= 0.0


def test_readme_and_secret_hygiene():
    readme = (BASE_DIR / "README.md").read_text(encoding="utf-8")
    assert "uvicorn app.main:app --host 0.0.0.0 --port 8000" in readme
    assert "R10" in readme
    assert "Partially satisfied" in readme or "đáp ứng một phần" in readme
    assert "3178 / 3178" in readme
    assert TEST_ADMIN_PIN not in readme

    evidence = (BASE_DIR / "docs" / "EVIDENCE_SUMMARY.md").read_text(encoding="utf-8")
    assert "3178 / 3178" in evidence
    assert "pending" in evidence.lower()
    assert "blocked" in evidence.lower()
    assert TEST_ADMIN_PIN not in evidence

    for name in ("easy_sample.png", "medium_sample.png", "hard_sample.png"):
        sample_path = BASE_DIR / "docs" / "evidence" / name
        assert sample_path.exists() and sample_path.stat().st_size > 1000

    # Ensure production app files & docs never contain test PIN or placeholder-unsafe strings
    for folder in (BASE_DIR / "app", BASE_DIR / "docs"):
        for path in folder.rglob("*"):
            if not path.is_file() or path.suffix not in {".py", ".html", ".js", ".css", ".svg", ".md"}:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            assert TEST_ADMIN_PIN not in text, f"Test PIN leaked into {path}"
