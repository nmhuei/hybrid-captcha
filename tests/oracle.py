"""Independent specification oracle for Hybrid CAPTCHA (T09).

Implements ARCHITECTURE.md §5 and D1–D5 decision tables from scratch without
importing or calling any module under ``app``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

# Independent reference tables from ARCHITECTURE.md §5
SPEC_PRESETS: dict[str, dict[str, Any]] = {
    "Easy": {
        "image_width": 360,
        "image_height": 200,
        "puzzle_size": 64,
        "noise_percent": 0.0,
        "blur_radius": 0.0,
        "decoy_count": 0,
        "tolerance": 8,
        "challenge_ttl_sec": 120,
        "max_attempts": 5,
        "pow_k_base": 6,
        "pow_k_max": 9,
        "init_limit_per_min": 15,
        "cooldown_sec": 60,
        "token_ttl_sec": 300,
    },
    "Medium": {
        "image_width": 360,
        "image_height": 200,
        "puzzle_size": 54,
        "noise_percent": 3.0,
        "blur_radius": 0.5,
        "decoy_count": 1,
        "tolerance": 5,
        "challenge_ttl_sec": 90,
        "max_attempts": 3,
        "pow_k_base": 7,
        "pow_k_max": 10,
        "init_limit_per_min": 10,
        "cooldown_sec": 120,
        "token_ttl_sec": 300,
    },
    "Hard": {
        "image_width": 360,
        "image_height": 200,
        "puzzle_size": 44,
        "noise_percent": 6.0,
        "blur_radius": 1.0,
        "decoy_count": 2,
        "tolerance": 3,
        "challenge_ttl_sec": 60,
        "max_attempts": 2,
        "pow_k_base": 8,
        "pow_k_max": 11,
        "init_limit_per_min": 6,
        "cooldown_sec": 240,
        "token_ttl_sec": 180,
    },
}

_TIER_LOWER_BOUNDS: dict[str, int] = {"Easy": 0, "Medium": 30, "Hard": 70}
_MAX_QC_ATTEMPTS = 4
_FAIL_STREAK_RESET_SEC = 300
_RATE_WINDOW_SEC = 60
_RETENTION_SEC = 600
_EVENT_RETENTION_SEC = 7 * 86400
_ADMIN_LOCKOUT_SEC = 300
_ADMIN_SESSION_TTL_SEC = 1800


@dataclass(frozen=True)
class Expected:
    """Normalized expected outcome produced by the independent oracle."""

    case_id: str
    group: str
    status: str
    outcome: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _score_from_signals(init_count: int, fail_streak: int, cooldown_count: int) -> int:
    if init_count <= 3:
        s_init = 0
    elif init_count <= 6:
        s_init = 10
    elif init_count <= 9:
        s_init = 30
    else:
        s_init = 40

    if fail_streak <= 0:
        s_fail = 0
    elif fail_streak <= 2:
        s_fail = 10
    elif fail_streak <= 4:
        s_fail = 20
    else:
        s_fail = 35

    if cooldown_count <= 0:
        s_cd = 0
    elif cooldown_count == 1:
        s_cd = 10
    elif cooldown_count == 2:
        s_cd = 15
    else:
        s_cd = 25

    return s_init + s_fail + s_cd


def _tier_from_score(score: int) -> str:
    if score < 30:
        return "Easy"
    if score < 70:
        return "Medium"
    return "Hard"


def _pow_k_for(mode: str, score: int) -> tuple[str, int]:
    if mode != "Adaptive":
        p = SPEC_PRESETS[mode]
        return mode, p["pow_k_base"]
    effective_tier = _tier_from_score(score)
    p = SPEC_PRESETS[effective_tier]
    lb = _TIER_LOWER_BOUNDS[effective_tier]
    k = min(p["pow_k_max"], p["pow_k_base"] + (score - lb) // 10)
    return effective_tier, k


def _eval_real_images(case: Any) -> Expected:
    inp = case.inputs
    preset = SPEC_PRESETS[inp["preset"]]
    return Expected(
        case_id=case.case_id,
        group=case.group,
        status="valid_or_qc_filtered",
        outcome={
            "width": preset["image_width"],
            "height": preset["image_height"],
            "puzzle_size": preset["puzzle_size"],
            "decoy_count": preset["decoy_count"],
            "tolerance": preset["tolerance"],
            "edges": inp["edges"],
            "no_metadata_leak": True,
        },
    )


def _eval_qc(case: Any) -> Expected:
    seq: list[str] = list(case.inputs["sequence"])
    for idx, item in enumerate(seq[:_MAX_QC_ATTEMPTS], start=1):
        if item == "pass":
            return Expected(
                case_id=case.case_id,
                group=case.group,
                status="pass",
                outcome={"attempts_used": idx, "passed": True, "failed_reasons": seq[: idx - 1]},
            )
    return Expected(
        case_id=case.case_id,
        group=case.group,
        status="error",
        outcome={
            "attempts_used": _MAX_QC_ATTEMPTS,
            "passed": False,
            "failed_reasons": seq[:_MAX_QC_ATTEMPTS],
        },
    )


def _eval_score(case: Any) -> Expected:
    inp = case.inputs
    kind = inp["kind"]
    if kind == "integer_score":
        sc = int(inp["score"])
        mode = inp["mode"]
        tier, k = _pow_k_for(mode, sc)
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="pass",
            outcome={"score": sc, "effective_tier": tier, "pow_k": k},
        )

    since_fail = inp.get("since_last_fail_sec")
    effective_fails = int(inp["fails"])
    if effective_fails > 0 and since_fail is not None and int(since_fail) >= _FAIL_STREAK_RESET_SEC:
        effective_fails = 0
    sc = _score_from_signals(int(inp["n"]), effective_fails, int(inp["cooldowns"]))
    tier, k = _pow_k_for(inp["mode"], sc)
    return Expected(
        case_id=case.case_id,
        group=case.group,
        status="pass",
        outcome={"score": sc, "effective_tier": tier, "pow_k": k},
    )


def _eval_quota(case: Any) -> Expected:
    inp = case.inputs
    kind = inp["kind"]
    if kind == "quota_window":
        tier = inp["effective_tier"]
        limit = SPEC_PRESETS[tier]["init_limit_per_min"]
        cooldown_sec = SPEC_PRESETS[tier]["cooldown_sec"]
        cd_state = inp["cooldown_state"]
        recent_inits = int(inp["recent_inits"])
        win_sec = int(inp["window_boundary_sec"])

        if cd_state == "active_1s":
            return Expected(
                case_id=case.case_id,
                group=case.group,
                status="http_429",
                outcome={"http_status": 429, "allowed": False, "retry_after": 1, "prior_revoked": True},
            )

        effective_inits = max(0, recent_inits - 1) if win_sec >= _RATE_WINDOW_SEC and recent_inits > 0 else recent_inits
        if effective_inits >= limit:
            return Expected(
                case_id=case.case_id,
                group=case.group,
                status="http_429",
                outcome={
                    "http_status": 429,
                    "allowed": False,
                    "retry_after": cooldown_sec,
                    "prior_revoked": True,
                },
            )
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="http_200",
            outcome={"http_status": 200, "allowed": True, "prior_revoked": True},
        )

    # Mode switch preserving history
    to_mode = inp["to_mode"]
    prior_inits = int(inp["prior_inits"])
    cd_state = inp["cooldown_state"]
    if cd_state == "active":
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="http_429",
            outcome={"http_status": 429, "allowed": False, "prior_revoked": True},
        )

    effective_tier = _tier_from_score(_score_from_signals(prior_inits, 0, 0)) if to_mode == "Adaptive" else to_mode
    limit = SPEC_PRESETS[effective_tier]["init_limit_per_min"]
    if prior_inits >= limit:
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="http_429",
            outcome={
                "http_status": 429,
                "allowed": False,
                "retry_after": SPEC_PRESETS[effective_tier]["cooldown_sec"],
                "effective_tier": effective_tier,
                "prior_revoked": True,
            },
        )
    return Expected(
        case_id=case.case_id,
        group=case.group,
        status="http_200",
        outcome={"http_status": 200, "allowed": True, "effective_tier": effective_tier, "prior_revoked": True},
    )


def _eval_verify(case: Any) -> Expected:
    inp = case.inputs
    if inp["kind"] == "schema":
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="http_422",
            outcome={"http_status": 422},
        )

    preset = SPEC_PRESETS[inp["preset"]]
    max_attempts = preset["max_attempts"]
    tolerance = preset["tolerance"]

    if not inp["session_match"] or not inp["challenge_exists"] or inp["challenge_status"] != "pending":
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="http_400",
            outcome={"http_status": 400, "verified": False, "reason": "challenge_unavailable"},
        )

    if int(inp["ttl_delta_ms"]) >= 0:
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="http_200",
            outcome={"http_status": 200, "verified": False, "reason": "reset", "attempts_left": 0},
        )

    attempts_used = int(inp["attempts_used"])
    if attempts_used >= max_attempts:
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="http_200",
            outcome={"http_status": 200, "verified": False, "reason": "reset", "attempts_left": 0},
        )

    slider_ok = abs(int(inp["x_offset"])) <= tolerance
    pow_ok = bool(inp["pow_ok"])
    if pow_ok and slider_ok:
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="http_200",
            outcome={"http_status": 200, "verified": True, "token_issued": True, "snap_x": True},
        )

    new_attempts = attempts_used + 1
    attempts_left = max(0, max_attempts - new_attempts)
    if new_attempts >= max_attempts:
        reason = "reset"
    elif not pow_ok:
        reason = "retry_pow"
    else:
        reason = "retry_slider"

    return Expected(
        case_id=case.case_id,
        group=case.group,
        status="http_200",
        outcome={"http_status": 200, "verified": False, "reason": reason, "attempts_left": attempts_left},
    )


def _eval_token(case: Any) -> Expected:
    inp = case.inputs
    if inp["kind"] == "missing_token":
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="http_422",
            outcome={"http_status": 422, "ok": False},
        )
    if inp["kind"] != "matrix":
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="http_400",
            outcome={"http_status": 400, "ok": False},
        )

    valid_single = (
        bool(inp["session_match"])
        and inp["token_status"] == "active"
        and int(inp["ttl_offset_ms"]) < 0
    )
    if inp["concurrency"] == "single":
        if valid_single:
            return Expected(
                case_id=case.case_id,
                group=case.group,
                status="http_200",
                outcome={"http_status": 200, "ok": True},
            )
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="http_400",
            outcome={"http_status": 400, "ok": False},
        )

    # concurrent_pair
    if valid_single:
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="http_200_400",
            outcome={"http_statuses": [200, 400]},
        )
    return Expected(
        case_id=case.case_id,
        group=case.group,
        status="http_400_400",
        outcome={"http_statuses": [400, 400]},
    )


def _eval_admin_cleanup(case: Any) -> Expected:
    inp = case.inputs
    kind = inp["kind"]
    if kind == "auth_matrix":
        auth = inp["admin_auth"]
        action = inp["action"]
        if action == "logout":
            return Expected(
                case_id=case.case_id,
                group=case.group,
                status="http_200",
                outcome={"http_status": 200, "ok": True},
            )
        if auth != "valid":
            return Expected(
                case_id=case.case_id,
                group=case.group,
                status="http_401",
                outcome={"http_status": 401},
            )
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="http_200",
            outcome={"http_status": 200, "mode": inp["mode"]},
        )

    if kind == "pin_lockout":
        attempts = int(inp["wrong_attempts"])
        elapsed = int(inp["elapsed_sec"])
        if attempts == 5:
            return Expected(
                case_id=case.case_id,
                group=case.group,
                status="http_429",
                outcome={"http_status": 429, "retry_after": _ADMIN_LOCKOUT_SEC},
            )
        if attempts >= 6 and elapsed < _ADMIN_LOCKOUT_SEC:
            return Expected(
                case_id=case.case_id,
                group=case.group,
                status="http_429",
                outcome={"http_status": 429, "retry_after": _ADMIN_LOCKOUT_SEC - elapsed},
            )
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="http_401",
            outcome={"http_status": 401},
        )

    if kind == "session_ttl":
        elapsed = int(inp["elapsed_sec"])
        if elapsed >= _ADMIN_SESSION_TTL_SEC:
            return Expected(
                case_id=case.case_id,
                group=case.group,
                status="http_401",
                outcome={"http_status": 401},
            )
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="http_200",
            outcome={"http_status": 200},
        )

    # cleanup_retention
    target = inp["target"]
    age_sec = int(inp["age_sec"])
    if target == "app_config":
        deleted = False
    elif target == "event":
        deleted = age_sec > _EVENT_RETENTION_SEC
    else:
        deleted = age_sec > _RETENTION_SEC
    return Expected(
        case_id=case.case_id,
        group=case.group,
        status="pass",
        outcome={"deleted": deleted, "app_config_preserved": True},
    )


def _eval_e2e(case: Any) -> Expected:
    inp = case.inputs
    outcome = inp["outcome_path"]
    if outcome == "success":
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="pass",
            outcome={"verified": True, "submit_status": 200, "token_consumed": True},
        )
    if outcome == "quota_429_then_wait":
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="pass",
            outcome={"initial_http": 429, "after_cooldown_http": 200, "submit_status": 200},
        )
    if outcome == "reset_while_worker_running":
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="pass",
            outcome={"stale_worker_ignored": True, "new_challenge_verified": True, "submit_status": 200},
        )
    if outcome == "exhaust_attempts":
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="pass",
            outcome={"final_verify_reason": "reset", "attempts_left": 0, "token_issued": False},
        )
    if outcome == "expire_ttl":
        return Expected(
            case_id=case.case_id,
            group=case.group,
            status="pass",
            outcome={"final_verify_reason": "reset", "token_issued": False},
        )
    return Expected(
        case_id=case.case_id,
        group=case.group,
        status="pass",
        outcome={"retry_reason": outcome, "eventually_verified": True, "submit_status": 200},
    )


def _eval_device(case: Any) -> Expected:
    return Expected(
        case_id=case.case_id,
        group=case.group,
        status="pending_device",
        outcome={"execution_kind": "device_real", "initial_status": "pending", "submit_status": 200},
    )


_EVALUATORS = {
    "RealImages": _eval_real_images,
    "QC": _eval_qc,
    "Score": _eval_score,
    "Quota": _eval_quota,
    "Verify": _eval_verify,
    "Token": _eval_token,
    "AdminCleanup": _eval_admin_cleanup,
    "E2E": _eval_e2e,
    "Device": _eval_device,
}


def expected(case: Any) -> Expected:
    """Compute independent oracle expectation for a Case."""
    evaluator = _EVALUATORS.get(case.group)
    if evaluator is None:
        raise ValueError(f"Unknown test case group: {case.group!r}")
    return evaluator(case)
