"use strict";

(function (global) {
  function normalizeBase(raw) {
    return typeof raw === "string" ? raw.trim().replace(/\/+$/, "") : "";
  }

  global.hybridCaptchaApiUrl = function (path) {
    var base = normalizeBase(global.HYBRID_CAPTCHA_API_BASE);
    return base ? base + path : path;
  };
})(window);
