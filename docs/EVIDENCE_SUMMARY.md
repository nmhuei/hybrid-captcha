# Hybrid CAPTCHA — Evidence Summary (E1–E5)

## E1 · Clean Setup & Offline Reproducibility
- Setup, `.env` configuration, offline vendored assets (`swagger-ui-dist@5.36.0` Apache-2.0, `argon2-browser@1.18.0` MIT), `uvicorn app.main:app --host 0.0.0.0 --port 8000`, and LAN phone instructions are documented in [README.md](../README.md).
- Offline verification in `tests/test_release.py::test_offline_release` confirmed `/`, `/admin`, and `/docs` operate with `external_requests == []` under headless Chromium route interception.

## E2 · Requirements Mapping (R01–R10) & Visual Samples

| ID | Requirement | Verification Scope & Evidence | Status / Limitation |
|---|---|---|---|
| R01 | Kerckhoffs | `tests/test_config.py`, `tests/test_release.py`; `.env` excluded in `.gitignore`, `.env.example` uses placeholders only | Pass (design check) |
| R02 | Answer Confidentiality | `tests/test_init.py`, `tests/test_slider.py`; `target_x` absent from `/captcha/init`, failed `/captcha/verify`, and PNG metadata | Pass |
| R03 | Information Disclosure | `tests/test_verify.py`, `tests/test_init.py`, `tests/test_admin.py`; HTTP errors emit `{"reason": "..."}` only, no stack traces | Pass |
| R04 | Unpredictability | `tests/test_slider.py`, `tests/test_pow.py`; production uses `secrets.SystemRandom`, `secrets.token_hex`, `secrets.token_urlsafe` | Pass |
| R05 | Diversity | `tests/test_slider.py`, `tests/test_matrix.py` (`RealImages`: 200 JPGs x 3 presets + 81 edge combos) | Pass (sample diversity; not statistical randomness proof) |
| R06 | Solvability | `tests/test_slider.py`; non-overlapping decoys + std/edge/contrast/ambiguity QC (max 3 retries) | Pass (automated QC; manual blind eye-check pending) |
| R07 | Automatic Verifiability | `tests/test_verify.py`, `tests/test_storage.py`; atomic single-use token issuance & `/submit` consumption (`RF4`, `RF5`) | Pass |
| R08 | Cost Asymmetry | `tests/test_pow.py`, `tests/benchmark.py`; client Argon2id WASM `k=6..11` vs server single-hash verify (`~0.44 ms` p50) | Pass (measured compute cost; no `C_abuse > R_abuse` economic proof) |
| R09 | Difficulty Calibration | `tests/test_init.py`, `tests/benchmark.py`; Easy/Medium/Hard presets & Adaptive 0..100 scoring | Pass (starter config; bot-resistance not empirically claimed) |
| R10 | Accessibility | `tests/test_widget.py`, `tests/test_browsers.py`; labels, `ArrowLeft`/`ArrowRight`/`Shift`/`Enter`, focus ring, `aria-live` | **Partially satisfied** (slider alignment still requires vision) |

### E2 Visual Samples (`dataset/landscape_002.jpg`)
- Easy (`64 px`, `0%` noise, `0` blur, `0` decoys, `±8 px`): [easy_sample.png](evidence/easy_sample.png)
- Medium (`54 px`, `3%` noise, `0.5` blur, `1` decoy, `±5 px`): [medium_sample.png](evidence/medium_sample.png)
- Hard (`44 px`, `6%` noise, `1.0` blur, `2` decoys, `±3 px`): [hard_sample.png](evidence/hard_sample.png)

## E3 · Locked Manifest Coverage (`Manifest Version: 1.0.0`)
From `.venv/bin/python -m tests.coverage_report` (`tests/fixtures/manifest.jsonl` + `tests/fixtures/results.jsonl`):
- **Total Raw Combinations:** `3802`
- **Feasible Cases:** `3238` (`Excluded: 564` with explicit per-case reasons)
- **Automated Cases:** `3178 / 3178` **passed** (`failed=0`, `missing=0`)
  - `AdminCleanup`: `86/86` passed
  - `E2E`: `144/144` passed
  - `QC`: `30/30` passed
  - `Quota`: `792/792` passed
  - `RealImages`: `843/843` passed
  - `Score`: `912/912` passed
  - `Token`: `111/111` passed
  - `Verify`: `260/260` passed
- **Integrity:** `duplicates=0`, `unexpected=0`, `version_mismatches=0`
- **Device Real (`60` manifest cases):** `0/60` manifest cases recorded as passed (`pending=60` overall in `results.jsonl`); honest environment status below:
  - **Desktop Chromium** (`/usr/bin/chromium`, mouse + keyboard + `/admin`, `localhost` & LAN `192.168.1.104`): **PASS** via `tests/test_browsers.py` (`2 passed`) and `tests/test_widget.py` (`6 passed`).
  - **Desktop Firefox** (`/usr/bin/firefox` ESR): **BLOCKED** in automated Playwright (`BrowserType.launch` exits under `-juggler-pipe` because system Firefox ESR lacks Playwright's Juggler patch). Requires manual Firefox check or Playwright-patched Firefox build.
  - **Physical Chrome Android Phone** (over LAN, touch input): **PENDING** — requires a real Android device on the same LAN following the manual verification steps in [README.md](../README.md).

## E4 · Server Benchmark (`tests/benchmark.py`)
Measured with `.venv/bin/python -m tests.benchmark` (`device=server-python3.12`, `warmup=5`, `runs=30`, `time.monotonic()` on shared 30-image pool from `dataset/`):

| Mode | Gen p50 | Gen p95 | QC Retry Rate | Fail Rate | PoW Solve p50 (Python) | PoW Verify p50 (Server) |
|---|---:|---:|---:|---:|---:|---:|
| Easy (`k=6`) | 31.16 ms | 42.54 ms | 13.33% | 0.00% | 13.91 ms | 0.44 ms |
| Medium (`k=7`) | 35.67 ms | 44.57 ms | 13.33% | 0.00% | 58.09 ms | 0.44 ms |
| Hard (`k=8`) | 40.52 ms | 55.48 ms | 23.33% | 0.00% | 96.46 ms | 0.43 ms |
| Adaptive (`k=6..8`) | 36.56 ms | 45.74 ms | 13.33% | 0.00% | 34.54 ms | 0.44 ms |

*(Browser WASM Web Worker PoW timings vary by client CPU/device and are measured separately via `window.HybridCaptcha.getMetrics()` during browser sessions.)*

## E5 · Licenses, Assets & Declared Scope Boundaries
- **Swagger UI:** `swagger-ui-dist@5.36.0` (`Apache-2.0`, [SWAGGER_UI_LICENSE.txt](../app/static/vendor/SWAGGER_UI_LICENSE.txt)).
- **Argon2id WASM:** `argon2-browser@1.18.0` (`MIT`, [ARGON2_LICENSE.txt](../app/static/vendor/ARGON2_LICENSE.txt)).
- **Images:** 200 JPGs in `dataset/` sourced from Kaggle (`arnaud58/landscape-pictures`); verify distribution license before external redistribution.
- **Non-claims:** Demo functionality does not prove human-vs-bot separation, `C_abuse > R_abuse` economic deterrence, or full WCAG accessibility compliance.
