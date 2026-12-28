"""Playwright E2E tests for the Hybrid CAPTCHA widget and Demo Login page (T07)."""

from __future__ import annotations

from pathlib import Path

ARTIFACT_SCREENSHOT = Path(
    "/tmp/hybrid_captcha_widget_demo.png"
)


def test_resize_and_reset(widget):
    widget.goto_home()
    assert widget.to_image_x(60, 180) == 120
    widget.reset_while_running()
    assert widget.old_worker_result_ignored()


def test_lazy_init_on_load_and_click_plus_remove(widget):
    widget.goto_home()
    assert widget.init_requests == []
    assert widget.external_requests == []
    assert widget.page.locator(".captcha-widget").get_attribute("data-state") == "idle"

    cid = widget.click_start()
    assert cid
    assert len(widget.init_requests) == 1
    assert widget.page.locator(".hc-modal").is_visible()
    assert widget.page.locator(".hc-dialog").get_attribute("role") == "dialog"
    widget.wait_for_pow_ready()
    assert widget.external_requests == []

    # Capture screenshot of active Demo Login + Hybrid Slider widget
    ARTIFACT_SCREENSHOT.parent.mkdir(parents=True, exist_ok=True)
    widget.page.screenshot(path=str(ARTIFACT_SCREENSHOT), full_page=True)
    assert ARTIFACT_SCREENSHOT.is_file() and ARTIFACT_SCREENSHOT.stat().st_size > 10_000

    # remove() cleans DOM & attributes; render() restores idle state without calling /captcha/init
    widget.page.evaluate("() => window.HybridCaptcha.remove()")
    assert widget.page.locator(".captcha-widget").get_attribute("data-state") is None
    assert widget.page.locator(".hc-box").count() == 0

    widget.page.evaluate("() => window.HybridCaptcha.render()")
    assert widget.page.locator(".captcha-widget").get_attribute("data-state") == "idle"
    assert len(widget.init_requests) == 1


def test_mobile_scaled_canvas_preserves_precision_rf1(widget):
    widget.page.set_viewport_size({"width": 320, "height": 640})
    widget.goto_home()
    cid = widget.click_start()
    widget.wait_for_pow_ready()

    canvas_width = widget.page.evaluate(
        "() => document.querySelector('.hc-canvas').getBoundingClientRect().width"
    )
    assert canvas_width < 320.0, f"Expected scaled mobile canvas width < 320, got {canvas_width}"

    target = widget.target_x(cid)
    widget.drag_canvas_to(target)

    widget.page.wait_for_function(
        "() => document.querySelector('.captcha-widget')?.getAttribute('data-state') === 'verified'",
        timeout=10_000,
    )
    assert len(widget.verify_requests) == 1
    submitted_x = widget.verify_requests[0]["x"]
    assert abs(submitted_x - target) <= 2.0
    token = widget.page.evaluate("() => window.HybridCaptcha.getResponse()")
    assert isinstance(token, str) and len(token) >= 32


