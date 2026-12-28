/* Hybrid CAPTCHA Turnstile-style Widget (ARCHITECTURE.md §3.3, RF1, RF3, R10) */

"use strict";

(function (global) {
  var DEFAULT_WIDTH = 360;
  var START_X = 8; // the piece starts a little inside the picture
  var DEFAULT_HEIGHT = 200;
  var WORKER_URL = "/static/js/pow-worker.js";
  var instances = new WeakMap();

  function apiUrl(path) {
    if (typeof global.hybridCaptchaApiUrl === "function") {
      return global.hybridCaptchaApiUrl(path);
    }
    var base = typeof global.HYBRID_CAPTCHA_API_BASE === "string"
      ? global.HYBRID_CAPTCHA_API_BASE.trim().replace(/\/+$/, "")
      : "";
    return base ? base + path : path;
  }

  function toImageX(clientDeltaX, renderedWidth, logicalWidth) {
    var lw = typeof logicalWidth === "number" && logicalWidth > 0 ? logicalWidth : DEFAULT_WIDTH;
    if (typeof renderedWidth !== "number" || renderedWidth <= 0 || !Number.isFinite(clientDeltaX)) {
      return 0;
    }
    return (clientDeltaX * lw) / renderedWidth;
  }

  function clamp(val, min, max) {
    return Math.max(min, Math.min(max, val));
  }

  function resolveContainer(target) {
    if (!target) {
      return document.querySelector(".captcha-widget");
    }
    if (typeof target === "string") {
      return document.querySelector(target);
    }
    return target;
  }

  function loadImage(dataUrl) {
    return new Promise(function (resolve, reject) {
      var img = new Image();
      img.onload = function () {
        resolve(img);
      };
      img.onerror = function () {
        reject(new Error("Failed to decode puzzle image"));
      };
      img.src = dataUrl;
    });
  }

  function createState(container) {
    return {
      container: container,
      generation: 0,
      worker: null,
      cooldownTimer: null,
      tokenTimer: null,
      canResubmit: false,
      stateName: "idle",
      challenge: null,
      bgImg: null,
      pieceImg: null,
      pieceWidth: 64,
      pieceX: 0,
      token: "",
      powNonce: null,
      powReady: false,
      powDurationMs: null,
      powIterations: null,
      powDoneAtMs: null,
      dragStartedAtMs: null,
      dragEndedAtMs: null,
      pendingSubmit: false,
      isDragging: false,
      dragOriginClientX: 0,
      dragOriginPieceX: 0,
      elements: null,
      listeners: [],
    };
  }

  function stopWorker(state) {
    if (state.worker) {
      try {
        state.worker.terminate();
      } catch (_err) {}
      state.worker = null;
    }
  }

  function stopCooldownTimer(state) {
    if (state.cooldownTimer !== null) {
      clearInterval(state.cooldownTimer);
      state.cooldownTimer = null;
    }
  }

  function stopTokenTimer(state) {
    if (state.tokenTimer !== null) {
      clearTimeout(state.tokenTimer);
      state.tokenTimer = null;
    }
  }

  function openModal(state) {
    if (!state.elements) return;
    var el = state.elements;
    if (el.header.parentNode !== el.dialog) {
      el.dialog.insertBefore(el.header, el.stage);
    }
    el.closeBtn.hidden = false;
    el.modal.hidden = false;
  }

  // Restart a short CSS animation on the picture.
  function playEffect(state, name) {
    var stage = state.elements.stage;
    stage.classList.remove("is-right", "is-wrong");
    void stage.offsetWidth;
    if (name) stage.classList.add(name);
  }

  function closeModal(state) {
    clearTimeout(state.closeTimer);
    if (!state.elements) return;
    var el = state.elements;
    playEffect(state, "");
    el.modal.hidden = true;
    el.closeBtn.hidden = true;
    if (el.header.parentNode !== el.box) {
      el.box.insertBefore(el.header, el.modal);
    }
  }

  // Close the solved puzzle and show the "Verified" row.
  function finishVerified(state) {
    if (state.stateName !== "verified") return;
    closeModal(state);
    var el = state.elements;
    el.startBtn.hidden = true;
    el.stage.hidden = true;
    el.track.hidden = true;
    el.header.hidden = false;
    el.resetBtn.hidden = false;
    el.resetBtn.disabled = false;
    el.resetBtn.focus({ preventScroll: true });
  }

  // Closing the window early must not throw away a solved puzzle.
  function dismiss(state) {
    if (state.stateName === "verified") finishVerified(state);
    else cancelToIdle(state);
  }

  function cancelToIdle(state, keepFocus) {
    stopWorker(state);
    stopTokenTimer(state);
    stopCooldownTimer(state);
    state.generation += 1;
    state.challenge = null;
    state.bgImg = null;
    state.pieceImg = null;
    state.token = "";
    state.powNonce = null;
    state.powReady = false;
    state.powDurationMs = null;
    state.powIterations = null;
    state.powDoneAtMs = null;
    state.dragStartedAtMs = null;
    state.dragEndedAtMs = null;
    state.pendingSubmit = false;
    state.isDragging = false;
    state.pieceX = 0;
    syncHiddenInput(state);
    state.container.removeAttribute("data-challenge-id");
    state.container.setAttribute("data-pow-ready", "false");
    state.container.removeAttribute("data-piece-x");
    closeModal(state);
    if (state.elements) {
      state.elements.stage.hidden = true;
      state.elements.track.hidden = true;
      state.elements.header.hidden = true;
      state.elements.startBtn.hidden = false;
      state.elements.startBtn.disabled = false;
      state.elements.canvas.classList.remove("is-dragging");
      if (!keepFocus) state.elements.startBtn.focus();
    }
    setStateName(state, "idle");
    setStatus(state, "", "");
  }

  // Plain wording for a server reason code; api.js holds the list when the page loads it.
  function reasonText(reason, fallback) {
    return typeof window.hybridCaptchaMessage === "function" ? window.hybridCaptchaMessage(reason, fallback) : fallback;
  }

  function setStatus(state, text, variant) {
    if (!state.elements) return;
    var el = state.elements.status;
    el.textContent = text;
    el.hidden = !text;
    el.className = "hc-status" + (variant ? " is-" + variant : "");
    if (state.elements.box) {
      state.elements.box.classList.toggle("is-verified", variant === "success");
    }
    if (state.elements.checkBadge) {
      state.elements.checkBadge.hidden = variant !== "success";
    }
  }

  function setStateName(state, name) {
    state.stateName = name;
    state.container.setAttribute("data-state", name);
    if (state.elements && state.elements.box) {
      state.elements.box.setAttribute("data-state", name);
    }
  }

  function syncHiddenInput(state) {
    if (state.elements && state.elements.tokenInput) {
      state.elements.tokenInput.value = state.token || "";
    }
  }

  function syncSliderThumb(state) {
    if (!state.elements || !state.challenge) return;
    var maxX = Math.max(START_X + 1, state.challenge.width - state.pieceWidth);
    var ratio = clamp((state.pieceX - START_X) / (maxX - START_X), 0, 1);
    var track = state.elements.track;
    var thumb = state.elements.thumb;
    var trackW = track.clientWidth || 300;
    var thumbW = thumb.offsetWidth || 34;
    var usable = Math.max(1, trackW - thumbW - 4);
    thumb.style.left = Math.round(2 + ratio * usable) + "px";
    thumb.setAttribute("aria-valuenow", String(Math.round(state.pieceX)));
    thumb.setAttribute("aria-valuemax", String(maxX));
    state.container.setAttribute("data-piece-x", String(state.pieceX));
  }

  function drawCanvas(state) {
    if (!state.elements || !state.challenge || !state.bgImg || !state.pieceImg) return;
    var canvas = state.elements.canvas;
    var ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(state.bgImg, 0, 0, state.challenge.width, state.challenge.height);
    ctx.save();
    ctx.shadowColor = "rgba(0, 0, 0, 0.55)";
    ctx.shadowBlur = 8;
    ctx.shadowOffsetY = 3;
    ctx.drawImage(state.pieceImg, state.pieceX, state.challenge.y);
    ctx.restore();
    syncSliderThumb(state);
  }

  function startPowWorker(state, challenge, gen) {
    stopWorker(state);
    state.powNonce = null;
    state.powReady = false;
    state.powDurationMs = null;
    state.powIterations = null;
    state.powDoneAtMs = null;
    state.container.setAttribute("data-pow-ready", "false");

    if (typeof Worker === "undefined") {
      setStatus(state, "Web Worker unsupported.", "error");
      return;
    }

    var worker = new Worker(WORKER_URL);
    state.worker = worker;

    worker.onmessage = function (event) {
      var msg = event && event.data ? event.data : {};
      if (
        gen !== state.generation ||
        !state.challenge ||
        state.challenge.challenge_id !== challenge.challenge_id ||
        (msg.challenge_id !== undefined && msg.challenge_id !== challenge.challenge_id)
      ) {
        return;
      }

      stopWorker(state);

      if (msg.error) {
        state.pendingSubmit = false;
        setStateName(state, "error");
        setStatus(state, "Verification error.", "error");
        return;
      }

      state.powNonce = String(msg.nonce);
      state.powDurationMs = typeof msg.duration_ms === "number" ? msg.duration_ms : null;
      state.powIterations = typeof msg.iterations === "number" ? msg.iterations : null;
      state.powDoneAtMs = performance.now();
      state.powReady = true;
      state.container.setAttribute("data-pow-ready", "true");

      if (state.pendingSubmit) {
        state.pendingSubmit = false;
        submitVerification(state, gen);
      }
    };

    worker.onerror = function () {
      if (gen !== state.generation) return;
      stopWorker(state);
      state.pendingSubmit = false;
      setStateName(state, "error");
      setStatus(state, "Verification failed.", "error");
    };

    worker.postMessage({
      challenge_id: challenge.challenge_id,
      salt: challenge.pow.salt,
      difficulty: challenge.pow.difficulty,
      mem_kb: challenge.pow.mem_kb,
      time_cost: challenge.pow.time_cost,
    });
  }

  function setInteractiveLocked(state, locked) {
    if (!state.elements) return;
    state.elements.thumb.disabled = locked;
    state.elements.canvas.classList.toggle("is-locked", locked);
  }

  async function submitVerification(state, gen) {
    if (gen !== state.generation || !state.challenge) return;
    if (!state.powReady || state.powNonce === null) {
      state.pendingSubmit = true;
      setStateName(state, "waiting_pow");
      setInteractiveLocked(state, true);
      setStatus(state, "Verifying...", "warn");
      return;
    }

    state.canResubmit = false;
    setStateName(state, "verifying");
    setInteractiveLocked(state, true);
    setStatus(state, "Verifying...", "");

    try {
      var res = await fetch(apiUrl("/captcha/verify"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify({
          challenge_id: state.challenge.challenge_id,
          x: state.pieceX,
          pow_nonce: state.powNonce,
        }),
      });
      if (gen !== state.generation) return;

      var body = {};
      try {
        body = await res.json();
      } catch (_err) {}

      if (res.ok && body.verified === true) {
        state.token = String(body.token || "");
        syncHiddenInput(state);
        if (typeof body.snap_x === "number" && Number.isFinite(body.snap_x)) {
          state.pieceX = body.snap_x;
          drawCanvas(state);
        }
        state.container.setAttribute("data-piece-x", String(state.pieceX));
        setStateName(state, "verified");
        setInteractiveLocked(state, true);
        setStatus(state, "Verified", "success");
        // Let the piece light up in place before the window closes.
        playEffect(state, "is-right");
        state.closeTimer = setTimeout(function () {
          finishVerified(state);
        }, matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 650);
        // "Verified" must not stay on screen once the server no longer accepts the token.
        stopTokenTimer(state);
        if (body.expires_in > 0) {
          state.tokenTimer = setTimeout(function () {
            cancelToIdle(state, true);
          }, body.expires_in * 1000);
        }
        state.container.dispatchEvent(
          new CustomEvent("hybrid-captcha:verified", { detail: { token: state.token } })
        );
        return;
      }

      if (res.ok && body.verified === false) {
        var reason = body.reason || "retry_slider";

        if (reason === "retry_slider") {
          setStateName(state, "ready");
          setInteractiveLocked(state, false);
          setStatus(state, "Try again.", "error");
          playEffect(state, "is-wrong");
          return;
        }

        if (reason === "retry_pow") {
          setStateName(state, "ready");
          setInteractiveLocked(state, false);
          setStatus(state, "Try again.", "error");
          startPowWorker(state, state.challenge, gen);
          return;
        }

        setStateName(state, "error");
        setInteractiveLocked(state, true);
        openModal(state);
        if (state.elements) {
          state.elements.stage.hidden = true;
          state.elements.track.hidden = true;
          state.elements.header.hidden = false;
          state.elements.resetBtn.hidden = false;
          state.elements.resetBtn.disabled = false;
        }
        setStatus(state, "This puzzle has expired. Try a new one.", "error");
        return;
      }

      setStateName(state, "error");
      setInteractiveLocked(state, true);
      openModal(state);
      if (state.elements) {
        state.elements.stage.hidden = true;
        state.elements.track.hidden = true;
        state.elements.header.hidden = false;
        state.elements.resetBtn.hidden = false;
      }
      setStatus(state, reasonText(body.reason, "Verification failed."), "error");
    } catch (_err) {
      if (gen !== state.generation) return;
      // The puzzle is still valid: let the user send the same answer again.
      state.canResubmit = true;
      setStateName(state, "ready");
      setInteractiveLocked(state, false);
      setStatus(state, "Network error. Try again.", "error");
    }
  }

  function startCooldown(state, retryAfterSec, gen) {
    stopCooldownTimer(state);
    var remaining = Math.max(1, Math.ceil(Number(retryAfterSec) || 1));
    setStateName(state, "cooldown");
    closeModal(state);
    if (state.elements) {
      state.elements.startBtn.disabled = true;
      state.elements.startBtn.hidden = true;
      state.elements.header.hidden = false;
      state.elements.resetBtn.hidden = true;
      state.elements.resetBtn.disabled = true;
      state.elements.stage.hidden = true;
      state.elements.track.hidden = true;
    }

    function updateCountdown() {
      if (gen !== state.generation) {
        stopCooldownTimer(state);
        return;
      }
      if (remaining <= 0) {
        stopCooldownTimer(state);
        setStateName(state, "idle");
        closeModal(state);
        if (state.elements) {
          state.elements.startBtn.hidden = false;
          state.elements.startBtn.disabled = false;
          state.elements.header.hidden = true;
          state.elements.resetBtn.hidden = false;
          state.elements.resetBtn.disabled = false;
        }
        setStatus(state, "", "");
        return;
      }
      setStatus(state, "Please wait " + remaining + "s", "warn");
      remaining -= 1;
    }

    updateCountdown();
    state.cooldownTimer = setInterval(updateCountdown, 1000);
  }

  async function executeChallenge(state) {
    stopWorker(state);
    stopTokenTimer(state);
    state.canResubmit = false;
    state.isDragging = false;
    clearTimeout(state.closeTimer);
    if (state.elements) playEffect(state, "");
    stopCooldownTimer(state);

    state.generation += 1;
    var gen = state.generation;
    state.challenge = null;
    state.bgImg = null;
    state.pieceImg = null;
    state.token = "";
    state.powNonce = null;
    state.powReady = false;
    state.powDurationMs = null;
    state.powIterations = null;
    state.powDoneAtMs = null;
    state.dragStartedAtMs = null;
    state.dragEndedAtMs = null;
    state.pendingSubmit = false;
    state.pieceX = 0;
    syncHiddenInput(state);
    state.container.removeAttribute("data-challenge-id");
    state.container.setAttribute("data-pow-ready", "false");

    setStateName(state, "loading");
    openModal(state);
    if (state.elements) {
      state.elements.startBtn.hidden = false;
      state.elements.startBtn.disabled = true;
      state.elements.header.hidden = false;
      state.elements.stage.hidden = true;
      state.elements.track.hidden = true;
      state.elements.resetBtn.hidden = false;
      state.elements.resetBtn.disabled = false;
    }
    setStatus(state, "Loading...", "");
    state.elements.closeBtn.focus({ preventScroll: true });

    try {
      var res = await fetch(apiUrl("/captcha/init"), {
        method: "POST",
        credentials: "include",
      });
      if (gen !== state.generation) return;

      var body = {};
      try {
        body = await res.json();
      } catch (_err) {}

      if (res.status === 429) {
        startCooldown(state, body.retry_after || 1, gen);
        return;
      }

      if (!res.ok) {
        setStateName(state, "error");
        closeModal(state);
        if (state.elements) {
          state.elements.startBtn.hidden = true;
          state.elements.startBtn.disabled = false;
          state.elements.header.hidden = false;
          state.elements.resetBtn.hidden = false;
          state.elements.resetBtn.disabled = false;
          state.elements.stage.hidden = true;
          state.elements.track.hidden = true;
        }
        setStatus(state, reasonText(body.reason, "Unable to load verification."), "error");
        return;
      }

      var imgs = await Promise.all([loadImage(body.bg_image), loadImage(body.piece_image)]);
      if (gen !== state.generation) return;

      state.challenge = body;
      state.bgImg = imgs[0];
      state.pieceImg = imgs[1];
      state.pieceWidth = imgs[1].width || 64;
      state.pieceX = START_X;
      state.container.setAttribute("data-challenge-id", body.challenge_id);

      openModal(state);
      if (state.elements) {
        state.elements.canvas.width = body.width || DEFAULT_WIDTH;
        state.elements.canvas.height = body.height || DEFAULT_HEIGHT;
        state.elements.header.hidden = false;
        state.elements.stage.hidden = false;
        state.elements.track.hidden = false;
        state.elements.startBtn.hidden = false;
        state.elements.startBtn.disabled = true;
      }

      setStateName(state, "ready");
      setInteractiveLocked(state, false);
      drawCanvas(state);
      setStatus(state, "Fit the puzzle piece", "");
      state.elements.thumb.focus({ preventScroll: true });
      startPowWorker(state, body, gen);
    } catch (_err) {
      if (gen !== state.generation) return;
      setStateName(state, "error");
      closeModal(state);
      if (state.elements) {
        state.elements.startBtn.hidden = true;
        state.elements.startBtn.disabled = false;
        state.elements.header.hidden = false;
        state.elements.resetBtn.hidden = false;
      }
      setStatus(state, "Network error. Try again.", "error");
    }
  }

  function buildDom(state) {
    var root = state.container;
    root.innerHTML = "";

    var box = document.createElement("div");
    box.className = "hc-box";

    var startBtn = document.createElement("button");
    startBtn.type = "button";
    startBtn.className = "hc-btn hc-btn-start";

    var checkboxBox = document.createElement("span");
    checkboxBox.className = "hc-checkbox";
    checkboxBox.setAttribute("aria-hidden", "true");

    var startLabel = document.createElement("span");
    startLabel.className = "hc-start-label";
    startLabel.textContent = "Verify you are human";

    startBtn.appendChild(checkboxBox);
    startBtn.appendChild(startLabel);

    var header = document.createElement("div");
    header.className = "hc-header";
    header.hidden = true;

    var statusWrap = document.createElement("div");
    statusWrap.className = "hc-status-wrap";

    var checkBadge = document.createElement("span");
    checkBadge.className = "hc-check-badge";
    checkBadge.setAttribute("aria-hidden", "true");
    checkBadge.textContent = "\u2713";
    checkBadge.hidden = true;

    var status = document.createElement("div");
    status.className = "hc-status";
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    status.hidden = true;

    statusWrap.appendChild(checkBadge);
    statusWrap.appendChild(status);

    var headerActions = document.createElement("div");
    headerActions.className = "hc-header-actions";

    var resetBtn = document.createElement("button");
    resetBtn.type = "button";
    resetBtn.className = "hc-btn hc-btn-reset";
    resetBtn.textContent = "\u21bb";
    resetBtn.setAttribute("aria-label", "New puzzle");

    var closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "hc-btn hc-btn-close";
    closeBtn.textContent = "\u00d7";
    closeBtn.setAttribute("aria-label", "Close");
    closeBtn.hidden = true;

    headerActions.appendChild(resetBtn);
    headerActions.appendChild(closeBtn);

    header.appendChild(statusWrap);
    header.appendChild(headerActions);

    var modal = document.createElement("div");
    modal.className = "hc-modal";
    modal.hidden = true;

    var dialog = document.createElement("div");
    dialog.className = "hc-dialog";
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");
    dialog.setAttribute("aria-label", "Security verification");

    var stage = document.createElement("div");
    stage.className = "hc-stage";
    stage.hidden = true;

    var canvas = document.createElement("canvas");
    canvas.className = "hc-canvas";
    canvas.width = DEFAULT_WIDTH;
    canvas.height = DEFAULT_HEIGHT;
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", "Puzzle image");
    stage.appendChild(canvas);

    var track = document.createElement("div");
    track.className = "hc-slider-track";
    track.hidden = true;

    var hint = document.createElement("span");
    hint.className = "hc-slider-hint";
    hint.textContent = "Slide to fit";

    var thumb = document.createElement("button");
    thumb.type = "button";
    thumb.className = "hc-slider-thumb";
    thumb.textContent = "\u203a";
    thumb.setAttribute("role", "slider");
    thumb.setAttribute("aria-label", "Puzzle slider position");
    thumb.setAttribute("aria-valuemin", String(START_X));
    thumb.setAttribute("aria-valuemax", String(DEFAULT_WIDTH));
    thumb.setAttribute("aria-valuenow", "0");

    track.appendChild(hint);
    track.appendChild(thumb);

    dialog.appendChild(stage);
    dialog.appendChild(track);
    modal.appendChild(dialog);

    var tokenInput = document.createElement("input");
    tokenInput.type = "hidden";
    tokenInput.name = "captcha_token";
    tokenInput.value = "";

    box.appendChild(startBtn);
    box.appendChild(header);
    box.appendChild(modal);
    box.appendChild(tokenInput);
    root.appendChild(box);

    state.elements = {
      box: box,
      header: header,
      checkBadge: checkBadge,
      startBtn: startBtn,
      resetBtn: resetBtn,
      closeBtn: closeBtn,
      modal: modal,
      dialog: dialog,
      stage: stage,
      canvas: canvas,
      track: track,
      thumb: thumb,
      status: status,
      tokenInput: tokenInput,
    };

    function bind(el, type, fn, opts) {
      el.addEventListener(type, fn, opts);
      state.listeners.push({ el: el, type: type, fn: fn, opts: opts });
    }

    function beginDrag(clientX, fromTrack) {
      if (state.stateName !== "ready" || !state.challenge) return;
      state.isDragging = true;
      state.dragOriginClientX = clientX;
      state.dragOriginPieceX = state.pieceX;
      if (state.dragStartedAtMs === null) {
        state.dragStartedAtMs = performance.now();
      }
      state.elements.canvas.classList.add("is-dragging");
      if (fromTrack) {
        state._dragWidth = Math.max(
          1,
          (state.elements.track.clientWidth || DEFAULT_WIDTH) - (state.elements.thumb.offsetWidth || 34) - 4
        );
        state._dragLogicalSpan = Math.max(1, state.challenge.width - state.pieceWidth - START_X);
      } else {
        state._dragWidth = state.elements.canvas.getBoundingClientRect().width || DEFAULT_WIDTH;
        state._dragLogicalSpan = state.challenge.width;
      }
    }

    function moveDrag(clientX) {
      if (!state.isDragging || state.stateName !== "ready" || !state.challenge) return;
      var deltaPx = clientX - state.dragOriginClientX;
      var deltaLogical = toImageX(deltaPx, state._dragWidth, state._dragLogicalSpan);
      var maxX = Math.max(START_X, state.challenge.width - state.pieceWidth);
      state.pieceX = clamp(state.dragOriginPieceX + deltaLogical, START_X, maxX);
      drawCanvas(state);
    }

    function endDrag() {
      if (!state.isDragging) return;
      state.isDragging = false;
      state.elements.canvas.classList.remove("is-dragging");
      // A tap that did not move the piece is not an answer.
      var moved = Math.abs(state.pieceX - state.dragOriginPieceX) >= 1;
      if (state.stateName === "ready" && state.challenge && (moved || state.canResubmit)) {
        state.dragEndedAtMs = performance.now();
        submitVerification(state, state.generation);
      }
    }

    // The browser took the gesture away (scroll, call, gesture bar): keep the piece, send nothing.
    function cancelDrag() {
      state.isDragging = false;
      state.elements.canvas.classList.remove("is-dragging");
    }

    bind(startBtn, "click", function () {
      executeChallenge(state);
    });

    bind(resetBtn, "click", function () {
      executeChallenge(state);
    });

    bind(closeBtn, "click", function () {
      dismiss(state);
    });

    bind(modal, "click", function (ev) {
      if (ev.target === modal) {
        dismiss(state);
      }
    });

    bind(global, "keydown", function (ev) {
      if (!state.elements || modal.hidden) return;
      if (ev.key === "Tab") {
        // Keep Tab within the puzzle while the login form is covered.
        var first = resetBtn.hidden || resetBtn.disabled ? closeBtn : resetBtn;
        var last = track.hidden || thumb.disabled ? closeBtn : thumb;
        if (!dialog.contains(document.activeElement) ||
            document.activeElement === (ev.shiftKey ? first : last)) {
          ev.preventDefault();
          (ev.shiftKey ? last : first).focus();
        }
      } else if (ev.key === "Escape") {
        ev.preventDefault();
        dismiss(state);
      }
    });

    if (typeof PointerEvent !== "undefined") {
      bind(canvas, "pointerdown", function (ev) {
        if (ev.button !== undefined && ev.button !== 0) return;
        beginDrag(ev.clientX, false);
      });
      bind(thumb, "pointerdown", function (ev) {
        if (ev.button !== undefined && ev.button !== 0) return;
        beginDrag(ev.clientX, true);
      });
      bind(global, "pointermove", function (ev) {
        moveDrag(ev.clientX);
      });
      bind(global, "pointerup", endDrag);
      bind(global, "pointercancel", cancelDrag);
    } else {
      bind(canvas, "mousedown", function (ev) {
        beginDrag(ev.clientX, false);
      });
      bind(thumb, "mousedown", function (ev) {
        beginDrag(ev.clientX, true);
      });
      bind(global, "mousemove", function (ev) {
        moveDrag(ev.clientX);
      });
      bind(global, "mouseup", endDrag);
    }

    bind(thumb, "keydown", function (ev) {
      if (state.stateName !== "ready" || !state.challenge) return;
      var maxX = Math.max(START_X, state.challenge.width - state.pieceWidth);
      var step = ev.shiftKey ? 10 : 1;
      if (ev.key === "ArrowRight") {
        ev.preventDefault();
        if (state.dragStartedAtMs === null) state.dragStartedAtMs = performance.now();
        state.pieceX = clamp(state.pieceX + step, START_X, maxX);
        drawCanvas(state);
      } else if (ev.key === "ArrowLeft") {
        ev.preventDefault();
        if (state.dragStartedAtMs === null) state.dragStartedAtMs = performance.now();
        state.pieceX = clamp(state.pieceX - step, START_X, maxX);
        drawCanvas(state);
      } else if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        if (state.pieceX === START_X) return;
        state.dragEndedAtMs = performance.now();
        submitVerification(state, state.generation);
      }
    });
  }

  function render(target) {
    var container = resolveContainer(target);
    if (!container) return null;
    if (instances.has(container)) {
      remove(container);
    }
    var state = createState(container);
    instances.set(container, state);
    setStateName(state, "idle");
    buildDom(state);

    if (container.getAttribute("data-mode") === "auto") {
      executeChallenge(state);
    }
    return container;
  }

  function execute(target) {
    var container = resolveContainer(target);
    if (!container) return Promise.resolve();
    var state = instances.get(container);
    if (!state) {
      render(container);
      state = instances.get(container);
    }
    return executeChallenge(state);
  }

  function reset(target) {
    var container = resolveContainer(target);
    if (!container) return Promise.resolve();
    var state = instances.get(container);
    if (!state) {
      render(container);
      state = instances.get(container);
    }
    return executeChallenge(state);
  }

  function getResponse(target) {
    var container = resolveContainer(target);
    if (!container) return "";
    var state = instances.get(container);
    return state ? state.token || "" : "";
  }

  function clearToken(target) {
    var container = resolveContainer(target);
    if (!container) return;
    var state = instances.get(container);
    if (!state) return;
    cancelToIdle(state, true);
  }

  function getMetrics(target) {
    var container = resolveContainer(target);
    if (!container) return null;
    var state = instances.get(container);
    if (!state) return null;
    var extraWaitMs = null;
    if (state.powDoneAtMs !== null && state.dragEndedAtMs !== null) {
      extraWaitMs = Math.max(0, Math.round(state.powDoneAtMs - state.dragEndedAtMs));
    }
    var dragDurationMs =
      state.dragStartedAtMs !== null && state.dragEndedAtMs !== null
        ? Math.max(0, Math.round(state.dragEndedAtMs - state.dragStartedAtMs))
        : null;
    return {
      challengeId: state.challenge ? state.challenge.challenge_id : null,
      state: state.stateName,
      powReady: state.powReady,
      powDurationMs: state.powDurationMs,
      powIterations: state.powIterations,
      dragDurationMs: dragDurationMs,
      extraWaitMs: extraWaitMs,
    };
  }

  function remove(target) {
    var container = resolveContainer(target);
    if (!container) return;
    var state = instances.get(container);
    if (!state) return;
    state.generation += 1;
    stopWorker(state);
    stopCooldownTimer(state);
    stopTokenTimer(state);
    for (var i = 0; i < state.listeners.length; i++) {
      var l = state.listeners[i];
      l.el.removeEventListener(l.type, l.fn, l.opts);
    }
    state.listeners = [];
    container.innerHTML = "";
    container.removeAttribute("data-state");
    container.removeAttribute("data-challenge-id");
    container.removeAttribute("data-pow-ready");
    container.removeAttribute("data-piece-x");
    instances.delete(container);
  }

  global.HybridCaptcha = {
    render: render,
    execute: execute,
    reset: reset,
    getResponse: getResponse,
    clearToken: clearToken,
    getMetrics: getMetrics,
    remove: remove,
    toImageX: toImageX,
  };

  function autoRenderAll() {
    var nodes = document.querySelectorAll(".captcha-widget");
    for (var i = 0; i < nodes.length; i++) {
      if (!instances.has(nodes[i])) {
        render(nodes[i]);
      }
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", autoRenderAll);
  } else {
    autoRenderAll();
  }
})(window);
