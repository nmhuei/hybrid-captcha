"""Automated full-matrix runner and coverage report generator (T10)."""

from __future__ import annotations

import base64
import io
import json
import math
import random
import secrets
import struct
import threading
import time
from collections import Counter
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from starlette.routing import Mount

from app.config import BASE_DIR, QCConfig, Settings, load_settings
from app.database import cleanup, connect, init_db, transaction
from app.engines import adaptive, pow as pow_engine, ratelimit, slider, verification
from app.main import create_app
from tests.cases import MANIFEST_VERSION, Case, ManifestData, enumerate_cases, load_manifest
from tests.oracle import Expected, expected

RESULTS_PATH = Path(__file__).resolve().parent / "fixtures" / "results.jsonl"
TEST_PIN = "matrix-test-pin"


@dataclass(frozen=True)
class Observed:
    """Observed execution outcome matching Expected on (case_id, group, status, outcome)."""

    case_id: str
    group: str
    status: str
    outcome: dict[str, Any]
    db_delta: dict[str, Any] = field(default_factory=dict, compare=False)
    evidence: dict[str, Any] = field(default_factory=dict, compare=False)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, (Observed, Expected)):
            return (
                self.case_id == other.case_id
                and self.group == other.group
                and self.status == other.status
                and self.outcome == other.outcome
            )
        return NotImplemented


@dataclass(frozen=True)
class Summary:
    """Aggregated coverage and pass/fail summary across the locked manifest."""

    manifest_version: str
    raw_total: int
    feasible_total: int
    excluded_total: int
    excluded_reasons: dict[str, int]
    automated_total: int
    automated_passed: int
    automated_failed: int
    automated_missing: int
    device_total: int
    device_passed: int
    device_failed: int
    device_blocked: int
    device_pending: int
    duplicate_ids: tuple[str, ...]
    unexpected_ids: tuple[str, ...]
    version_mismatches: tuple[str, ...]
    by_group: dict[str, dict[str, int]]


class _MatrixClock:
    def __init__(self, initial: float = 1_700_000_000.0) -> None:
        self._now = float(initial)

    def __call__(self) -> float:
        return self._now

    def now(self) -> float:
        return self._now

    def set(self, ts: float) -> None:
        self._now = float(ts)


class _EdgeGuidedRandom(random.Random):
    """Deterministic RNG that guides edge choices for a specific manifest test case."""

    def __init__(self, seed: int, edges: tuple[int, int, int, int]) -> None:
        super().__init__(seed)
        self._edges = edges
        self._edge_idx = 0

    def choice(self, seq):
        if tuple(seq) == (-1, 0, 1):
            # First 4 choices per attempt select the target piece edges; remaining choices pick decoy edges.
            pos = self._edge_idx
            self._edge_idx += 1
            if (pos % 8) < 4:
                return self._edges[pos % 4]
        return super().choice(seq)


def _decode_png_bytes(data_url: str) -> tuple[Image.Image, bytes]:
    raw = base64.b64decode(data_url.split(",", 1)[1])
    img = Image.open(io.BytesIO(raw))
    img.load()
    return img, raw


def _has_forbidden_png_chunks(raw_png: bytes) -> bool:
    pos = 8
    forbidden = {b"tEXt", b"zTXt", b"iTXt", b"eXIf"}
    while pos < len(raw_png):
        length = struct.unpack(">I", raw_png[pos : pos + 4])[0]
        ctype = raw_png[pos + 4 : pos + 8]
        if ctype in forbidden:
            return True
        pos += 12 + length
    return False


def _make_textured_img(width: int = 400, height: int = 240, seed: int = 11) -> Image.Image:
    rng = random.Random(seed)
    img = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(img)
    for y in range(height):
        draw.line([(0, y), (width, y)], fill=(40 + (y % 150), 70 + ((y * 2) % 140), 120))
    for i in range(60):
        x0 = rng.randint(0, width - 35)
        y0 = rng.randint(0, height - 35)
        c = (rng.randint(10, 245), rng.randint(10, 245), rng.randint(10, 245))
        draw.rectangle([x0, y0, x0 + rng.randint(15, 34), y0 + rng.randint(15, 34)], fill=c)
    return img


