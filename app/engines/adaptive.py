"""Adaptive risk scoring, tier classification, and PoW difficulty selection (D1 & D2)."""

from __future__ import annotations

from app.config import AdaptiveConfig, PresetConfig, Settings


def _score_brackets(
    value: int,
    brackets: tuple[tuple[int, int], ...],
    max_score: int,
) -> int:
    clamped = max(0, int(value))
    for upper, points in brackets:
        if clamped <= upper:
            return points
    return max_score


def score(
    n: int,
    fails: int,
    cooldowns: int,
    cfg: AdaptiveConfig | None = None,
) -> int:
    """Compute total adaptive risk score (0..100) from recent inits, fail streak, and cooldowns."""
    c = cfg if cfg is not None else AdaptiveConfig()
    freq_pts = _score_brackets(n, c.init_freq_brackets, c.init_freq_max_score)
    fail_pts = _score_brackets(fails, c.fail_streak_brackets, c.fail_streak_max_score)
    cd_pts = _score_brackets(cooldowns, c.cooldown_brackets, c.cooldown_max_score)
    return freq_pts + fail_pts + cd_pts


def tier(risk_score: int, cfg: AdaptiveConfig | None = None) -> str:
    """Map an integer risk score to Easy / Medium / Hard per D2 thresholds."""
    c = cfg if cfg is not None else AdaptiveConfig()
    if risk_score >= c.tier_lower_bounds["Hard"]:
        return "Hard"
    if risk_score >= c.tier_lower_bounds["Medium"]:
        return "Medium"
    return "Easy"


def adaptive_pow_k(
    preset: PresetConfig,
    risk_score: int,
    cfg: AdaptiveConfig | None = None,
) -> int:
    """Compute adaptive PoW difficulty k = min(k_max, k_base + floor((score - lower_bound) / 10))."""
    c = cfg if cfg is not None else AdaptiveConfig()
    lower_bound = c.tier_lower_bounds[preset.name]
    step_bonus = max(0, (int(risk_score) - lower_bound) // c.pow_score_step)
    return min(preset.pow_k_max, preset.pow_k_base + step_bonus)


def resolve_difficulty(
    mode: str,
    risk_score: int,
    settings: Settings,
) -> tuple[PresetConfig, int]:
    """Resolve effective PresetConfig and PoW k for fixed or Adaptive mode."""
    if mode in settings.presets:
        preset = settings.presets[mode]
        return preset, preset.pow_k_base
    if mode == "Adaptive":
        tier_name = tier(risk_score, settings.adaptive)
        preset = settings.presets[tier_name]
        k = adaptive_pow_k(preset, risk_score, settings.adaptive)
        return preset, k
    raise ValueError(f"Unsupported mode: {mode!r}")
