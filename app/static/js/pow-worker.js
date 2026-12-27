/* Web Worker for Argon2id Proof-of-Work using local vendored WASM. */

"use strict";

(function () {
  const ARGON2_TYPE_ID = 2;
  const ARGON2_VERSION = 0x13; // v19
  const ARGON2_PARALLELISM = 1;
  const ARGON2_HASH_LEN = 32;
  const SALT_BYTES = 16;

  const existingModule = typeof self !== "undefined" && self.Module ? self.Module : {};
  const priorOnRuntimeInitialized = existingModule.onRuntimeInitialized;
  const priorOnAbort = existingModule.onAbort;

  let resolveRuntime;
  let rejectRuntime;
  const runtimeReady = new Promise(function (resolve, reject) {
    resolveRuntime = resolve;
    rejectRuntime = reject;
  });

  self.Module = Object.assign(existingModule, {
    locateFile:
      existingModule.locateFile ||
      function (path) {
        if (path.endsWith(".wasm")) {
          return "/static/vendor/argon2.wasm";
        }
        return "/static/vendor/" + path;
      },
    onRuntimeInitialized: function () {
      if (typeof priorOnRuntimeInitialized === "function") {
        priorOnRuntimeInitialized();
      }
      resolveRuntime(self.Module);
    },
    onAbort: function (reason) {
      if (typeof priorOnAbort === "function") {
        priorOnAbort(reason);
      }
      rejectRuntime(new Error("Argon2 WASM aborted: " + String(reason)));
    },
  });

  if (typeof importScripts === "function" && !self.Module._argon2_hash_ext) {
    importScripts("/static/vendor/argon2.js");
  }

  if (self.Module && self.Module.calledRun && self.Module._argon2_hash_ext) {
    resolveRuntime(self.Module);
  }

  const encoder = new TextEncoder();

  function nowMs() {
    if (typeof performance !== "undefined" && typeof performance.now === "function") {
      return performance.now();
    }
    return Date.now();
  }

  function parseHexSalt(hex) {
    if (typeof hex !== "string" || hex.length !== SALT_BYTES * 2 || !/^[0-9a-fA-F]+$/.test(hex)) {
      throw new Error("Invalid PoW salt: expected 32-char hex string");
    }
    const out = new Uint8Array(SALT_BYTES);
    for (let i = 0; i < SALT_BYTES; i++) {
      out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
    }
    return out;
  }

  function requireInt(value, name, min, max) {
    if (typeof value !== "number" || !Number.isInteger(value) || value < min || (max !== undefined && value > max)) {
      throw new Error("Invalid PoW parameter: " + name);
    }
    return value;
  }

  function countLeadingZeroBits(bytes, length) {
    let bits = 0;
    for (let i = 0; i < length; i++) {
      const b = bytes[i];
      if (b === 0) {
        bits += 8;
      } else {
        bits += Math.clz32(b) - 24;
        break;
      }
    }
    return bits;
  }

  function solvePow(Module, challengeId, saltBytes, difficulty, memKb, timeCost) {
    const encLen = Module._argon2_encodedlen(
      timeCost,
      memKb,
      ARGON2_PARALLELISM,
      saltBytes.length,
      ARGON2_HASH_LEN,
      ARGON2_TYPE_ID
    );

    const saltPtr = Module._malloc(saltBytes.length + 1);
    const hashPtr = Module._malloc(ARGON2_HASH_LEN);
    const encPtr = Module._malloc(encLen + 1);
    let pwdCap = 256;
    let pwdPtr = Module._malloc(pwdCap);

    if (!saltPtr || !hashPtr || !encPtr || !pwdPtr) {
      if (saltPtr) Module._free(saltPtr);
      if (hashPtr) Module._free(hashPtr);
      if (encPtr) Module._free(encPtr);
      if (pwdPtr) Module._free(pwdPtr);
      throw new Error("Failed to allocate WASM memory for PoW");
    }

    try {
      Module.HEAPU8.set(saltBytes, saltPtr);
      Module.HEAPU8[saltPtr + saltBytes.length] = 0;

      const prefix = challengeId + ":";
      let iter = 0;
      while (true) {
        const nonce = String(iter);
        const pwdBytes = encoder.encode(prefix + nonce);
        if (pwdBytes.length + 1 > pwdCap) {
          Module._free(pwdPtr);
          pwdCap = pwdBytes.length + 64;
          pwdPtr = Module._malloc(pwdCap);
          if (!pwdPtr) {
            throw new Error("Failed to grow WASM password buffer");
          }
        }
        Module.HEAPU8.set(pwdBytes, pwdPtr);
        Module.HEAPU8[pwdPtr + pwdBytes.length] = 0;

        const rc = Module._argon2_hash_ext(
          timeCost,
          memKb,
          ARGON2_PARALLELISM,
          pwdPtr,
          pwdBytes.length,
          saltPtr,
          saltBytes.length,
          hashPtr,
          ARGON2_HASH_LEN,
          encPtr,
          encLen,
          ARGON2_TYPE_ID,
          0,
          0,
          0,
          0,
          ARGON2_VERSION
        );
        if (rc !== 0) {
          let msg = "Argon2id error code " + rc;
          try {
            msg = Module.UTF8ToString(Module._argon2_error_message(rc)) || msg;
          } catch (_err) {}
          throw new Error(msg);
        }

        const digestView = Module.HEAPU8.subarray(hashPtr, hashPtr + ARGON2_HASH_LEN);
        if (countLeadingZeroBits(digestView, ARGON2_HASH_LEN) >= difficulty) {
          return { nonce: nonce, iterations: iter + 1 };
        }
        iter += 1;
      }
    } finally {
      Module._free(pwdPtr);
      Module._free(saltPtr);
      Module._free(hashPtr);
      Module._free(encPtr);
    }
  }

  self.onmessage = async function (event) {
    const data = event && event.data;
    const challengeId = data && (data.challenge_id !== undefined ? data.challenge_id : data.id);
    try {
      if (!data || typeof data !== "object") {
        throw new Error("Invalid PoW task payload");
      }
      if (typeof challengeId !== "string" || challengeId.length === 0) {
        throw new Error("Invalid PoW parameter: challenge_id");
      }
      const saltBytes = parseHexSalt(data.salt);
      const difficulty = requireInt(data.difficulty, "difficulty", 0, ARGON2_HASH_LEN * 8);
      const memKb = requireInt(data.mem_kb !== undefined ? data.mem_kb : 1024, "mem_kb", 8);
      const timeCost = requireInt(data.time_cost !== undefined ? data.time_cost : 1, "time_cost", 1);

      const startedAt = nowMs();
      const Module = await runtimeReady;
      const result = solvePow(Module, challengeId, saltBytes, difficulty, memKb, timeCost);
      const durationMs = Math.max(0, Math.round(nowMs() - startedAt));

      self.postMessage({
        challenge_id: challengeId,
        nonce: result.nonce,
        duration_ms: durationMs,
        iterations: result.iterations,
      });
    } catch (err) {
      self.postMessage({
        challenge_id: typeof challengeId === "string" ? challengeId : null,
        error: err && err.message ? String(err.message) : String(err),
      });
    }
  };
})();