def test_completion_orders_slider_first_and_worker_first(widget):
    # Order A: Slider released BEFORE Worker finishes -> waiting_pow -> auto-verifies
    widget.goto_home()
    widget.page.evaluate(
        """() => {
            const OrigWorker = window.Worker;
            window.Worker = function(url) {
                const real = new OrigWorker(url);
                let wrapped = null;
                Object.defineProperty(this, "onmessage", {
                    get() { return wrapped; },
                    set(fn) {
                        wrapped = fn;
                        real.onmessage = function(ev) {
                            setTimeout(() => { if (wrapped) wrapped(ev); }, 1500);
                        };
                    }
                });
                this.postMessage = (m) => real.postMessage(m);
                this.terminate = () => real.terminate();
            };
        }"""
    )
    cid1 = widget.click_start()
    target1 = widget.target_x(cid1)
    widget.drag_canvas_to(target1)

    state_after_release = widget.page.locator(".captcha-widget").get_attribute("data-state")
    assert state_after_release == "waiting_pow"
    assert len(widget.verify_requests) == 0

    widget.page.wait_for_function(
        "() => document.querySelector('.captcha-widget')?.getAttribute('data-state') === 'verified'",
        timeout=15_000,
    )
    assert len(widget.verify_requests) == 1

    # Order B: Worker finishes BEFORE Slider released
    widget.page.evaluate("() => window.HybridCaptcha.reset()")
    widget.page.wait_for_function(
        "(cid1) => {"
        "  const w = document.querySelector('.captcha-widget');"
        "  return w && w.getAttribute('data-state') === 'ready' && w.getAttribute('data-challenge-id') !== cid1;"
        "}",
        arg=cid1,
        timeout=10_000,
    )
    cid2 = widget.page.locator(".captcha-widget").get_attribute("data-challenge-id")
    widget.wait_for_pow_ready()
    target2 = widget.target_x(cid2)
    widget.drag_canvas_to(target2)
    widget.page.wait_for_function(
        "() => document.querySelector('.captcha-widget')?.getAttribute('data-state') === 'verified'",
        timeout=10_000,
    )


def test_retry_slider_timeout_rate_limit_and_form_submit(widget):
    widget.goto_home()
    cid = widget.click_start()
    widget.wait_for_pow_ready()
    target = widget.target_x(cid)

    # 1. Wrong slider position -> retry_slider banner, keeps state ready
    wrong_x = 10.0 if target > 60.0 else target + 45.0
    widget.drag_canvas_to(wrong_x)
    widget.page.wait_for_function(
        "() => (document.querySelector('.hc-status')?.textContent || '').includes('Try again.')",
        timeout=10_000,
    )
    status_text = widget.page.locator(".hc-status").inner_text()
    assert status_text == "Try again."
    assert "left" not in status_text.lower()
    assert widget.page.locator(".captcha-widget").get_attribute("data-state") == "ready"
    assert widget.page.evaluate("() => window.HybridCaptcha.getResponse()") == ""

    # 2. Correct slider position -> verified + snap_x + real POST /submit
    widget.drag_canvas_to(target)
    widget.page.wait_for_function(
        "() => document.querySelector('.captcha-widget')?.getAttribute('data-state') === 'verified'",
        timeout=10_000,
    )
    widget.page.locator(".hc-modal").wait_for(state="hidden")  # closes after a short success effect
    assert widget.page.locator(".hc-stage").is_hidden()
    assert widget.page.locator(".hc-slider-track").is_hidden()
    assert widget.page.locator(".hc-check-badge").is_visible()
    snapped_x = float(widget.page.locator(".captcha-widget").get_attribute("data-piece-x"))
    assert snapped_x == target

    widget.page.fill("#username", "alice")
    widget.page.fill("#password", "password123")
    widget.page.click("#login-submit-btn")
    widget.page.wait_for_url("**/welcome", timeout=10_000)
    assert "welcome to try my captcha website" in widget.page.locator("#welcome-heading").inner_text().lower()
    assert "signed in as alice" in widget.page.locator("#welcome-user").inner_text().lower()

    # Log out back to / before testing expired challenge reset
    widget.page.click("#logout-btn")
    widget.page.wait_for_url(f"{widget.base_url}/", timeout=10_000)
    widget.page.locator(".hc-btn-start").click()
    widget.page.wait_for_function(
        "() => document.querySelector('.captcha-widget')?.getAttribute('data-state') === 'ready'",
        timeout=10_000,
    )
    cid2 = widget.page.locator(".captcha-widget").get_attribute("data-challenge-id")
    widget.wait_for_pow_ready()
    widget.clock.advance(200)
    widget.drag_canvas_to(widget.target_x(cid2))
    widget.page.wait_for_function(
        "() => document.querySelector('.captcha-widget')?.getAttribute('data-state') === 'error'",
        timeout=10_000,
    )
    assert widget.page.locator(".hc-modal").is_visible()
    assert widget.page.locator(".hc-stage").is_hidden()
    assert widget.page.locator(".hc-slider-track").is_hidden()
    assert "expired" in widget.page.locator(".hc-status").inner_text().lower()

    # 4. Simulated 429 cooldown response shows cooldown state and countdown message with modal closed
    widget.page.route(
        "**/captcha/init",
        lambda route: route.fulfill(
            status=429,
            content_type="application/json",
            body='{"reason":"rate_limit_exceeded","retry_after":45}',
        ),
    )
    widget.page.locator(".hc-btn-reset").click()
    widget.page.wait_for_function(
        "() => document.querySelector('.captcha-widget')?.getAttribute('data-state') === 'cooldown'",
        timeout=5_000,
    )
    assert widget.page.locator(".hc-modal").is_hidden()
    assert widget.page.locator(".hc-stage").is_hidden()
    assert "45s" in widget.page.locator(".hc-status").inner_text()