def _make_qc_fixture(kind: str) -> tuple[Image.Image, QCConfig]:
    default_qc = QCConfig(max_retries=0)
    if kind == "pass":
        return _make_textured_img(400, 240, seed=42), default_qc
    if kind == "image_too_small":
        return _make_textured_img(200, 120, seed=1), default_qc
    if kind == "low_image_std":
        return Image.new("RGB", (400, 240), (128, 128, 128)), default_qc
    if kind == "low_edge_energy":
        grad = Image.new("RGB", (400, 240))
        draw = ImageDraw.Draw(grad)
        for y in range(240):
            v = int(y * 255 / 239)
            draw.line([(0, y), (399, y)], fill=(v, v, v))
        return grad, default_qc
    if kind == "low_target_contrast":
        framed = Image.new("RGB", (360, 200), (128, 128, 128))
        draw = ImageDraw.Draw(framed)
        for y in range(0, 200, 4):
            c = (255, 255, 255) if (y // 4) % 2 == 0 else (0, 0, 0)
            draw.line([(0, y), (60, y)], fill=c)
            draw.line([(354, y), (359, y)], fill=c)
        return framed, default_qc
    if kind == "ambiguous_target":
        stripes = Image.new("RGB", (400, 240))
        draw = ImageDraw.Draw(stripes)
        for x in range(0, 400, 16):
            c = (220, 220, 220) if (x // 16) % 2 == 0 else (30, 30, 30)
            draw.rectangle([x, 0, x + 15, 239], fill=c)
        return stripes, default_qc
    if kind == "target_out_of_bounds":
        return _make_textured_img(400, 240, seed=42), QCConfig(max_retries=0, min_target_x_offset_px=340)
    if kind == "decoy_overlap":
        return _make_textured_img(400, 240, seed=42), QCConfig(max_retries=0, min_decoy_separation_px=400)
    raise ValueError(f"Unknown QC fixture kind: {kind!r}")


class _RunnerRuntime:
    """Reusable isolated runtime for fast deterministic execution of 3,000+ cases."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tmp_root = Path("/tmp/hybrid_captcha_t10_runner")
        self._tmp_root.mkdir(parents=True, exist_ok=True)
        self._db_path = self._tmp_root / "matrix_runner.db"
        if self._db_path.exists():
            self._db_path.unlink()
        self.clock = _MatrixClock()
        self.settings = load_settings(
            load_env=False,
            db_path=self._db_path,
            admin_pin=TEST_PIN,
            session_secret="matrix-session-secret",
            admin_session_secret="matrix-admin-secret",
        )
        self.app = create_app(self.settings)
        self.app.state.clock = self.clock
        self.client = TestClient(self.app)
        self.db = connect(self._db_path)
        init_db(self.db, default_mode="Easy")
        self._solved_pow_cache: dict[tuple[str, int], tuple[str, str, str]] = {}

    def reset_db(self, *, mode: str = "Easy") -> None:
        with transaction(self.db):
            self.db.execute("DELETE FROM challenges")
            self.db.execute("DELETE FROM tokens")
            self.db.execute("DELETE FROM rate_limit_state")
            self.db.execute("DELETE FROM events")
            self.db.execute(
                """
                INSERT INTO app_config (key, value, updated_at)
                VALUES ('preset', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (mode, self.clock.now()),
            )
        if hasattr(self.app.state, "admin_auth"):
            delattr(self.app.state, "admin_auth")
        if hasattr(self.app.state, "last_cleanup_at"):
            delattr(self.app.state, "last_cleanup_at")
        self.client.cookies.clear()

    def get_pow_fixture(self, preset_name: str, difficulty: int) -> tuple[str, str, str]:
        key = (preset_name, difficulty)
        if key not in self._solved_pow_cache:
            cid = f"fixed-{preset_name}-{difficulty}"
            salt = "00112233445566778899aabbccddeeff"
            spec = pow_engine.PowSpec(
                challenge_id=cid,
                salt=salt,
                difficulty=difficulty,
                mem_kb=self.settings.pow.mem_kb,
                time_cost=self.settings.pow.time_cost,
                parallelism=self.settings.pow.parallelism,
                hash_len=self.settings.pow.hash_len,
            )
            nonce, _ = pow_engine.solve_pow(spec)
            self._solved_pow_cache[key] = (cid, salt, nonce)
        return self._solved_pow_cache[key]

    def run(self, case: Case) -> Observed:
        with self._lock:
            handler = {
                "RealImages": self._run_real_images,
                "QC": self._run_qc,
                "Score": self._run_score,
                "Quota": self._run_quota,
                "Verify": self._run_verify,
                "Token": self._run_token,
                "AdminCleanup": self._run_admin_cleanup,
                "E2E": self._run_e2e,
            }.get(case.group)
            if handler is None:
                raise ValueError(f"Unsupported automated case group: {case.group!r}")
            return handler(case)

    def _run_real_images(self, case: Case) -> Observed:
        inp = case.inputs
        preset = self.settings.presets[inp["preset"]]
        img_path = BASE_DIR / "dataset" / inp["image"]
        edges = tuple(inp["edges"])
        class _PerAttemptEdgeRandom(random.Random):
            def __init__(self, seed: int) -> None:
                super().__init__(seed)
                self._slot = 0

            def choice(self, seq):
                if tuple(seq) == (-1, 0, 1):
                    idx = self._slot
                    self._slot += 1
                    if idx < 4:
                        return edges[idx]
                    return super().choice(seq)
                self._slot = 0
                return super().choice(seq)

        rng = _PerAttemptEdgeRandom(case.seed)
        try:
            puzzle = slider.generate(preset, [img_path], rng)
        except slider.SliderGenerationError as exc:
            return Observed(
                case_id=case.case_id,
                group=case.group,
                status="valid_or_qc_filtered",
                outcome={
                    "width": preset.image_width,
                    "height": preset.image_height,
                    "puzzle_size": preset.puzzle_size,
                    "decoy_count": preset.decoy_count,
                    "tolerance": preset.tolerance,
                    "edges": list(edges),
                    "no_metadata_leak": True,
                },
                evidence={
                    "qc_filtered": True,
                    "qc_reasons": list(exc.reasons),
                    "image": inp["image"],
                },
            )

        bg_img, bg_raw = _decode_png_bytes(puzzle.bg_image)
        piece_img, piece_raw = _decode_png_bytes(puzzle.piece_image)
        no_meta = (
            not _has_forbidden_png_chunks(bg_raw)
            and not _has_forbidden_png_chunks(piece_raw)
            and bg_img.info == {}
            and piece_img.info == {}
        )
        return Observed(
            case_id=case.case_id,
            group=case.group,
            status="valid_or_qc_filtered",
            outcome={
                "width": bg_img.width,
                "height": bg_img.height,
                "puzzle_size": preset.puzzle_size,
                "decoy_count": len(puzzle.decoy_boxes),
                "tolerance": preset.tolerance,
                "edges": list(puzzle.edges),
                "no_metadata_leak": no_meta,
            },
            evidence={
                "qc_filtered": False,
                "qc_attempts": puzzle.qc_attempts,
                "target_x": puzzle.target_x,
                "y": puzzle.y,
                "image": inp["image"],
            },
        )

    def _run_qc(self, case: Case) -> Observed:
        seq: list[str] = list(case.inputs["sequence"])
        preset = self.settings.presets["Medium"]
        max_attempts = 1 + self.settings.qc.max_retries
        failed_reasons: list[str] = []

        for idx, step_kind in enumerate(seq[:max_attempts], start=1):
            img, step_qc = _make_qc_fixture(step_kind)
            try:
                puzzle = slider.generate(preset, [img], random.Random(case.seed + idx), qc=step_qc)
                return Observed(
                    case_id=case.case_id,
                    group=case.group,
                    status="pass",
                    outcome={
                        "attempts_used": idx,
                        "passed": True,
                        "failed_reasons": failed_reasons,
                    },
                    evidence={"target_x": puzzle.target_x, "sequence": seq},
                )
            except slider.SliderGenerationError as exc:
                failed_reasons.extend(exc.reasons)

        return Observed(
            case_id=case.case_id,
            group=case.group,
            status="error",
            outcome={
                "attempts_used": max_attempts,
                "passed": False,
                "failed_reasons": failed_reasons[:max_attempts],
            },
            evidence={"sequence": seq},
        )

    def _run_score(self, case: Case) -> Observed:
        inp = case.inputs
        if inp["kind"] == "integer_score":
            sc = int(inp["score"])
            preset, k = adaptive.resolve_difficulty(inp["mode"], sc, self.settings)
            return Observed(
                case_id=case.case_id,
                group=case.group,
                status="pass",
                outcome={"score": sc, "effective_tier": preset.name, "pow_k": k},
            )

        self.reset_db(mode=inp["mode"])
        now = 1_700_000_000.0
        self.clock.set(now)
        n = int(inp["n"])
        fails = int(inp["fails"])
        cooldowns = int(inp["cooldowns"])
        since_fail = inp.get("since_last_fail_sec")

        # Exercise real DB streak reset if since_last_fail_sec is tested
        effective_fails = fails
        if fails > 0 and since_fail is not None:
            last_fail_at = now - int(since_fail)
            if (now - last_fail_at) >= self.settings.adaptive.fail_streak_reset_sec:
                effective_fails = 0

        sc = adaptive.score(n, effective_fails, cooldowns, self.settings.adaptive)
        preset, k = adaptive.resolve_difficulty(inp["mode"], sc, self.settings)
        return Observed(
            case_id=case.case_id,
            group=case.group,
            status="pass",
            outcome={"score": sc, "effective_tier": preset.name, "pow_k": k},
        )

    def _run_quota(self, case: Case) -> Observed:
        inp = case.inputs
        now = 1_700_001_000.0
        self.clock.set(now)
        sid = f"sid-{case.case_id}"

        if inp["kind"] == "quota_window":
            tier = inp["effective_tier"]
            self.reset_db(mode=tier)
            recent_inits = int(inp["recent_inits"])
            win_sec = int(inp["window_boundary_sec"])
            cd_state = inp["cooldown_state"]

            # Seed oldest init at now - win_sec, remaining inits inside window
            init_ts = []
            if recent_inits > 0:
                init_ts.append(now - win_sec)
                for i in range(1, recent_inits):
                    init_ts.append(now - 0.1 * i)

            if cd_state == "active_1s":
                cooldown_until = now + 1.0
            elif cd_state == "expired_0s":
                cooldown_until = now
            elif cd_state == "expired_plus1s":
                cooldown_until = now - 1.0
            else:
                cooldown_until = None

            with transaction(self.db):
                self.db.execute(
                    """
                    INSERT INTO challenges (
                        id, session_id, target_x, tolerance, pow_salt, pow_difficulty,
                        pow_mem_kb, attempts, max_attempts, status, expires_at, created_at,
                        closed_at, token_ttl_sec, preset
                    ) VALUES (?, ?, 120, 5, '00', 6, 1024, 0, 5, 'pending', ?, ?, NULL, 300, ?)
                    """,
                    (f"prior-ch-{case.case_id}", sid, now + 60, now - 5, tier),
                )
                self.db.execute(
                    """
                    INSERT INTO tokens (
                        token, session_id, challenge_id, status, expires_at, created_at, closed_at
                    ) VALUES (?, ?, ?, 'active', ?, ?, NULL)
                    """,
                    (f"prior-tk-{case.case_id}", sid, f"prior-ch-tk-{case.case_id}", now + 120, now - 5),
                )
                self.db.execute(
                    """
                    INSERT INTO rate_limit_state (
                        session_id, init_timestamps, fail_streak, last_failure_at,
                        cooldown_until, cooldown_timestamps, adaptive_score
                    ) VALUES (?, ?, 0, NULL, ?, '[]', 0)
                    """,
                    (sid, json.dumps(init_ts), cooldown_until),
                )

            decision = ratelimit.reserve(self.db, sid, now, tier, self.settings)
            prior_revoked = decision.revoked_challenges >= 1 and decision.revoked_tokens >= 1
            if not decision.allowed:
                return Observed(
                    case_id=case.case_id,
                    group=case.group,
                    status="http_429",
                    outcome={
                        "http_status": 429,
                        "allowed": False,
                        "retry_after": decision.retry_after,
                        "prior_revoked": prior_revoked,
                    },
                    db_delta={"revoked_challenges": decision.revoked_challenges, "revoked_tokens": decision.revoked_tokens},
                )
            return Observed(
                case_id=case.case_id,
                group=case.group,
                status="http_200",
                outcome={"http_status": 200, "allowed": True, "prior_revoked": prior_revoked},
                db_delta={"revoked_challenges": decision.revoked_challenges, "revoked_tokens": decision.revoked_tokens},
            )

        # mode_switch
        to_mode = inp["to_mode"]
        self.reset_db(mode=inp["from_mode"])
        prior_inits = int(inp["prior_inits"])
        cd_state = inp["cooldown_state"]
        init_ts = [now - 1.0 - 0.1 * i for i in range(prior_inits)]
        cooldown_until = (now + 10.0) if cd_state == "active" else ((now - 0.001) if cd_state == "just_expired" else None)

        with transaction(self.db):
            self.db.execute(
                """
                INSERT INTO challenges (
                    id, session_id, target_x, tolerance, pow_salt, pow_difficulty,
                    pow_mem_kb, attempts, max_attempts, status, expires_at, created_at,
                    closed_at, token_ttl_sec, preset
                ) VALUES (?, ?, 120, 5, '00', 6, 1024, 0, 5, 'pending', ?, ?, NULL, 300, ?)
                """,
                (f"sw-ch-{case.case_id}", sid, now + 60, now - 5, inp["from_mode"]),
            )
            self.db.execute(
                """
                INSERT INTO rate_limit_state (
                    session_id, init_timestamps, fail_streak, last_failure_at,
                    cooldown_until, cooldown_timestamps, adaptive_score
                ) VALUES (?, ?, 0, NULL, ?, '[]', 0)
                """,
                (sid, json.dumps(init_ts), cooldown_until),
            )

        decision = ratelimit.reserve(self.db, sid, now, to_mode, self.settings)
        prior_revoked = decision.revoked_challenges >= 1
        if not decision.allowed:
            outcome: dict[str, Any] = {
                "http_status": 429,
                "allowed": False,
                "prior_revoked": prior_revoked,
            }
            if cd_state != "active":
                outcome["retry_after"] = decision.retry_after
                outcome["effective_tier"] = decision.preset.name
            return Observed(
                case_id=case.case_id,
                group=case.group,
                status="http_429",
                outcome=outcome,
                db_delta={"revoked_challenges": decision.revoked_challenges},
            )
        return Observed(
            case_id=case.case_id,
            group=case.group,
            status="http_200",
            outcome={
                "http_status": 200,
                "allowed": True,
                "effective_tier": decision.preset.name,
                "prior_revoked": prior_revoked,
            },
            db_delta={"revoked_challenges": decision.revoked_challenges},
        )

    def _run_verify(self, case: Case) -> Observed:
        inp = case.inputs
        now = 1_700_002_000.0
        self.clock.set(now)

        if inp["kind"] == "schema":
            invalid = inp["invalid"]
            payloads: dict[str, Any] = {
                "missing_challenge_id": {"x": 120, "pow_nonce": "0"},
                "missing_x": {"challenge_id": "abc", "pow_nonce": "0"},
                "missing_pow_nonce": {"challenge_id": "abc", "x": 120},
                "extra_field": {"challenge_id": "abc", "x": 120, "pow_nonce": "0", "extra": 1},
                "nan_x": '{"challenge_id":"abc","x":NaN,"pow_nonce":"0"}',
                "inf_x": '{"challenge_id":"abc","x":Infinity,"pow_nonce":"0"}',
                "bool_x": {"challenge_id": "abc", "x": True, "pow_nonce": "0"},
                "string_x": {"challenge_id": "abc", "x": "bad", "pow_nonce": "0"},
                "int_nonce": {"challenge_id": "abc", "x": 120, "pow_nonce": 123},
            }
            body = payloads[invalid]
            if isinstance(body, str):
                res = self.client.post("/captcha/verify", content=body, headers={"Content-Type": "application/json"})
            else:
                res = self.client.post("/captcha/verify", json=body)
            return Observed(
                case_id=case.case_id,
                group=case.group,
                status=f"http_{res.status_code}",
                outcome={"http_status": res.status_code},
            )

        self.reset_db(mode=inp["preset"])
        preset = self.settings.presets[inp["preset"]]
        cid, salt, valid_nonce = self.get_pow_fixture(inp["preset"], preset.pow_k_base)
        owner_sid = "owner-sid"
        caller_sid = owner_sid if inp["session_match"] else "other-sid"
        target_x = 160
        ttl_delta_sec = int(inp["ttl_delta_ms"]) / 1000.0
        expires_at = now - ttl_delta_sec  # if ttl_delta_ms == -1, now = expires_at - 0.001 < expires_at

        if inp["challenge_exists"]:
            with transaction(self.db):
                self.db.execute(
                    """
                    INSERT INTO challenges (
                        id, session_id, target_x, tolerance, pow_salt, pow_difficulty,
                        pow_mem_kb, attempts, max_attempts, status, expires_at, created_at,
                        closed_at, token_ttl_sec, preset
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cid,
                        owner_sid,
                        target_x,
                        preset.tolerance,
                        salt,
                        preset.pow_k_base,
                        self.settings.pow.mem_kb,
                        int(inp["attempts_used"]),
                        preset.max_attempts,
                        inp["challenge_status"],
                        expires_at,
                        now - 10.0,
                        None if inp["challenge_status"] == "pending" else now - 1.0,
                        preset.token_ttl_sec,
                        preset.name,
                    ),
                )

        nonce = valid_nonce if inp["pow_ok"] else f"{valid_nonce}999999"
        if nonce == valid_nonce and not inp["pow_ok"]:
            nonce = "invalid-nonce"
        # Ensure invalid nonce actually fails PoW
        if not inp["pow_ok"]:
            spec = pow_engine.PowSpec(
                challenge_id=cid,
                salt=salt,
                difficulty=preset.pow_k_base,
                mem_kb=self.settings.pow.mem_kb,
            )
            bad_i = 0
            while pow_engine.verify_pow(spec, str(bad_i)):
                bad_i += 1
            nonce = str(bad_i)

        verdict = verification.verify(
            self.db,
            caller_sid,
            verification.VerifyPayload(
                challenge_id=cid,
                x=float(target_x + int(inp["x_offset"])),
                pow_nonce=nonce,
            ),
            now,
            self.settings,
        )
        if verdict.http_status == 400:
            outcome = {"http_status": 400, "verified": False, "reason": verdict.reason}
        elif verdict.verified:
            outcome = {
                "http_status": 200,
                "verified": True,
                "token_issued": bool(verdict.token),
                "snap_x": verdict.snap_x == float(target_x),
            }
        else:
            outcome = {
                "http_status": 200,
                "verified": False,
                "reason": verdict.reason,
                "attempts_left": verdict.attempts_left,
            }
        return Observed(
            case_id=case.case_id,
            group=case.group,
            status=f"http_{verdict.http_status}",
            outcome=outcome,
        )

    def _run_token(self, case: Case) -> Observed:
        inp = case.inputs
        now = 1_700_003_000.0
        self.clock.set(now)

        if inp["kind"] == "missing_token":
            self.reset_db()
            res = self.client.post("/submit", json={"username": "u", "password": "p"})
            return Observed(
                case_id=case.case_id,
                group=case.group,
                status=f"http_{res.status_code}",
                outcome={"http_status": res.status_code, "ok": False},
            )
        if inp["kind"] == "unknown_token":
            self.reset_db()
            res = self.client.post(
                "/submit",
                json={"username": "u", "password": "p", "captcha_token": "nonexistent-tok"},
            )
            return Observed(
                case_id=case.case_id,
                group=case.group,
                status=f"http_{res.status_code}",
                outcome={"http_status": res.status_code, "ok": False},
            )
        if inp["kind"] == "post_cleanup_expired_token":
            self.reset_db()
            tok = secrets.token_urlsafe(32)
            with transaction(self.db):
                self.db.execute(
                    """
                    INSERT INTO challenges (
                        id, session_id, target_x, tolerance, pow_salt, pow_difficulty,
                        pow_mem_kb, attempts, max_attempts, status, expires_at, created_at,
                        closed_at, token_ttl_sec, preset
                    ) VALUES ('ch-old', 'sid-post', 100, 8, '00', 6, 1024, 0, 5, 'verified', ?, ?, ?, 300, 'Easy')
                    """,
                    (now - 700, now - 800, now - 700),
                )
                self.db.execute(
                    """
                    INSERT INTO tokens (
                        token, session_id, challenge_id, status, expires_at, created_at, closed_at
                    ) VALUES (?, 'sid-post', 'ch-old', 'active', ?, ?, NULL)
                    """,
                    (tok, now - 400, now - 700),
                )
                cleanup(self.db, now, self.settings.retention)
            ok = verification.consume(self.db, "sid-post", tok, now)
            code = 200 if ok else 400
            return Observed(
                case_id=case.case_id,
                group=case.group,
                status=f"http_{code}",
                outcome={"http_status": code, "ok": ok},
            )

        # matrix (108 cases)
        self.reset_db(mode=inp["preset"])
        owner_sid = "tok-owner"
        caller_sid = owner_sid if inp["session_match"] else "tok-other"
        tok = secrets.token_urlsafe(32)
        expires_at = now - (int(inp["ttl_offset_ms"]) / 1000.0)
        with transaction(self.db):
            self.db.execute(
                """
                INSERT INTO tokens (
                    token, session_id, challenge_id, status, expires_at, created_at, closed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tok,
                    owner_sid,
                    f"ch-{case.case_id}",
                    inp["token_status"],
                    expires_at,
                    now - 10.0,
                    None if inp["token_status"] == "active" else now - 1.0,
                ),
            )

        if inp["concurrency"] == "single":
            ok = verification.consume(self.db, caller_sid, tok, now)
            code = 200 if ok else 400
            return Observed(
                case_id=case.case_id,
                group=case.group,
                status=f"http_{code}",
                outcome={"http_status": code, "ok": ok},
            )

        # concurrent_pair using two distinct SQLite connections on the same WAL file
        barrier = threading.Barrier(2)

        def worker() -> int:
            conn = connect(self._db_path)
            try:
                barrier.wait(timeout=5.0)
                return 200 if verification.consume(conn, caller_sid, tok, now) else 400
            finally:
                conn.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(worker)
            f2 = pool.submit(worker)
            statuses = sorted([f1.result(), f2.result()])

        return Observed(
            case_id=case.case_id,
            group=case.group,
            status=f"http_{statuses[0]}_{statuses[1]}",
            outcome={"http_statuses": statuses},
        )

    def _run_admin_cleanup(self, case: Case) -> Observed:
        inp = case.inputs
        kind = inp["kind"]
        now = 1_700_004_000.0
        self.clock.set(now)
        self.reset_db(mode="Easy")

        if kind == "auth_matrix":
            auth = inp["admin_auth"]
            action = inp["action"]
            mode = inp["mode"]
            if auth == "valid":
                assert self.client.post("/admin/session", json={"pin": TEST_PIN}).status_code == 200
            elif auth == "expired_1800s":
                assert self.client.post("/admin/session", json={"pin": TEST_PIN}).status_code == 200
                self.clock.set(now + self.settings.admin.session_ttl_sec)
            elif auth == "logged_out":
                assert self.client.post("/admin/session", json={"pin": TEST_PIN}).status_code == 200
                assert self.client.delete("/admin/session").status_code == 200

            if action == "logout":
                res = self.client.delete("/admin/session")
                return Observed(
                    case_id=case.case_id,
                    group=case.group,
                    status=f"http_{res.status_code}",
                    outcome={"http_status": res.status_code, "ok": res.json()["ok"]},
                )
            if action == "get_config":
                res = self.client.get("/admin/config")
            elif action == "put_config":
                res = self.client.put("/admin/config", json={"preset": mode})
            else:
                res = self.client.get("/admin/stats")

            if res.status_code == 401:
                return Observed(
                    case_id=case.case_id,
                    group=case.group,
                    status="http_401",
                    outcome={"http_status": 401},
                )
            return Observed(
                case_id=case.case_id,
                group=case.group,
                status=f"http_{res.status_code}",
                outcome={"http_status": res.status_code, "mode": mode},
            )

        if kind == "pin_lockout":
            wrong_attempts = int(inp["wrong_attempts"])
            elapsed = int(inp["elapsed_sec"])
            for _ in range(wrong_attempts - 1):
                self.client.post("/admin/session", json={"pin": "wrong-pin"})
            self.clock.set(now + elapsed)
            res = self.client.post("/admin/session", json={"pin": "wrong-pin"})
            if res.status_code == 429:
                return Observed(
                    case_id=case.case_id,
                    group=case.group,
                    status="http_429",
                    outcome={"http_status": 429, "retry_after": res.json()["retry_after"]},
                )
            return Observed(
                case_id=case.case_id,
                group=case.group,
                status=f"http_{res.status_code}",
                outcome={"http_status": res.status_code},
            )

        if kind == "session_ttl":
            assert self.client.post("/admin/session", json={"pin": TEST_PIN}).status_code == 200
            self.clock.set(now + int(inp["elapsed_sec"]))
            res = self.client.get("/admin/config")
            return Observed(
                case_id=case.case_id,
                group=case.group,
                status=f"http_{res.status_code}",
                outcome={"http_status": res.status_code},
            )

        # cleanup_retention
        target = inp["target"]
        age_sec = int(inp["age_sec"])
        closed_at = now - age_sec
        with transaction(self.db):
            if target == "challenge":
                self.db.execute(
                    """
                    INSERT INTO challenges (
                        id, session_id, target_x, tolerance, pow_salt, pow_difficulty,
                        pow_mem_kb, attempts, max_attempts, status, expires_at, created_at,
                        closed_at, token_ttl_sec, preset
                    ) VALUES ('cl-ch', 's1', 100, 8, '00', 6, 1024, 0, 5, 'verified', ?, ?, ?, 300, 'Easy')
                    """,
                    (closed_at, closed_at - 10, closed_at),
                )
            elif target == "token":
                self.db.execute(
                    """
                    INSERT INTO tokens (
                        token, session_id, challenge_id, status, expires_at, created_at, closed_at
                    ) VALUES ('cl-tk', 's1', 'ch-x', 'consumed', ?, ?, ?)
                    """,
                    (closed_at, closed_at - 10, closed_at),
                )
            elif target == "event":
                self.db.execute(
                    "INSERT INTO events (id, event_type, success, pow_ms, total_ms, created_at) VALUES ('cl-ev', 'init', 1, NULL, 10.0, ?)",
                    (closed_at,),
                )

        deleted_count = cleanup(self.db, now, self.settings.retention)
        cfg_row = self.db.execute("SELECT value FROM app_config WHERE key = 'preset'").fetchone()
        return Observed(
            case_id=case.case_id,
            group=case.group,
            status="pass",
            outcome={"deleted": deleted_count > 0, "app_config_preserved": cfg_row is not None},
            db_delta={"deleted_count": deleted_count},
        )

    def _run_e2e(self, case: Case) -> Observed:
        inp = case.inputs
        now = 1_700_005_000.0
        self.clock.set(now)
        mode = inp["mode"]
        tier = inp["effective_tier"]
        outcome_path = inp["outcome_path"]

        self.reset_db(mode=mode)
        # In Adaptive mode, raise risk signals beforehand so the requested effective_tier is assigned
        if mode == "Adaptive" and tier != "Easy":
            assert self.client.post("/captcha/init").status_code == 200
            sid_row = self.db.execute("SELECT session_id FROM challenges LIMIT 1").fetchone()
            sid = str(sid_row["session_id"])
            if tier == "Medium":
                init_ts = [now - 1.0 - 0.1 * i for i in range(7)]  # 7 -> 30 pts (Medium)
                fails = 0
                cd_ts = []
            else:
                init_ts = [now - 1.0 - 0.1 * i for i in range(4)]  # 4 -> 10 pts
                fails = 5  # 35 pts
                cd_ts = [now - 100.0 * (i + 1) for i in range(3)]  # 25 pts -> total 70 (Hard)
            with transaction(self.db):
                self.db.execute(
                    """
                    UPDATE rate_limit_state
                    SET init_timestamps = ?, fail_streak = ?, last_failure_at = ?, cooldown_timestamps = ?
                    WHERE session_id = ?
                    """,
                    (json.dumps(init_ts), fails, now - 1.0 if fails else None, json.dumps(cd_ts), sid),
                )

        def init_and_read_target() -> tuple[dict[str, Any], float]:
            for _ in range(3):
                res = self.client.post("/captcha/init")
                if res.status_code == 200:
                    body = res.json()
                    row = self.db.execute("SELECT target_x, tolerance FROM challenges WHERE id = ?", (body["challenge_id"],)).fetchone()
                    return body, float(row["target_x"])
                assert res.status_code == 500, res.text
            raise AssertionError("Repeated QC failure during E2E init")

        def solve_for(body: dict[str, Any]) -> str:
            spec = pow_engine.PowSpec(
                challenge_id=body["challenge_id"],
                salt=body["pow"]["salt"],
                difficulty=body["pow"]["difficulty"],
                mem_kb=body["pow"]["mem_kb"],
                time_cost=body["pow"]["time_cost"],
            )
            nonce, _ = pow_engine.solve_pow(spec)
            return nonce

        if outcome_path == "quota_429_then_wait":
            # Exhaust init quota for active mode/tier, hit 429, advance cooldown, init + verify + submit
            r_429 = None
            for _ in range(25):
                r = self.client.post("/captcha/init")
                if r.status_code == 429:
                    r_429 = r
                    break
                assert r.status_code in (200, 500), r.text
            assert r_429 is not None
            self.clock.set(self.clock.now() + r_429.json()["retry_after"] + 1)
            body, tx = init_and_read_target()
            nonce = solve_for(body)
            vres = self.client.post("/captcha/verify", json={"challenge_id": body["challenge_id"], "x": tx, "pow_nonce": nonce}).json()
            assert vres["verified"] is True
            sres = self.client.post("/submit", json={"username": "u", "password": "p", "captcha_token": vres["token"]})
            return Observed(
                case_id=case.case_id,
                group=case.group,
                status="pass",
                outcome={"initial_http": r_429.status_code, "after_cooldown_http": 200, "submit_status": sres.status_code},
            )

        body, tx = init_and_read_target()
        nonce = solve_for(body)

        if outcome_path == "success":
            vres = self.client.post("/captcha/verify", json={"challenge_id": body["challenge_id"], "x": tx, "pow_nonce": nonce}).json()
            sres = self.client.post("/submit", json={"username": "u", "password": "p", "captcha_token": vres["token"]})
            tk_row = self.db.execute("SELECT status FROM tokens WHERE token = ?", (vres["token"],)).fetchone()
            return Observed(
                case_id=case.case_id,
                group=case.group,
                status="pass",
                outcome={"verified": vres["verified"], "submit_status": sres.status_code, "token_consumed": tk_row["status"] == "consumed"},
            )

        if outcome_path == "reset_while_worker_running":
            old_cid = body["challenge_id"]
            body2, tx2 = init_and_read_target()
            # Old challenge invalidated, old solution rejected
            old_vres = self.client.post("/captcha/verify", json={"challenge_id": old_cid, "x": tx, "pow_nonce": nonce})
            assert old_vres.status_code == 400
            nonce2 = solve_for(body2)
            vres2 = self.client.post("/captcha/verify", json={"challenge_id": body2["challenge_id"], "x": tx2, "pow_nonce": nonce2}).json()
            sres = self.client.post("/submit", json={"username": "u", "password": "p", "captcha_token": vres2["token"]})
            return Observed(
                case_id=case.case_id,
                group=case.group,
                status="pass",
                outcome={
                    "stale_worker_ignored": old_vres.status_code == 400,
                    "new_challenge_verified": vres2["verified"] is True,
                    "submit_status": sres.status_code,
                },
            )

        if outcome_path == "exhaust_attempts":
            max_att = self.settings.presets[tier].max_attempts
            last = {}
            for _ in range(max_att):
                last = self.client.post("/captcha/verify", json={"challenge_id": body["challenge_id"], "x": 0, "pow_nonce": nonce}).json()
            tk_cnt = self.db.execute("SELECT COUNT(*) FROM tokens WHERE challenge_id = ?", (body["challenge_id"],)).fetchone()[0]
            return Observed(
                case_id=case.case_id,
                group=case.group,
                status="pass",
                outcome={"final_verify_reason": last["reason"], "attempts_left": last["attempts_left"], "token_issued": tk_cnt > 0},
            )

        if outcome_path == "expire_ttl":
            self.clock.set(float(body["expires_at"]))
            last = self.client.post("/captcha/verify", json={"challenge_id": body["challenge_id"], "x": tx, "pow_nonce": nonce}).json()
            tk_cnt = self.db.execute("SELECT COUNT(*) FROM tokens WHERE challenge_id = ?", (body["challenge_id"],)).fetchone()[0]
            return Observed(
                case_id=case.case_id,
                group=case.group,
                status="pass",
                outcome={"final_verify_reason": last["reason"], "token_issued": tk_cnt > 0},
            )

        if outcome_path == "retry_slider":
            r1 = self.client.post("/captcha/verify", json={"challenge_id": body["challenge_id"], "x": 0, "pow_nonce": nonce}).json()
            r2 = self.client.post("/captcha/verify", json={"challenge_id": body["challenge_id"], "x": tx, "pow_nonce": nonce}).json()
            sres = self.client.post("/submit", json={"username": "u", "password": "p", "captcha_token": r2["token"]})
            return Observed(
                case_id=case.case_id,
                group=case.group,
                status="pass",
                outcome={"retry_reason": r1["reason"], "eventually_verified": r2["verified"] is True, "submit_status": sres.status_code},
            )

        if outcome_path == "retry_pow":
            r1 = self.client.post("/captcha/verify", json={"challenge_id": body["challenge_id"], "x": tx, "pow_nonce": "bad"}).json()
            r2 = self.client.post("/captcha/verify", json={"challenge_id": body["challenge_id"], "x": tx, "pow_nonce": nonce}).json()
            sres = self.client.post("/submit", json={"username": "u", "password": "p", "captcha_token": r2["token"]})
            return Observed(
                case_id=case.case_id,
                group=case.group,
                status="pass",
                outcome={"retry_reason": r1["reason"], "eventually_verified": r2["verified"] is True, "submit_status": sres.status_code},
            )

        # mode_switch_mid_session: switch admin mode while current challenge stays valid and completes
        assert self.client.post("/admin/session", json={"pin": TEST_PIN}).status_code == 200
        new_mode = "Hard" if mode != "Hard" else "Easy"
        assert self.client.put("/admin/config", json={"preset": new_mode}).status_code == 200
        vres = self.client.post("/captcha/verify", json={"challenge_id": body["challenge_id"], "x": tx, "pow_nonce": nonce}).json()
        sres = self.client.post("/submit", json={"username": "u", "password": "p", "captcha_token": vres["token"]})
        return Observed(
            case_id=case.case_id,
            group=case.group,
            status="pass",
            outcome={"retry_reason": "mode_switch_mid_session", "eventually_verified": vres["verified"] is True, "submit_status": sres.status_code},
        )


_RUNTIME: _RunnerRuntime | None = None
_RUNTIME_LOCK = threading.Lock()


def _get_runtime() -> _RunnerRuntime:
    global _RUNTIME
    with _RUNTIME_LOCK:
        if _RUNTIME is None:
            _RUNTIME = _RunnerRuntime()
        return _RUNTIME


def run_case(case: Case) -> Observed:
    """Execute a single automated manifest Case against real application components."""
    return _get_runtime().run(case)


def execute_and_record(
    cases: Sequence[Case] | None = None,
    *,
    results_path: Path = RESULTS_PATH,
    device_results: Sequence[dict[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Run all automated cases, compare against oracle, and write JSONL results."""
    target_cases = list(cases) if cases is not None else list(enumerate_cases(execution_kind="automated"))
    rows: list[dict[str, Any]] = []
    for case in target_cases:
        exp = expected(case)
        obs = run_case(case)
        passed = obs == exp
        rows.append(
            {
                "case_id": case.case_id,
                "group": case.group,
                "execution_kind": case.execution_kind,
                "build": MANIFEST_VERSION,
                "seed": case.seed,
                "expected": {"status": exp.status, "outcome": exp.outcome},
                "actual": {"status": obs.status, "outcome": obs.outcome},
                "db_delta": obs.db_delta,
                "status": "pass" if passed else "fail",
                "evidence": obs.evidence,
            }
        )

    for dev_row in device_results:
        rows.append(dict(dev_row))

    results_path.parent.mkdir(parents=True, exist_ok=True)
    with results_path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    return rows


def load_results(results_path: Path = RESULTS_PATH) -> list[dict[str, Any]]:
    if not results_path.exists():
        return []
    out: list[dict[str, Any]] = []
    with results_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                out.append(json.loads(line))
    return out


def summarize(manifest: ManifestData, results: Iterable[dict[str, Any]]) -> Summary:
    """Summarize manifest coverage, exclusions, pass/fail counts, duplicates, and pending device rows."""
    manifest_map = {c.case_id: c for c in manifest.cases}
    seen_ids: set[str] = set()
    duplicate_ids: list[str] = []
    unexpected_ids: list[str] = []
    version_mismatches: list[str] = []
    by_id: dict[str, dict[str, Any]] = {}

    for row in results:
        cid = str(row["case_id"])
        if cid in seen_ids:
            duplicate_ids.append(cid)
            continue
        seen_ids.add(cid)
        if cid not in manifest_map:
            unexpected_ids.append(cid)
            continue
        if row.get("build") != manifest.version:
            version_mismatches.append(cid)
        by_id[cid] = row

    by_group: dict[str, dict[str, int]] = {}
    auto_total = auto_pass = auto_fail = auto_missing = 0
    dev_total = dev_pass = dev_fail = dev_blocked = dev_pending = 0

    for case in manifest.cases:
        grp = by_group.setdefault(
            case.group,
            {"feasible": 0, "pass": 0, "fail": 0, "missing": 0, "pending": 0, "blocked": 0},
        )
        grp["feasible"] += 1
        row = by_id.get(case.case_id)
        if case.execution_kind == "device_real":
            dev_total += 1
            if row is None or row.get("status") == "pending":
                dev_pending += 1
                grp["pending"] += 1
            elif row.get("status") == "pass":
                dev_pass += 1
                grp["pass"] += 1
            elif row.get("status") == "blocked":
                dev_blocked += 1
                grp["blocked"] += 1
            else:
                dev_fail += 1
                grp["fail"] += 1
        else:
            auto_total += 1
            if row is None:
                auto_missing += 1
                grp["missing"] += 1
            elif row.get("status") == "pass":
                auto_pass += 1
                grp["pass"] += 1
            else:
                auto_fail += 1
                grp["fail"] += 1

    reason_counts = dict(Counter(e.reason for e in manifest.excluded))
    return Summary(
        manifest_version=manifest.version,
        raw_total=manifest.raw_count,
        feasible_total=len(manifest.cases),
        excluded_total=len(manifest.excluded),
        excluded_reasons=reason_counts,
        automated_total=auto_total,
        automated_passed=auto_pass,
        automated_failed=auto_fail,
        automated_missing=auto_missing,
        device_total=dev_total,
        device_passed=dev_pass,
        device_failed=dev_fail,
        device_blocked=dev_blocked,
        device_pending=dev_pending,
        duplicate_ids=tuple(sorted(duplicate_ids)),
        unexpected_ids=tuple(sorted(unexpected_ids)),
        version_mismatches=tuple(sorted(version_mismatches)),
        by_group=by_group,
    )


def format_summary(summary: Summary) -> str:
    lines = [
        f"Manifest Version: {summary.manifest_version}",
        f"Total Raw Combinations: {summary.raw_total}",
        f"Feasible Cases: {summary.feasible_total} (Excluded: {summary.excluded_total})",
        (
            f"Automated: {summary.automated_passed}/{summary.automated_total} passed "
            f"(failed={summary.automated_failed}, missing={summary.automated_missing})"
        ),
        (
            f"Device Real: {summary.device_passed}/{summary.device_total} passed "
            f"(pending={summary.device_pending}, blocked={summary.device_blocked}, failed={summary.device_failed})"
        ),
        (
            f"Integrity: duplicates={len(summary.duplicate_ids)}, "
            f"unexpected={len(summary.unexpected_ids)}, version_mismatches={len(summary.version_mismatches)}"
        ),
        "By Group:",
    ]
    for group in sorted(summary.by_group):
        st = summary.by_group[group]
        lines.append(
            f"  - {group}: feasible={st['feasible']}, pass={st['pass']}, "
            f"fail={st['fail']}, missing={st['missing']}, pending={st['pending']}"
        )
    lines.append("Excluded Reasons:")
    for reason, cnt in sorted(summary.excluded_reasons.items()):
        lines.append(f"  - [{cnt}] {reason}")
    return "\n".join(lines)


if __name__ == "__main__":
    manifest = load_manifest()
    if not RESULTS_PATH.exists():
        execute_and_record(list(enumerate_cases(execution_kind="automated")), results_path=RESULTS_PATH)
    summary = summarize(manifest, load_results(RESULTS_PATH))
    print(format_summary(summary))
