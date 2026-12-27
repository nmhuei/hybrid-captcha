"use strict";

(function (global) {
  function normalizeBase(raw) {
    return typeof raw === "string" ? raw.trim().replace(/\/+$/, "") : "";
  }

  global.hybridCaptchaApiUrl = function (path) {
    var base = normalizeBase(global.HYBRID_CAPTCHA_API_BASE);
    return base ? base + path : path;
  };

  // Text shown to people for the reason codes the server returns.
  var MESSAGES = {
    invalid_pin: "Wrong PIN. Please try again.",
    unauthorized: "Your session has expired. Please sign in again.",
    invalid_session: "Your session has expired. Please verify again.",
    invalid_or_expired_token: "The verification has expired. Please verify again.",
    challenge_unavailable: "This puzzle has expired. Please try a new one.",
    puzzle_generation_failed: "The puzzle could not be loaded. Please try again.",
    rate_limit_exceeded: "Too many attempts. Please wait a moment and try again.",
    forbidden_origin: "This page is not allowed to send that request.",
    server_error: "Something went wrong on the server. Please try again.",
    validation_error: "Some details are not valid. Please check and try again."
  };

  global.hybridCaptchaMessage = function (reason, fallback) {
    return Object.prototype.hasOwnProperty.call(MESSAGES, reason) ? MESSAGES[reason] : fallback;
  };
})(window);
