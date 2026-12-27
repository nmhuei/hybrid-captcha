# Hybrid CAPTCHA

**Hybrid CAPTCHA = Hybrid Slider + Adaptive Proof-of-Work + Session Rate Limiting**

A same-origin FastAPI + SQLite demo implementing on-demand Hybrid Slider puzzle generation, parallel browser Argon2id PoW (`Web Worker` + local WASM), session-scoped adaptive risk scoring and rate limiting, a Demo Login form (`/`), an Admin dashboard (`/admin`), and offline Swagger UI (`/docs`).

---

## 1. Architecture & Key Properties

- **Backend:** Python 3.12, FastAPI, Uvicorn (`0.0.0.0:8000`), Pydantic v2, Pillow, `argon2-cffi`, SQLite in WAL mode via `sqlite3` (5 tables, no ORM).
- **Frontend:** Vanilla HTML/CSS/JS, HTML5 Canvas, Web Worker + vendored local Argon2id WASM (`app/static/vendor/argon2.js` + `argon2.wasm`).
- **Offline Runtime:** Zero external CDN calls during runtime. Swagger UI (`swagger-ui-dist@5.36.0`, Apache-2.0) and Argon2id WASM (`argon2-browser@1.18.0`, MIT) are vendored under `app/static/vendor/`.
- **Pipeline & Evidence Docs:**
  - Pipeline diagram: [docs/pipeline.svg](docs/pipeline.svg) (session-scoped `hc_session`, mode selection before quota check, per-preset Token TTL `300s / 300s / 180s`).
  - Detailed E1–E5 evidence & benchmark summary: [docs/EVIDENCE_SUMMARY.md](docs/EVIDENCE_SUMMARY.md).
  - Visual preset samples (`dataset/landscape_002.jpg`): [easy_sample.png](docs/evidence/easy_sample.png), [medium_sample.png](docs/evidence/medium_sample.png), [hard_sample.png](docs/evidence/hard_sample.png).

---

## 2. Setup from Scratch (Offline-Ready)

