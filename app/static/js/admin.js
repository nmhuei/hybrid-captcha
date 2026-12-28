/* Hybrid CAPTCHA Admin Mode Selector (ARCHITECTURE.md §3.2 & §7, D3, D5) */

"use strict";

(function () {
  var loginCard = document.getElementById("admin-login-card");
  var dashboard = document.getElementById("admin-dashboard");
  var loginForm = document.getElementById("admin-login-form");
  var pinInput = document.getElementById("admin-pin");
  var loginBtn = document.getElementById("admin-login-btn");
  var loginResult = document.getElementById("admin-login-result");

  var configForm = document.getElementById("admin-config-form");
  var presetOptions = document.getElementById("preset-options");
  var saveBtn = document.getElementById("admin-save-btn");
  var configResult = document.getElementById("admin-config-result");
  var logoutBtn = document.getElementById("admin-logout-btn");

  var lockoutTimer = null;

  function apiUrl(path) {
    return typeof window.hybridCaptchaApiUrl === "function"
      ? window.hybridCaptchaApiUrl(path)
      : path;
  }

  async function drainResponse(res) {
    try {
      if (res && !res.bodyUsed) {
        await res.text();
      }
    } catch (_err) {}
  }

  function showMessage(el, ok, msg) {
    window.hybridCaptchaNotice.show(el, ok, msg);
  }

  function stopLockoutTimer() {
    if (lockoutTimer !== null) {
      clearInterval(lockoutTimer);
      lockoutTimer = null;
    }
  }

  function showLoginGate(message, ok) {
    loginCard.hidden = false;
    dashboard.hidden = true;
    loginBtn.disabled = lockoutTimer !== null;
    showMessage(configResult, true, "");
    if (message) {
      showMessage(loginResult, ok === true, message);
    } else {
      showMessage(loginResult, true, "");
    }
  }

  function showDashboard() {
    stopLockoutTimer();
    loginBtn.disabled = false;
    loginCard.hidden = true;
    dashboard.hidden = false;
    showMessage(loginResult, true, "");
  }

  function startLockoutCountdown(retryAfterSec) {
    stopLockoutTimer();
    var remaining = Math.max(1, Math.ceil(Number(retryAfterSec) || 1));
    loginBtn.disabled = true;

    function tick() {
      if (remaining <= 0) {
        stopLockoutTimer();
        loginBtn.disabled = false;
        showMessage(loginResult, true, "");
        return;
      }
      var text = "Too many failed PIN attempts. Try again in " + (remaining >= 60 ? Math.floor(remaining / 60) + ":" + String(remaining % 60).padStart(2, "0") : remaining + "s") + ".";
      if (loginResult.classList.contains("is-error")) loginResult.textContent = text;
      else showMessage(loginResult, false, text);
      remaining -= 1;
    }

    tick();
    lockoutTimer = setInterval(tick, 1000);
  }

  function renderPresetOptions(supported, activePreset) {
    var list = Array.isArray(supported) && supported.length > 0
      ? supported
      : ["Easy", "Medium", "Hard", "Adaptive"];
    presetOptions.innerHTML = "";
    for (var i = 0; i < list.length; i++) {
      var name = String(list[i]);
      var label = document.createElement("label");
      label.className = "preset-option";

      var radio = document.createElement("input");
      radio.type = "radio";
      radio.name = "preset";
      radio.value = name;
      radio.checked = name === activePreset;

      var span = document.createElement("span");
      span.textContent = name;

      label.appendChild(radio);
      label.appendChild(span);
      presetOptions.appendChild(label);
    }
  }

  async function loadConfig() {
    var cfgRes = await fetch(apiUrl("/admin/config"), { credentials: "include" });
    if (cfgRes.status === 401 || cfgRes.status === 403) {
      await drainResponse(cfgRes);
      showLoginGate("");
      return false;
    }
    if (!cfgRes.ok) {
      await drainResponse(cfgRes);
      showDashboard();
      showMessage(configResult, false, "Failed to load admin configuration (HTTP " + cfgRes.status + ").");
      return false;
    }

    var cfg = await cfgRes.json();
    showDashboard();
    var currentPreset = cfg.preset || cfg.current_preset || "Easy";
    var supported = cfg.supported_presets || cfg.supported_modes || cfg.presets;
    renderPresetOptions(supported, currentPreset);
    return true;
  }

  loginForm.addEventListener("submit", async function (ev) {
    ev.preventDefault();
    var pin = pinInput.value;
    if (!pin) {
      showMessage(loginResult, false, "Please enter the administrator PIN.");
      return;
    }

    loginBtn.disabled = true;
    try {
      var res = await fetch(apiUrl("/admin/session"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify({ pin: pin }),
      });
      pinInput.value = "";

      var body = {};
      try {
        body = await res.json();
      } catch (_err) {}

      if (res.status === 429) {
        startLockoutCountdown(body.retry_after || 1);
        return;
      }

      if (res.ok && body.ok === true) {
        if (await loadConfig()) {
          showMessage(configResult, true, "Signed in as administrator.");
        } else if (dashboard.hidden) {
          showLoginGate("Your browser did not keep the sign-in. Please allow cookies and try again.");
        }
        return;
      }

      loginBtn.disabled = false;
      showMessage(loginResult, false, window.hybridCaptchaMessage(body.reason, "Unable to sign in. Please try again."));
      pinInput.focus();
    } catch (_err) {
      loginBtn.disabled = false;
      showMessage(loginResult, false, "Network error during admin sign-in.");
    }
  });

  // An old message no longer applies once the PIN is edited; the lockout countdown stays.
  pinInput.addEventListener("input", function () {
    if (lockoutTimer === null) showMessage(loginResult, true, "");
  });

  // A saved message is about the previous choice.
  configForm.addEventListener("change", function () {
    showMessage(configResult, true, "");
  });

  configForm.addEventListener("submit", async function (ev) {
    ev.preventDefault();
    var checked = configForm.querySelector('input[name="preset"]:checked');
    if (!checked) {
      showMessage(configResult, false, "Please select a mode.");
      return;
    }

    saveBtn.disabled = true;
    try {
      var res = await fetch(apiUrl("/admin/config"), {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify({ preset: checked.value }),
      });

      if (res.status === 401 || res.status === 403) {
        await drainResponse(res);
        showLoginGate("Admin session expired. Please sign in again.");
        return;
      }

      var body = {};
      try {
        body = await res.json();
      } catch (_err) {}

      if (res.ok) {
        var saved = body.preset || checked.value;
        showMessage(configResult, true, "Difficulty saved: " + saved);
      } else {
        showMessage(configResult, false, window.hybridCaptchaMessage(body.reason, "Failed to save mode (HTTP " + res.status + ")."));
      }
    } catch (_err) {
      showMessage(configResult, false, "Network error while saving mode.");
    } finally {
      saveBtn.disabled = false;
    }
  });

  logoutBtn.addEventListener("click", async function () {
    try {
      var res = await fetch(apiUrl("/admin/session"), {
        method: "DELETE",
        credentials: "include",
      });
      await drainResponse(res);
    } catch (_err) {}
    showLoginGate("Signed out successfully.", true);
  });

  document.addEventListener("DOMContentLoaded", function () {
    loadConfig().catch(function () {
      showLoginGate("");
    });
  });
})();
