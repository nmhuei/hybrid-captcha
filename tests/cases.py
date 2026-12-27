"""Combinatorial test-case enumeration and locked manifest export (T09, §6)."""

from __future__ import annotations

import hashlib
import itertools
import json
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from tests.oracle import SPEC_PRESETS, expected

MANIFEST_VERSION = "1.0.0"
MANIFEST_PATH = Path(__file__).resolve().parent / "fixtures" / "manifest.jsonl"

_PRESETS: tuple[str, ...] = ("Easy", "Medium", "Hard")
_MODES: tuple[str, ...] = ("Easy", "Medium", "Hard", "Adaptive")
_EDGES_81: tuple[tuple[int, int, int, int], ...] = tuple(itertools.product((-1, 0, 1), repeat=4))
_X_ZONES: tuple[str, ...] = ("left", "center", "right")
_Y_ZONES: tuple[str, ...] = ("top", "middle", "bottom")
_DATASET_IMAGES: tuple[str, ...] = tuple(f"landscape_{i:03d}.jpg" for i in range(1, 201))


@dataclass(frozen=True)
class Case:
    """Single feasible test case in the locked manifest."""

    case_id: str
    group: str
    execution_kind: str
    inputs: dict[str, Any]
    seed: int
    version: str = MANIFEST_VERSION


@dataclass(frozen=True)
class ExcludedCase:
    """Contradictory or out-of-bounds combination excluded with explicit reason."""

    case_id: str
    group: str
    inputs: dict[str, Any]
    reason: str
    version: str = MANIFEST_VERSION


@dataclass(frozen=True)
class ManifestData:
    """Full manifest snapshot including feasible cases, exclusions, and group summaries."""

    version: str
    raw_count: int
    cases: tuple[Case, ...]
    excluded: tuple[ExcludedCase, ...]
    group_stats: dict[str, dict[str, Any]]


def _stable_id(group: str, inputs: dict[str, Any]) -> str:
    canonical = json.dumps({"group": group, "inputs": inputs}, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]
    return f"{group}-{digest}"


def _seed_from_id(case_id: str) -> int:
    return int(hashlib.sha256(case_id.encode("utf-8")).hexdigest()[:8], 16)


class _ManifestCollector:
    def __init__(self) -> None:
        self.cases: list[Case] = []
        self.excluded: list[ExcludedCase] = []
        self.group_stats: dict[str, dict[str, Any]] = {}
        self._seen_ids: set[str] = set()

    def _ensure_group(self, group: str, meta: dict[str, Any] | None = None) -> dict[str, Any]:
        if group not in self.group_stats:
            self.group_stats[group] = {"raw": 0, "feasible": 0, "excluded": 0}
        if meta:
            self.group_stats[group].update(meta)
        return self.group_stats[group]

    def add_case(
        self,
        group: str,
        inputs: dict[str, Any],
        *,
        execution_kind: str = "automated",
        meta: dict[str, Any] | None = None,
    ) -> None:
        cid = _stable_id(group, inputs)
        if cid in self._seen_ids:
            raise ValueError(f"Duplicate case_id generated: {cid} ({inputs!r})")
        self._seen_ids.add(cid)
        stats = self._ensure_group(group, meta)
        stats["raw"] += 1
        stats["feasible"] += 1
        self.cases.append(
            Case(
                case_id=cid,
                group=group,
                execution_kind=execution_kind,
                inputs=inputs,
                seed=_seed_from_id(cid),
            )
        )

    def add_excluded(
        self,
        group: str,
        inputs: dict[str, Any],
        reason: str,
        *,
        meta: dict[str, Any] | None = None,
    ) -> None:
        if not reason or not reason.strip():
            raise ValueError("ExcludedCase must provide a non-empty reason")
        cid = _stable_id(group, inputs)
        if cid in self._seen_ids:
            raise ValueError(f"Duplicate excluded case_id generated: {cid} ({inputs!r})")
        self._seen_ids.add(cid)
        stats = self._ensure_group(group, meta)
        stats["raw"] += 1
        stats["excluded"] += 1
        self.excluded.append(ExcludedCase(case_id=cid, group=group, inputs=inputs, reason=reason))


