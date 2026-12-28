/* Short messages for the person using the page, including ones shown after moving to another page */

"use strict";

(function () {
  var KEY = "notice";
  var SUCCESS_MS = 4000;
  var timers = new WeakMap();

  // Good news leaves by itself; an error stays until the person acts on it.
  function show(el, ok, text) {
    clearTimeout(timers.get(el));
    el.className = "form-result";
    el.textContent = text || "";
    if (!text) return;
    void el.offsetWidth; // replay the entrance when the same message comes again
    el.className = "form-result is-visible " + (ok ? "is-success" : "is-error");
    if (ok) {
      timers.set(el, setTimeout(function () {
        el.classList.remove("is-visible");
      }, SUCCESS_MS));
    }
  }

  function leaveFor(path, ok, text) {
    try {
      sessionStorage.setItem(KEY, JSON.stringify({ path: path, ok: ok, text: text }));
    } catch (_err) {}
  }

  function showArrival(el) {
    try {
      var note = JSON.parse(sessionStorage.getItem(KEY));
      sessionStorage.removeItem(KEY);
      if (note && note.path === window.location.pathname) show(el, note.ok, note.text);
    } catch (_err) {}
  }

  window.hybridCaptchaNotice = { show: show, leaveFor: leaveFor, showArrival: showArrival };
})();
