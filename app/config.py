"""Centralized configuration for Hybrid CAPTCHA."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

BASE_DIR = Path(__file__).resolve().parent.parent
SUPPORTED_MODES: tuple[str, ...] = ("Easy", "Medium", "Hard", "Adaptive")


@dataclass(frozen=True)
class PresetConfig:
    """Immutable difficulty preset parameters matching ARCHITECTURE.md §5."""

    name: str
    image_width: int
    image_height: int
    puzzle_size: int
    noise_percent: float
    blur_radius: float
    decoy_count: int
    tolerance: int
    challenge_ttl_sec: int
    max_attempts: int
    pow_k_base: int
    pow_k_max: int
    init_limit_per_min: int
    cooldown_sec: int
    token_ttl_sec: int

    @property
    def noise_ratio(self) -> float:
        """Return noise percentage expressed as a 0..1 ratio."""
        return self.noise_percent / 100.0


def build_default_presets() -> dict[str, PresetConfig]:
    """Return Easy, Medium, Hard presets verbatim from ARCHITECTURE.md §5."""
    return {
        "Easy": PresetConfig(
            name="Easy",
            image_width=360,
            image_height=200,
            puzzle_size=64,
            noise_percent=0.0,
            blur_radius=0.0,
            decoy_count=0,
            tolerance=8,
            challenge_ttl_sec=120,
            max_attempts=5,
            pow_k_base=6,
            pow_k_max=9,
            init_limit_per_min=15,
            cooldown_sec=60,
            token_ttl_sec=300,
        ),
        "Medium": PresetConfig(
            name="Medium",
            image_width=360,
            image_height=200,
            puzzle_size=54,
            noise_percent=3.0,
            blur_radius=0.5,
            decoy_count=1,
            tolerance=5,
            challenge_ttl_sec=90,
            max_attempts=3,
            pow_k_base=7,
            pow_k_max=10,
            init_limit_per_min=10,
            cooldown_sec=120,
            token_ttl_sec=300,
        ),
        "Hard": PresetConfig(
            name="Hard",
            image_width=360,
            image_height=200,
            puzzle_size=44,
            noise_percent=6.0,
            blur_radius=1.0,
            decoy_count=2,
            tolerance=3,
            challenge_ttl_sec=60,
            max_attempts=2,
            pow_k_base=8,
            pow_k_max=11,
            init_limit_per_min=6,
            cooldown_sec=240,
            token_ttl_sec=180,
        ),
    }


@dataclass(frozen=True)
class PowConfig:
    """Argon2id PoW algorithm parameters (ARCHITECTURE.md §4.2)."""

    mem_kb: int = 1024
    time_cost: int = 1
    parallelism: int = 1
    hash_len: int = 32
    salt_bytes: int = 16


@dataclass(frozen=True)
class AdaptiveConfig:
    """Adaptive scoring and tier thresholds (D1 & D2)."""

    rate_window_sec: int = 60
    fail_streak_reset_sec: int = 300
    cooldown_history_window_sec: int = 1800
    # Upper-inclusive count thresholds -> score; counts above last upper bound use max_score.
    init_freq_brackets: tuple[tuple[int, int], ...] = ((3, 0), (6, 10), (9, 30))
    init_freq_max_score: int = 40
    fail_streak_brackets: tuple[tuple[int, int], ...] = ((0, 0), (2, 10), (4, 20))
    fail_streak_max_score: int = 35
    cooldown_brackets: tuple[tuple[int, int], ...] = ((0, 0), (1, 10), (2, 15))
    cooldown_max_score: int = 25
    tier_lower_bounds: dict[str, int] = field(
        default_factory=lambda: {"Easy": 0, "Medium": 30, "Hard": 70}
    )
    pow_score_step: int = 10


@dataclass(frozen=True)
class QCConfig:
    """Slider puzzle generation quality-control thresholds (ARCHITECTURE.md §4.1.4)."""

    max_retries: int = 3
    min_image_std: float = 12.0
    min_edge_energy: float = 8.0
    min_target_contrast: float = 5.0
    border_margin_px: int = 8
    min_target_x_offset_px: int = 64
    min_decoy_separation_px: int = 10
    max_ambiguity_similarity: float = 0.92


@dataclass(frozen=True)
class RetentionConfig:
    """Data retention TTLs and lazy cleanup cadence (ARCHITECTURE.md §6.3 & D4)."""

    challenge_retention_sec: int = 600
    token_retention_sec: int = 600
    rate_history_window_sec: int = 60
    cooldown_history_window_sec: int = 1800
    event_retention_sec: int = 7 * 86400
    cleanup_interval_sec: int = 60


@dataclass(frozen=True)
class SessionConfig:
    """Widget session cookie settings (ARCHITECTURE.md §4.3)."""

    cookie_name: str = "hc_session"
    session_secret: str = ""


@dataclass(frozen=True)
class AdminConfig:
    """Admin authentication and session settings (ARCHITECTURE.md §7.1–7.2 & D5)."""

    pin: str = ""
    session_ttl_sec: int = 1800
    max_failed_attempts: int = 5
    lockout_sec: int = 300
    cookie_name: str = "hc_admin_session"
    session_secret: str = ""


@dataclass(frozen=True)
class Settings:
    """Application settings container returned by load_settings()."""

    base_dir: Path
    db_path: Path
    dataset_dir: Path
    static_dir: Path
    default_mode: str
    supported_modes: tuple[str, ...]
    presets: dict[str, PresetConfig]
    pow: PowConfig
    adaptive: AdaptiveConfig
    qc: QCConfig
    retention: RetentionConfig
    session: SessionConfig
    admin: AdminConfig


def _resolve_path(raw: str | Path, base_dir: Path) -> Path:
    path = Path(raw)
    return path if path.is_absolute() else (base_dir / path)


def load_settings(
    *,
    env_file: Path | None = None,
    load_env: bool = True,
    **overrides: Any,
) -> Settings:
    """Load application Settings from .env, environment variables, and explicit overrides."""
    base_dir = Path(overrides.pop("base_dir", BASE_DIR)).resolve()
    env_values: dict[str, str] = {}
    if load_env:
        target_env = env_file if env_file is not None else (base_dir / ".env")
        if target_env.exists():
            raw_values = dotenv_values(target_env)
            env_values = {k: v for k, v in raw_values.items() if v is not None}

    def get_str(key: str, default: str = "") -> str:
        if key in overrides and overrides[key] is not None:
            return str(overrides[key])
        if key in os.environ:
            return os.environ[key]
        return env_values.get(key, default)

    default_mode = str(overrides.get("default_mode") or get_str("DEFAULT_MODE", "Easy"))
    if default_mode not in SUPPORTED_MODES:
        raise ValueError(f"Unsupported DEFAULT_MODE: {default_mode!r}")

    db_raw = overrides.get("db_path") or get_str("DB_PATH", "data/hybrid_captcha.db")
    dataset_raw = overrides.get("dataset_dir") or get_str("DATASET_DIR", "dataset")
    static_raw = overrides.get("static_dir") or "app/static"

    session_secret = str(
        overrides.get("session_secret")
        or get_str("SESSION_SECRET")
        or secrets.token_hex(32)
    )
    admin_secret = str(
        overrides.get("admin_session_secret")
        or get_str("ADMIN_SESSION_SECRET")
        or secrets.token_hex(32)
    )
    admin_pin = str(overrides["admin_pin"]) if "admin_pin" in overrides else get_str("ADMIN_PIN", "")

    return Settings(
        base_dir=base_dir,
        db_path=_resolve_path(db_raw, base_dir),
        dataset_dir=_resolve_path(dataset_raw, base_dir),
        static_dir=_resolve_path(static_raw, base_dir),
        default_mode=default_mode,
        supported_modes=SUPPORTED_MODES,
        presets=overrides.get("presets") or build_default_presets(),
        pow=overrides.get("pow") or PowConfig(),
        adaptive=overrides.get("adaptive") or AdaptiveConfig(),
        qc=overrides.get("qc") or QCConfig(),
        retention=overrides.get("retention") or RetentionConfig(),
        session=SessionConfig(session_secret=session_secret),
        admin=AdminConfig(pin=admin_pin, session_secret=admin_secret),
    )