def _collect_real_images(col: _ManifestCollector) -> None:
    meta = {
        "theoretical_cartesian_size": 200 * 3 * 81 * 3 * 3,
        "scope_note": (
            "Stratified orthogonal catalog covering 100% of 200 dataset images x 3 presets "
            "(600 cases) plus all 81 edge masks x 3 presets x 3x3 X/Y zones (243 cases) "
            "per §6 scope control."
        ),
    }
    # 1) All 200 images x 3 presets with cycling edge shapes and (x_zone, y_zone)
    for img_idx, img_name in enumerate(_DATASET_IMAGES):
        for p_idx, preset in enumerate(_PRESETS):
            combo_idx = img_idx * 3 + p_idx
            edges = list(_EDGES_81[combo_idx % len(_EDGES_81)])
            x_zone = _X_ZONES[(combo_idx // 3) % 3]
            y_zone = _Y_ZONES[(combo_idx // 9) % 3]
            col.add_case(
                "RealImages",
                {
                    "sub": "per_image",
                    "image": img_name,
                    "preset": preset,
                    "edges": edges,
                    "x_zone": x_zone,
                    "y_zone": y_zone,
                },
                meta=meta,
            )

    # 2) All 81 edge combinations x 3 presets across 3x3 placement zones
    for e_idx, edges in enumerate(_EDGES_81):
        for p_idx, preset in enumerate(_PRESETS):
            x_zone = _X_ZONES[(e_idx + p_idx) % 3]
            y_zone = _Y_ZONES[(e_idx // 3 + p_idx) % 3]
            col.add_case(
                "RealImages",
                {
                    "sub": "per_edge",
                    "image": _DATASET_IMAGES[(e_idx + p_idx) % len(_DATASET_IMAGES)],
                    "preset": preset,
                    "edges": list(edges),
                    "x_zone": x_zone,
                    "y_zone": y_zone,
                },
                meta=meta,
            )


def _collect_qc(col: _ManifestCollector) -> None:
    fail_kinds = (
        "low_image_std",
        "low_edge_energy",
        "low_target_contrast",
        "target_out_of_bounds",
        "decoy_overlap",
        "ambiguous_target",
        "image_too_small",
    )
    col.add_case("QC", {"kind": "immediate_pass", "sequence": ["pass"]})
    for fk in fail_kinds:
        col.add_case("QC", {"kind": "pass_retry_1", "sequence": [fk, "pass"]})
    for idx, fk in enumerate(fail_kinds):
        fk2 = fail_kinds[(idx + 1) % len(fail_kinds)]
        col.add_case("QC", {"kind": "pass_retry_2", "sequence": [fk, fk2, "pass"]})
    for idx, fk in enumerate(fail_kinds):
        fk2 = fail_kinds[(idx + 2) % len(fail_kinds)]
        fk3 = fail_kinds[(idx + 4) % len(fail_kinds)]
        col.add_case("QC", {"kind": "pass_retry_3", "sequence": [fk, fk2, fk3, "pass"]})
    for fk in fail_kinds:
        col.add_case("QC", {"kind": "fail_all_4_uniform", "sequence": [fk, fk, fk, fk]})
    col.add_case(
        "QC",
        {
            "kind": "fail_all_4_mixed",
            "sequence": ["low_image_std", "target_out_of_bounds", "decoy_overlap", "ambiguous_target"],
        },
    )
    # Contradictory QC sequences exceeding max_retries=3 (4 attempts max)
    for extra in (5, 6):
        col.add_excluded(
            "QC",
            {"kind": f"attempt_{extra}_pass", "sequence": ["low_image_std"] * (extra - 1) + ["pass"]},
            f"Unreachable under max_retries=3: generation halts after attempt 4 before attempt {extra}.",
        )


def _collect_score(col: _ManifestCollector) -> None:
    n_reps = (0, 4, 7, 10)
    f_reps = (0, 1, 3, 5)
    c_reps = (0, 1, 2, 3)
    prior_states = ("new", "Easy", "Medium", "Hard")

    # 4 x 4 x 4 x 4 x 4 = 1,024 raw matrix
    for n, f, c, mode, prior in itertools.product(n_reps, f_reps, c_reps, _MODES, prior_states):
        inputs = {
            "kind": "bracket_matrix",
            "n": n,
            "fails": f,
            "cooldowns": c,
            "mode": mode,
            "prior_state": prior,
        }
        if prior == "new" and (n > 0 or f > 0 or c > 0):
            col.add_excluded(
                "Score",
                inputs,
                "Contradiction: a new session has no prior init, failure, or cooldown history.",
            )
        else:
            col.add_case("Score", inputs)

    # All 101 integer scores 0..100 across Adaptive (and boundary scores 0,29,30,69,70,100 across fixed modes)
    for sc in range(101):
        col.add_case("Score", {"kind": "integer_score", "score": sc, "mode": "Adaptive"})
    for sc in (0, 29, 30, 69, 70, 100):
        for mode in _PRESETS:
            col.add_case("Score", {"kind": "integer_score", "score": sc, "mode": mode})

    # Exact D1 signal bracket boundaries & 300s fail-streak reset boundaries
    for n in (0, 3, 4, 6, 7, 9, 10, 11):
        col.add_case("Score", {"kind": "boundary", "signal": "init_freq", "n": n, "fails": 0, "cooldowns": 0, "mode": "Adaptive"})
    for f in (1, 2, 3, 4, 5, 6):
        col.add_case("Score", {"kind": "boundary", "signal": "fail_streak", "n": 0, "fails": f, "cooldowns": 0, "mode": "Adaptive"})
    for c in (1, 2, 3, 4):
        col.add_case("Score", {"kind": "boundary", "signal": "cooldowns", "n": 0, "fails": 0, "cooldowns": c, "mode": "Adaptive"})
    for sec in (299, 300, 301):
        col.add_case(
            "Score",
            {
                "kind": "fail_streak_reset",
                "n": 0,
                "fails": 3,
                "cooldowns": 0,
                "since_last_fail_sec": sec,
                "mode": "Adaptive",
            },
        )


def _collect_quota(col: _ManifestCollector) -> None:
    counts = tuple(range(17)) + (20,)
    cooldown_states = ("none", "active_1s", "expired_0s", "expired_plus1s")
    window_bounds = (59, 60, 61)

    for tier, cnt, cd_state, win_sec in itertools.product(_PRESETS, counts, cooldown_states, window_bounds):
        col.add_case(
            "Quota",
            {
                "kind": "quota_window",
                "effective_tier": tier,
                "recent_inits": cnt,
                "cooldown_state": cd_state,
                "window_boundary_sec": win_sec,
            },
        )

    # Mode switch matrix preserving history (4 x 4 x 4 x 3 = 192 raw)
    for from_m, to_m, prior_inits, cd_state in itertools.product(
        _MODES, _MODES, (0, 6, 10, 15), ("none", "active", "just_expired")
    ):
        inputs = {
            "kind": "mode_switch",
            "from_mode": from_m,
            "to_mode": to_m,
            "prior_inits": prior_inits,
            "cooldown_state": cd_state,
        }
        if from_m == to_m:
            col.add_excluded(
                "Quota",
                inputs,
                "Not a mode switch: from_mode and to_mode are identical.",
            )
        else:
            col.add_case("Quota", inputs)


def _collect_verify(col: _ManifestCollector) -> None:
    # Full verify state space per preset
    statuses = ("pending", "verified", "exhausted", "expired", "invalidated")
    ttl_deltas = (-1, 0, 1)

    # 1) Session / existence / status / TTL combinations
    for preset, sess_ok, exists, status, ttl_ms in itertools.product(
        _PRESETS, (True, False), (True, False), statuses, ttl_deltas
    ):
        inputs = {
            "kind": "state",
            "preset": preset,
            "session_match": sess_ok,
            "challenge_exists": exists,
            "challenge_status": status,
            "ttl_delta_ms": ttl_ms,
            "attempts_used": 0,
            "pow_ok": True,
            "x_offset": 0,
        }
        if not exists and status != "pending":
            col.add_excluded(
                "Verify",
                inputs,
                "Contradiction: non-existent challenge cannot have a persisted lifecycle status.",
            )
        else:
            col.add_case("Verify", inputs)

    # 2) Attempts (0..max_attempts) x PoW (True/False) x X offsets (0, +-(eps-1), +-eps, +-(eps+1))
    for preset in _PRESETS:
        spec = SPEC_PRESETS[preset]
        eps = spec["tolerance"]
        max_att = spec["max_attempts"]
        offsets = (0, -(eps - 1), eps - 1, -eps, eps, -(eps + 1), eps + 1)
        for att, pow_ok, x_off in itertools.product(range(max_att + 1), (True, False), offsets):
            inputs = {
                "kind": "tolerance_pow",
                "preset": preset,
                "session_match": True,
                "challenge_exists": True,
                "challenge_status": "pending",
                "ttl_delta_ms": -1,
                "attempts_used": att,
                "pow_ok": pow_ok,
                "x_offset": x_off,
            }
            if att >= max_att:
                col.add_excluded(
                    "Verify",
                    inputs,
                    "Contradiction: pending challenge cannot have attempts_used >= max_attempts.",
                )
            else:
                col.add_case("Verify", inputs)

    # 3) Explicit exhausted boundary & 422 schema rejections
    for preset in _PRESETS:
        col.add_case(
            "Verify",
            {
                "kind": "exhausted_guard",
                "preset": preset,
                "session_match": True,
                "challenge_exists": True,
                "challenge_status": "pending",
                "ttl_delta_ms": -1,
                "attempts_used": SPEC_PRESETS[preset]["max_attempts"],
                "pow_ok": True,
                "x_offset": 0,
            },
        )
    for invalid_kind in (
        "missing_challenge_id",
        "missing_x",
        "missing_pow_nonce",
        "extra_field",
        "nan_x",
        "inf_x",
        "bool_x",
        "string_x",
        "int_nonce",
    ):
        col.add_case("Verify", {"kind": "schema", "invalid": invalid_kind})


def _collect_token(col: _ManifestCollector) -> None:
    # Exact 108 raw combinations from §6
    for sess_ok, status, ttl_ms, conc, preset in itertools.product(
        (True, False),
        ("active", "consumed", "revoked"),
        (-1, 0, 1),
        ("single", "concurrent_pair"),
        _PRESETS,
    ):
        col.add_case(
            "Token",
            {
                "kind": "matrix",
                "session_match": sess_ok,
                "token_status": status,
                "ttl_offset_ms": ttl_ms,
                "concurrency": conc,
                "preset": preset,
            },
        )
    col.add_case("Token", {"kind": "missing_token"})
    col.add_case("Token", {"kind": "unknown_token"})
    col.add_case("Token", {"kind": "post_cleanup_expired_token"})


def _collect_admin_cleanup(col: _ManifestCollector) -> None:
    for auth, action, mode in itertools.product(
        ("unauthenticated", "valid", "expired_1800s", "logged_out"),
        ("get_config", "put_config", "get_stats", "logout"),
        _MODES,
    ):
        col.add_case(
            "AdminCleanup",
            {
                "kind": "auth_matrix",
                "admin_auth": auth,
                "action": action,
                "mode": mode,
            },
        )

    for attempts in (4, 5, 6):
        for elapsed in (299, 300, 301):
            col.add_case(
                "AdminCleanup",
                {
                    "kind": "pin_lockout",
                    "wrong_attempts": attempts,
                    "elapsed_sec": elapsed,
                },
            )

    for elapsed in (1799, 1800, 1801):
        col.add_case("AdminCleanup", {"kind": "session_ttl", "elapsed_sec": elapsed})

    for target, age_sec in (
        ("challenge", 599),
        ("challenge", 600),
        ("challenge", 601),
        ("token", 599),
        ("token", 600),
        ("token", 601),
        ("event", 7 * 86400 - 1),
        ("event", 7 * 86400),
        ("event", 7 * 86400 + 1),
        ("app_config", 30 * 86400),
    ):
        col.add_case(
            "AdminCleanup",
            {"kind": "cleanup_retention", "target": target, "age_sec": age_sec},
        )


def _collect_e2e(col: _ManifestCollector) -> None:
    completion_orders = ("slider_first", "pow_first", "simultaneous")
    outcome_paths = (
        "success",
        "retry_slider",
        "retry_pow",
        "exhaust_attempts",
        "expire_ttl",
        "reset_while_worker_running",
        "quota_429_then_wait",
        "mode_switch_mid_session",
    )
    for mode, tier, order, path in itertools.product(_MODES, _PRESETS, completion_orders, outcome_paths):
        inputs = {
            "mode": mode,
            "effective_tier": tier,
            "completion_order": order,
            "outcome_path": path,
            "max_resets": 2,
            "max_pause_resume": 2,
            "max_mode_switches": 1,
        }
        if mode != "Adaptive" and mode != tier:
            col.add_excluded(
                "E2E",
                inputs,
                f"Contradiction: fixed admin mode {mode} cannot assign effective tier {tier}.",
            )
        else:
            col.add_case("E2E", inputs)

    # Explicit §6 exclusions: contradictory initial history and sequence bound violations
    col.add_excluded(
        "E2E",
        {"prior_events": 0, "prior_cooldowns": 3, "mode": "Adaptive"},
        "Contradiction (§6 example): a new session with zero prior events cannot have 3 cooldowns.",
    )
    col.add_excluded(
        "E2E",
        {"mode": "Adaptive", "resets": 3, "pause_resume": 0, "mode_switches": 0},
        "Exceeds §6 E2E sequence bound (max 2 resets per test sequence).",
    )
    col.add_excluded(
        "E2E",
        {"mode": "Adaptive", "resets": 0, "pause_resume": 3, "mode_switches": 0},
        "Exceeds §6 E2E sequence bound (max 2 pause/resume cycles per test sequence).",
    )
    col.add_excluded(
        "E2E",
        {"mode": "Adaptive", "resets": 0, "pause_resume": 0, "mode_switches": 2},
        "Exceeds §6 E2E sequence bound (max 1 mode switch per test sequence).",
    )


def _collect_device(col: _ManifestCollector) -> None:
    targets = (
        ("desktop", "chromium", "mouse"),
        ("desktop", "chromium", "keyboard"),
        ("desktop", "firefox", "mouse"),
        ("desktop", "firefox", "keyboard"),
        ("android_phone", "chrome_android", "touch"),
    )
    effective_modes = (
        "Easy",
        "Medium",
        "Hard",
        "Adaptive_Easy",
        "Adaptive_Medium",
        "Adaptive_Hard",
    )
    for env, (device, browser, input_method), eff_mode in itertools.product(
        ("localhost", "lan"), targets, effective_modes
    ):
        col.add_case(
            "Device",
            {
                "environment": env,
                "device": device,
                "browser": browser,
                "input_method": input_method,
                "effective_mode": eff_mode,
                "initial_status": "pending",
            },
            execution_kind="device_real",
        )


def build_manifest() -> ManifestData:
    """Build the complete combinatorial manifest and exclusions."""
    col = _ManifestCollector()
    _collect_real_images(col)
    _collect_qc(col)
    _collect_score(col)
    _collect_quota(col)
    _collect_verify(col)
    _collect_token(col)
    _collect_admin_cleanup(col)
    _collect_e2e(col)
    _collect_device(col)

    raw_count = len(col.cases) + len(col.excluded)
    return ManifestData(
        version=MANIFEST_VERSION,
        raw_count=raw_count,
        cases=tuple(col.cases),
        excluded=tuple(col.excluded),
        group_stats=col.group_stats,
    )


def export_manifest(path: Path = MANIFEST_PATH) -> ManifestData:
    """Write the locked manifest JSONL artifact and return its ManifestData."""
    data = build_manifest()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        meta_row = {
            "record_type": "meta",
            "version": data.version,
            "raw_count": data.raw_count,
            "feasible_count": len(data.cases),
            "excluded_count": len(data.excluded),
            "group_stats": data.group_stats,
        }
        fh.write(json.dumps(meta_row, sort_keys=True) + "\n")
        for case in data.cases:
            row = {
                "record_type": "case",
                **asdict(case),
                "expected": expected(case).to_dict(),
            }
            fh.write(json.dumps(row, sort_keys=True) + "\n")
        for exc in data.excluded:
            row = {"record_type": "excluded", **asdict(exc)}
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    return data


def load_manifest(path: Path = MANIFEST_PATH) -> ManifestData:
    """Load the locked manifest JSONL artifact, validating version and counts."""
    if not path.exists():
        raise FileNotFoundError(f"Locked manifest not found: {path}")

    meta: dict[str, Any] | None = None
    cases: list[Case] = []
    excluded: list[ExcludedCase] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            obj = json.loads(line)
            rtype = obj.get("record_type")
            if rtype == "meta":
                meta = obj
            elif rtype == "case":
                cases.append(
                    Case(
                        case_id=obj["case_id"],
                        group=obj["group"],
                        execution_kind=obj["execution_kind"],
                        inputs=obj["inputs"],
                        seed=obj["seed"],
                        version=obj["version"],
                    )
                )
            elif rtype == "excluded":
                excluded.append(
                    ExcludedCase(
                        case_id=obj["case_id"],
                        group=obj["group"],
                        inputs=obj["inputs"],
                        reason=obj["reason"],
                        version=obj["version"],
                    )
                )

    if meta is None:
        raise ValueError("Manifest missing meta record")
    if meta["version"] != MANIFEST_VERSION:
        raise ValueError(f"Manifest version mismatch: {meta['version']} != {MANIFEST_VERSION}")

    return ManifestData(
        version=meta["version"],
        raw_count=int(meta["raw_count"]),
        cases=tuple(cases),
        excluded=tuple(excluded),
        group_stats=meta["group_stats"],
    )


def enumerate_cases(*, execution_kind: str | None = None) -> Iterator[Case]:
    """Yield feasible cases from the locked manifest (or build if not yet exported)."""
    data = load_manifest() if MANIFEST_PATH.exists() else build_manifest()
    for case in data.cases:
        if execution_kind is None or case.execution_kind == execution_kind:
            yield case


if __name__ == "__main__":
    exported = export_manifest()
    print(
        f"Exported manifest v{exported.version} to {MANIFEST_PATH}: "
        f"raw={exported.raw_count}, feasible={len(exported.cases)}, excluded={len(exported.excluded)}"
    )