### Prerequisites
- Python **3.12** (check with `python3.12 --version`)
- Local image dataset in `dataset/` (200 landscape JPG images from [Kaggle Landscape Pictures — arnaud58](https://www.kaggle.com/datasets/arnaud58/landscape-pictures))

### Installation

```bash
cd hybrid_captcha
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
# Optional: install test & benchmark dependencies
.venv/bin/python -m pip install -r requirements-dev.txt
```

### Configuration (`config.toml` & `.env`)

All non-secret settings (Easy/Medium/Hard presets, Argon2id PoW parameters, adaptive scoring thresholds, QC thresholds, retention TTLs, and cookie names) live in [`config.toml`](config.toml) and are loaded via `app/config.py`.

Secrets and local overrides live strictly in `.env` (never committed). Copy `.env.example` to `.env` and configure a local administrator PIN and random signing secrets:

```bash
cp .env.example .env
```

Set `ADMIN_PIN`, `SESSION_SECRET`, and `ADMIN_SESSION_SECRET` inside `.env`. Never commit `.env`, SQLite `*.db*` files, or raw credentials to source control.

---

## 3. Running the Server (Localhost & Trusted LAN)

```bash
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

- **Demo Login & Widget:** `http://127.0.0.1:8000/`
- **Admin Dashboard:** `http://127.0.0.1:8000/admin` (sign in with `ADMIN_PIN` from `.env`)
- **Offline Swagger API Docs:** `http://127.0.0.1:8000/docs`

### Manual Verification on a Phone & Secondary Browsers over Trusted LAN

1. Find the host machine's LAN IP (e.g., `ip -4 addr show`).
2. Ensure firewall allows TCP port `8000` on your local network.
3. Open `http://<HOST_LAN_IP>:8000/` and `http://<HOST_LAN_IP>:8000/admin` in Chrome on Android (touch) or Desktop Firefox (manual check).
4. Test all 4 modes (`Easy`, `Medium`, `Hard`, and `Adaptive` across tiers), verify touch drag/scaling onto the `360 x 200` grid passes `±ε`, and submit the Demo Login form.

---

## 4. Running Tests, Coverage & Benchmarks

```bash
# Run full automated pytest suite
.venv/bin/python -m pytest tests -q

# Summarize locked combinatorial manifest coverage
.venv/bin/python -m tests.coverage_report

# Run server generation & Argon2id PoW benchmark (5 warmup + 30 measured runs per mode)
.venv/bin/python -m tests.benchmark
```

### Latest Verified Summary (Manifest `1.0.0`)
- **Automated Combinatorial Matrix:** `3178 / 3178` passed (`564` contradictions/bounds excluded with explicit reasons; `0` failed, `0` missing).
- **Device Real (`60` manifest cases):** `0/60` marked passed in `results.jsonl` (`pending=60`); Desktop Chromium (`localhost` + LAN `192.168.1.104`) passed in `tests/test_browsers.py`, Desktop system Firefox ESR is `blocked` under Playwright Juggler, and physical Chrome Android phone remains `pending` manual execution on LAN.
- **Server Benchmark (`warmup=5`, `runs=30`):** Easy `31.16ms` p50 / `42.54ms` p95, Medium `35.67ms` p50 / `44.57ms` p95, Hard `40.52ms` p50 / `55.48ms` p95, Adaptive `36.56ms` p50 / `45.74ms` p95 (`0.00%` generation failure rate; server PoW verify `~0.44ms` p50).

---

## 5. Instructor Demo Walkthrough

1. Start Uvicorn (`uvicorn app.main:app --host 0.0.0.0 --port 8000`). Open `/` and confirm `POST /captcha/init` is **not** called on page load.
2. Under `Easy`, click to initialize a challenge, intentionally drag to a wrong position (observe `attempts_left` and `retry_slider`), then drag to the gap and submit the Demo Login form. Note the difference between Challenge TTL (`120s/90s/60s`) and Token TTL (`300s/300s/180s`).
3. Sign in to `/admin`, switch mode to `Hard`, initialize a new challenge on `/`, and observe smaller piece (`44 px`), noise/blur, `2` decoy gaps, tighter tolerance (`±3 px`), and parallel Web Worker PoW completion.
4. Switch mode to `Adaptive`. Use `tests/test_init.py` (with controllable fake clock) to demonstrate score escalation (`0..100`) and cooldown (`429` with `retry_after`), plus a live demo session.
5. Inspect server logs (`hybrid_captcha` logger in the Uvicorn console for `init`, `verify`, `submit`, `rate_limit`, and `admin` events — or query `GET /admin/stats` JSON API when authenticated), log out on `/admin` (`DELETE /admin/session`), and confirm `/admin/config` now returns `401`.
6. Repeat on a mobile device over LAN and compare with recorded benchmark & coverage outputs.

---

## 6. Theoretical Mapping (R01–R10) & Known Limitations

| ID | Requirement | Status / Notes |
|---|---|---|
| R01 | Kerckhoffs | Source & `.env.example` shareable without `.env` PIN, HMAC secrets, or live DB |
| R02 | Answer Confidentiality | `target_x` never exposed on `/captcha/init` or failed `/captcha/verify` or PNG metadata |
| R03 | Information Disclosure | Errors return structured `{"reason": "..."}` only; zero stack traces |
| R04 | Unpredictability | Production RNG uses `secrets.SystemRandom` & `secrets.token_urlsafe`/`token_hex` |
| R05 | Diversity | 200 landscape images x 3 presets x 81 edge masks x randomized coordinates |
| R06 | Solvability | Non-overlapping decoys & contrast/edge/ambiguity QC (max 3 retries) |
| R07 | Automatic Verifiability | Atomic SQLite transactions; max 1 token per challenge; single-use `/submit` |
| R08 | Cost Asymmetry | Client Argon2id WASM PoW (`k=6..11`) vs single server verification hash |
| R09 | Difficulty Calibration | Presets & Adaptive tiering measured via `tests/benchmark.py` (starter parameters, not empirically tuned for bot detection) |
| R10 | Accessibility | **Partially satisfied**: labels, keyboard `ArrowLeft`/`ArrowRight`/`Shift`/`Enter`, focus styles, and `aria-live` status announcements are implemented, while slider alignment remains visual |

### Explicit Scope Boundaries
- **Demo Scope Only:** Demo login does not authenticate real user accounts or store passwords.
- **No Bot-vs-Human Claims:** Passing functional and benchmark tests does **not** prove resistance against automated ML/CV solvers or justify economic `C_abuse > R_abuse` claims without adversarial and economic data.
- **Session-Only Rate Limiting:** Rate limiting uses signed `HttpOnly` cookies (`hc_session`) with no IP counters or browser fingerprinting; clearing cookies starts a fresh session history.
- **Dataset Licensing:** The 200 local images in `dataset/` originate from Kaggle (`arnaud58/landscape-pictures`); verify distribution rights before redistributing outside academic demo use.