def test_popup_modal_close_escape_and_backdrop(widget):
    widget.goto_home()
    assert widget.page.locator(".hc-modal").is_hidden()

    # 1. Close via × button cancels worker and returns to idle
    widget.click_start()
    assert widget.page.locator(".hc-modal").is_visible()
    widget.page.locator(".hc-btn-close").click()
    assert widget.page.locator(".hc-modal").is_hidden()
    assert widget.page.locator(".captcha-widget").get_attribute("data-state") == "idle"

    # 2. Close via Escape key returns to idle
    widget.click_start()
    assert widget.page.locator(".hc-modal").is_visible()
    widget.page.keyboard.press("Escape")
    assert widget.page.locator(".hc-modal").is_hidden()
    assert widget.page.locator(".captcha-widget").get_attribute("data-state") == "idle"

    # 3. Close via clicking modal backdrop returns to idle
    widget.click_start()
    assert widget.page.locator(".hc-modal").is_visible()
    widget.page.locator(".hc-modal").click(position={"x": 4, "y": 4})
    assert widget.page.locator(".hc-modal").is_hidden()
    assert widget.page.locator(".captcha-widget").get_attribute("data-state") == "idle"


def test_accessibility_keyboard_focus_labels_and_touch_r10(widget):
    widget.goto_home()

    # Verify semantic form labels, ARIA attributes, and accessible focus controls
    assert widget.page.locator("label[for='username']").is_visible()
    assert widget.page.locator("label[for='password']").is_visible()
    assert widget.page.locator("#hybrid-captcha-widget").get_attribute("aria-labelledby") == "captcha-label"
    assert widget.page.locator(".hc-btn-start").is_visible()

    cid = widget.click_start()
    widget.wait_for_pow_ready()

    thumb = widget.page.locator(".hc-slider-thumb")
    assert thumb.get_attribute("role") == "slider"
    assert thumb.get_attribute("aria-label")
    assert widget.page.locator(".hc-btn-reset").get_attribute("aria-label") == "New puzzle"
    assert widget.page.locator(".hc-status").get_attribute("aria-live") == "polite"

    # Focus slider thumb and solve solely via keyboard (Shift+ArrowRight / ArrowRight / Enter)
    thumb.focus()
    assert widget.page.evaluate("() => document.activeElement?.classList.contains('hc-slider-thumb')")

    target = round(widget.target_x(cid))
    tens = target // 10
    ones = target % 10
    for _ in range(tens):
        widget.page.keyboard.press("Shift+ArrowRight")
    for _ in range(ones):
        widget.page.keyboard.press("ArrowRight")
    widget.page.keyboard.press("Enter")

    widget.page.wait_for_function(
        "() => document.querySelector('.captcha-widget')?.getAttribute('data-state') === 'verified'",
        timeout=10_000,
    )

    # Touch interaction on mobile viewport
    widget.page.set_viewport_size({"width": 375, "height": 667})
    widget.page.locator(".hc-btn-reset").click()
    widget.page.wait_for_function(
        "(oldId) => {"
        "  const w = document.querySelector('.captcha-widget');"
        "  return w && w.getAttribute('data-state') === 'ready' && w.getAttribute('data-challenge-id') !== oldId;"
        "}",
        arg=cid,
        timeout=10_000,
    )
    cid2 = widget.page.locator(".captcha-widget").get_attribute("data-challenge-id")
    widget.wait_for_pow_ready()
    target2 = widget.target_x(cid2)

    canvas = widget.page.locator(".hc-canvas")
    box = canvas.bounding_box()
    assert box is not None
    start_x = box["x"] + 15.0
    start_y = box["y"] + box["height"] / 2.0
    end_x = start_x + (target2 * box["width"]) / 360.0

    # Dispatch touch-type pointer events matching mobile touch screens
    widget.page.evaluate(
        "([sx, ex, y]) => {"
        "  const c = document.querySelector('.hc-canvas');"
        "  c.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, clientX: sx, clientY: y, pointerType: 'touch', button: 0 }));"
        "  window.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, clientX: (sx + ex) / 2, clientY: y, pointerType: 'touch' }));"
        "  window.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, clientX: ex, clientY: y, pointerType: 'touch' }));"
        "  window.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, clientX: ex, clientY: y, pointerType: 'touch' }));"
        "}",
        [start_x, end_x, start_y],
    )
    widget.page.wait_for_function(
        "() => document.querySelector('.captcha-widget')?.getAttribute('data-state') === 'verified'",
        timeout=10_000,
    )


def _wait_state(widget, state: str) -> None:
    widget.page.wait_for_function(
        "s => document.querySelector('.captcha-widget')?.getAttribute('data-state') === s", arg=state, timeout=10_000
    )


def test_solved_puzzle_survives_early_close_and_new_puzzle_stays_open(widget):
    widget.goto_home()
    cid = widget.click_start()
    widget.wait_for_pow_ready()
    widget.drag_canvas_to(widget.target_x(cid))
    _wait_state(widget, "verified")
    widget.page.keyboard.press("Escape")
    assert widget.page.locator(".hc-modal").is_hidden()
    assert widget.page.evaluate("() => window.HybridCaptcha.getResponse()") != ""

    widget.page.locator(".hc-btn-reset").click()
    _wait_state(widget, "ready")
    cid = widget.page.locator(".captcha-widget").get_attribute("data-challenge-id")
    widget.wait_for_pow_ready()
    widget.drag_canvas_to(widget.target_x(cid))
    _wait_state(widget, "verified")
    # A new puzzle asked for during the success effect is not closed by the old timer.
    widget.page.evaluate("() => document.querySelector('.hc-btn-reset').click()")
    _wait_state(widget, "ready")
    widget.page.wait_for_timeout(900)
    assert widget.page.locator(".hc-modal").is_visible()


def test_sign_in_and_sign_out_show_a_floating_message(widget):
    page = widget.page
    page.set_viewport_size({"width": 1280, "height": 800})
    widget.goto_home()
    page.locator("#username").fill("alice")
    page.locator("#password").fill("secret")
    cid = widget.click_start()
    widget.wait_for_pow_ready()
    widget.drag_canvas_to(widget.target_x(cid))
    _wait_state(widget, "verified")
    page.locator(".hc-modal").wait_for(state="hidden")

    def message_is_above_the_card(selector: str, card: str, text: str) -> None:
        box = page.locator(selector + ".is-visible")
        box.wait_for()
        assert box.inner_text() == text
        # Measured at once: the card is still sliding in and must not drag the message along.
        message, panel = box.bounding_box(), page.locator(card).bounding_box()
        assert message["y"] + message["height"] <= panel["y"]

    page.locator("#login-submit-btn").click()
    page.wait_for_url("**/welcome")
    message_is_above_the_card("#welcome-result", ".welcome-card", "Signed in successfully.")
    page.locator("#welcome-result").wait_for(state="hidden", timeout=6_000)
    page.locator("#logout-btn").click()
    message_is_above_the_card("#login-result", ".card", "Signed out successfully.")
