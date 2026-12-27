"""Centralized configuration for Hybrid CAPTCHA loaded from config.toml and .env."""

from __future__ import annotations

import os
import secrets
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_FILE = BASE_DIR / "config.toml"


@lru_cache(maxsize=8)
def _read_toml_cached(resolved_path: str) -> dict[str, Any]:
    path = Path(resolved_path)
    if not path.is_file():
        raise FileNotFoundError(f"Configuration file not found: {path}")
    with path.open("rb") as fh:
        return tomllib.load(fh)


def load_toml_data(config_file: Path | None = None, *, base_dir: Path = BASE_DIR) -> dict[str, Any]:
    """Load and parse a TOML configuration file (defaults to BASE_DIR / 'config.toml')."""
    if config_file is None:
        target = base_dir / "config.toml"
        if not target.is_file():
            target = DEFAULT_CONFIG_FILE
    else:
        target = config_file if config_file.is_absolute() else (base_dir / config_file)
    resolved = target.resolve()
    if resolved == DEFAULT_CONFIG_FILE.resolve():
        return _read_toml_cached(str(resolved))
    if not resolved.is_file():
        raise FileNotFoundError(f"Configuration file not found: {resolved}")
    with resolved.open("rb") as fh:
        return tomllib.load(fh)


def _default_section(section: str) -> dict[str, Any]:
    return dict(load_toml_data()[section])


def _default_field(section: str, key: str) -> Any:
    return field(default_factory=lambda: _default_section(section)[key])


def _parse_brackets(raw: Any) -> tuple[tuple[int, int], ...]:
    return tuple((int(pair[0]), int(pair[1])) for pair in raw)


def get_default_mode(config_data: dict[str, Any] | None = None) -> str:
    """Return the configured default mode from config.toml."""
    data = config_data if config_data is not None else load_toml_data()
    return str(data["app"]["default_mode"])


def get_supported_modes(config_data: dict[str, Any] | None = None) -> tuple[str, ...]:
    """Return supported difficulty modes from config.toml."""
    data = config_data if config_data is not None else load_toml_data()
    return tuple(str(m) for m in data["app"]["supported_modes"])


@dataclass(frozen=True)
class PresetConfig:
    """Immutable difficulty preset parameters loaded from config.toml."""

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


def build_presets_from_data(data: dict[str, Any]) -> dict[str, PresetConfig]:
    """Build ordered Easy, Medium, Hard PresetConfig dictionary from parsed TOML data."""
    raw_presets = data["presets"]
    result: dict[str, PresetConfig] = {}
    for name, cfg in raw_presets.items():
        result[str(name)] = PresetConfig(
            name=str(name),
            image_width=int(cfg["image_width"]),
            image_height=int(cfg["image_height"]),
            puzzle_size=int(cfg["puzzle_size"]),
            noise_percent=float(cfg["noise_percent"]),
            blur_radius=float(cfg["blur_radius"]),
            decoy_count=int(cfg["decoy_count"]),
            tolerance=int(cfg["tolerance"]),
            challenge_ttl_sec=int(cfg["challenge_ttl_sec"]),
            max_attempts=int(cfg["max_attempts"]),
            pow_k_base=int(cfg["pow_k_base"]),
            pow_k_max=int(cfg["pow_k_max"]),
            init_limit_per_min=int(cfg["init_limit_per_min"]),
            cooldown_sec=int(cfg["cooldown_sec"]),
            token_ttl_sec=int(cfg["token_ttl_sec"]),
        )
    return result


def build_default_presets() -> dict[str, PresetConfig]:
    """Return presets loaded from the default config.toml."""
    return build_presets_from_data(load_toml_data())


@dataclass(frozen=True)
class PowConfig:
    """Argon2id PoW algorithm parameters loaded from config.toml."""

    mem_kb: int = _default_field("pow", "mem_kb")
    time_cost: int = _default_field("pow", "time_cost")
    parallelism: int = _default_field("pow", "parallelism")
    hash_len: int = _default_field("pow", "hash_len")
    salt_bytes: int = _default_field("pow", "salt_bytes")

    @classmethod
    def from_data(cls, raw: dict[str, Any]) -> PowConfig:
        return cls(
            mem_kb=int(raw["mem_kb"]),
            time_cost=int(raw["time_cost"]),
            parallelism=int(raw["parallelism"]),
            hash_len=int(raw["hash_len"]),
            salt_bytes=int(raw["salt_bytes"]),
        )


@dataclass(frozen=True)
class AdaptiveConfig:
    """Adaptive scoring and tier thresholds loaded from config.toml."""

    rate_window_sec: int = _default_field("adaptive", "rate_window_sec")
    fail_streak_reset_sec: int = _default_field("adaptive", "fail_streak_reset_sec")
    cooldown_history_window_sec: int = _default_field("adaptive", "cooldown_history_window_sec")
    init_freq_brackets: tuple[tuple[int, int], ...] = field(
        default_factory=lambda: _parse_brackets(_default_section("adaptive")["init_freq_brackets"])
    )
    init_freq_max_score: int = _default_field("adaptive", "init_freq_max_score")
    fail_streak_brackets: tuple[tuple[int, int], ...] = field(
        default_factory=lambda: _parse_brackets(_default_section("adaptive")["fail_streak_brackets"])
    )
    fail_streak_max_score: int = _default_field("adaptive", "fail_streak_max_score")
    cooldown_brackets: tuple[tuple[int, int], ...] = field(
        default_factory=lambda: _parse_brackets(_default_section("adaptive")["cooldown_brackets"])
    )
    cooldown_max_score: int = _default_field("adaptive", "cooldown_max_score")
    tier_lower_bounds: dict[str, int] = field(
        default_factory=lambda: {
            str(k): int(v) for k, v in _default_section("adaptive")["tier_lower_bounds"].items()
        }
    )
    pow_score_step: int = _default_field("adaptive", "pow_score_step")

    @classmethod
    def from_data(cls, raw: dict[str, Any]) -> AdaptiveConfig:
        return cls(
            rate_window_sec=int(raw["rate_window_sec"]),
            fail_streak_reset_sec=int(raw["fail_streak_reset_sec"]),
            cooldown_history_window_sec=int(raw["cooldown_history_window_sec"]),
            init_freq_brackets=_parse_brackets(raw["init_freq_brackets"]),
            init_freq_max_score=int(raw["init_freq_max_score"]),
            fail_streak_brackets=_parse_brackets(raw["fail_streak_brackets"]),
            fail_streak_max_score=int(raw["fail_streak_max_score"]),
            cooldown_brackets=_parse_brackets(raw["cooldown_brackets"]),
            cooldown_max_score=int(raw["cooldown_max_score"]),
            tier_lower_bounds={
                str(k): int(v) for k, v in raw["tier_lower_bounds"].items()
            },
            pow_score_step=int(raw["pow_score_step"]),
        )


@dataclass(frozen=True)
class QCConfig:
    """Slider puzzle generation quality-control thresholds loaded from config.toml."""

    max_retries: int = _default_field("qc", "max_retries")
    min_image_std: float = _default_field("qc", "min_image_std")
    min_edge_energy: float = _default_field("qc", "min_edge_energy")
    min_target_contrast: float = _default_field("qc", "min_target_contrast")
    border_margin_px: int = _default_field("qc", "border_margin_px")
    min_target_x_offset_px: int = _default_field("qc", "min_target_x_offset_px")
    min_decoy_separation_px: int = _default_field("qc", "min_decoy_separation_px")
    max_ambiguity_similarity: float = _default_field("qc", "max_ambiguity_similarity")
    generation_rounds: int = _default_field("qc", "generation_rounds")

    @classmethod
    def from_data(cls, raw: dict[str, Any]) -> QCConfig:
        return cls(
            max_retries=int(raw["max_retries"]),
            min_image_std=float(raw["min_image_std"]),
            min_edge_energy=float(raw["min_edge_energy"]),
            min_target_contrast=float(raw["min_target_contrast"]),
            border_margin_px=int(raw["border_margin_px"]),
            min_target_x_offset_px=int(raw["min_target_x_offset_px"]),
            min_decoy_separation_px=int(raw["min_decoy_separation_px"]),
            max_ambiguity_similarity=float(raw["max_ambiguity_similarity"]),
            generation_rounds=int(raw.get("generation_rounds", _default_section("qc")["generation_rounds"])),
        )


@dataclass(frozen=True)
class RetentionConfig:
    """Data retention TTLs and lazy cleanup cadence loaded from config.toml."""

    challenge_retention_sec: int = _default_field("retention", "challenge_retention_sec")
    token_retention_sec: int = _default_field("retention", "token_retention_sec")
    rate_history_window_sec: int = _default_field("retention", "rate_history_window_sec")
    cooldown_history_window_sec: int = _default_field("retention", "cooldown_history_window_sec")
    event_retention_sec: int = _default_field("retention", "event_retention_sec")
    cleanup_interval_sec: int = _default_field("retention", "cleanup_interval_sec")

    @classmethod
    def from_data(cls, raw: dict[str, Any]) -> RetentionConfig:
        return cls(
            challenge_retention_sec=int(raw["challenge_retention_sec"]),
            token_retention_sec=int(raw["token_retention_sec"]),
            rate_history_window_sec=int(raw["rate_history_window_sec"]),
            cooldown_history_window_sec=int(raw["cooldown_history_window_sec"]),
            event_retention_sec=int(raw["event_retention_sec"]),
            cleanup_interval_sec=int(raw["cleanup_interval_sec"]),
        )


@dataclass(frozen=True)
class SessionConfig:
    """Widget session cookie settings (cookie name from config.toml, secret from .env)."""

    cookie_name: str = _default_field("session", "cookie_name")
    session_secret: str = ""
    secret_is_temporary: bool = False


@dataclass(frozen=True)
class UserAuthConfig:
    """User authentication session cookie settings loaded from config.toml."""

    cookie_name: str = _default_field("user_auth", "cookie_name")
    session_ttl_sec: int = _default_field("user_auth", "session_ttl_sec")

    @classmethod
    def from_data(cls, raw: dict[str, Any]) -> UserAuthConfig:
        return cls(
            cookie_name=str(raw["cookie_name"]),
            session_ttl_sec=int(raw["session_ttl_sec"]),
        )


@dataclass(frozen=True)
class AdminConfig:
    """Admin authentication and session settings (PIN/secret from .env, limits from config.toml)."""

    pin: str = ""
    session_ttl_sec: int = _default_field("admin", "session_ttl_sec")
    max_failed_attempts: int = _default_field("admin", "max_failed_attempts")
    lockout_sec: int = _default_field("admin", "lockout_sec")
    attempts_kept_sec: int = _default_field("admin", "attempts_kept_sec")
    cookie_name: str = _default_field("admin", "cookie_name")
    session_secret: str = ""
    secret_is_temporary: bool = False


@dataclass(frozen=True)
class ServerConfig:
    """Backend API server bind settings loaded from config.toml."""

    host: str = _default_field("server", "host")
    port: int = _default_field("server", "port")

    @classmethod
    def from_data(cls, raw: dict[str, Any]) -> ServerConfig:
        return cls(host=str(raw["host"]), port=int(raw["port"]))


@dataclass(frozen=True)
class ClientConfig:
    """Standalone frontend client server settings loaded from config.toml."""

    host: str = _default_field("client", "host")
    port: int = _default_field("client", "port")
    api_url: str = _default_field("client", "api_url")
    api_timeout_sec: float = _default_field("client", "api_timeout_sec")

    @classmethod
    def from_data(cls, raw: dict[str, Any]) -> ClientConfig:
        return cls(
            host=str(raw["host"]),
            port=int(raw["port"]),
            api_url=str(raw.get("api_url", "")),
            api_timeout_sec=float(raw.get("api_timeout_sec", _default_section("client")["api_timeout_sec"])),
        )


@dataclass(frozen=True)
class CorsConfig:
    """CORS settings for separate client and server origins loaded from config.toml."""

    allow_origins: tuple[str, ...] = field(
        default_factory=lambda: tuple(str(x) for x in _default_section("cors")["allow_origins"])
    )
    allow_origin_regex: str = _default_field("cors", "allow_origin_regex")

    @classmethod
    def from_data(cls, raw: dict[str, Any]) -> CorsConfig:
        return cls(
            allow_origins=tuple(str(x) for x in raw.get("allow_origins", ())),
            allow_origin_regex=str(raw.get("allow_origin_regex", "")),
        )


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
    server: ServerConfig = field(default_factory=ServerConfig)
    client: ClientConfig = field(default_factory=ClientConfig)
    cors: CorsConfig = field(default_factory=CorsConfig)
    user_auth: UserAuthConfig = field(default_factory=UserAuthConfig)


def _resolve_path(raw: str | Path, base_dir: Path) -> Path:
    path = Path(raw)
    return path if path.is_absolute() else (base_dir / path)


def load_settings(
    *,
    config_file: Path | None = None,
    env_file: Path | None = None,
    load_env: bool = True,
    **overrides: Any,
) -> Settings:
    """Load application Settings from config.toml, .env, environment variables, and overrides."""
    base_dir = Path(overrides.pop("base_dir", BASE_DIR)).resolve()
    toml_data = load_toml_data(config_file, base_dir=base_dir)
    app_cfg = toml_data["app"]
    supported_modes = get_supported_modes(toml_data)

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

    default_mode = str(
        overrides.get("default_mode")
        or get_str("DEFAULT_MODE", str(app_cfg["default_mode"]))
    )
    if default_mode not in supported_modes:
        raise ValueError(
            f"Unsupported DEFAULT_MODE: {default_mode!r}. Use one of: {', '.join(supported_modes)}"
        )

    db_raw = overrides.get("db_path") or get_str("DB_PATH", str(app_cfg["db_path"]))
    dataset_raw = overrides.get("dataset_dir") or get_str("DATASET_DIR", str(app_cfg["dataset_dir"]))
    static_raw = overrides.get("static_dir") or str(app_cfg["static_dir"])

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

    session_toml = toml_data["session"]
    user_auth_toml = {
        **_default_section("user_auth"),
        **(toml_data.get("user_auth") or {}),
    }
    admin_toml = toml_data["admin"]
    server_toml = toml_data.get("server") or _default_section("server")
    client_toml = toml_data.get("client") or _default_section("client")
    cors_toml = toml_data.get("cors") or _default_section("cors")

    return Settings(
        base_dir=base_dir,
        db_path=_resolve_path(db_raw, base_dir),
        dataset_dir=_resolve_path(dataset_raw, base_dir),
        static_dir=_resolve_path(static_raw, base_dir),
        default_mode=default_mode,
        supported_modes=supported_modes,
        presets=overrides.get("presets") or build_presets_from_data(toml_data),
        pow=overrides.get("pow") or PowConfig.from_data(toml_data["pow"]),
        adaptive=overrides.get("adaptive") or AdaptiveConfig.from_data(toml_data["adaptive"]),
        qc=overrides.get("qc") or QCConfig.from_data(toml_data["qc"]),
        retention=overrides.get("retention") or RetentionConfig.from_data(toml_data["retention"]),
        session=SessionConfig(
            cookie_name=str(session_toml["cookie_name"]),
            session_secret=session_secret,
            secret_is_temporary=not (overrides.get("session_secret") or get_str("SESSION_SECRET")),
        ),
        admin=AdminConfig(
            pin=admin_pin,
            session_ttl_sec=int(admin_toml["session_ttl_sec"]),
            max_failed_attempts=int(admin_toml["max_failed_attempts"]),
            lockout_sec=int(admin_toml["lockout_sec"]),
            attempts_kept_sec=int(
                admin_toml.get("attempts_kept_sec", _default_section("admin")["attempts_kept_sec"])
            ),
            cookie_name=str(admin_toml["cookie_name"]),
            session_secret=admin_secret,
            secret_is_temporary=not (overrides.get("admin_session_secret") or get_str("ADMIN_SESSION_SECRET")),
        ),
        server=overrides.get("server") or ServerConfig.from_data(server_toml),
        client=overrides.get("client") or ClientConfig.from_data(client_toml),
        cors=overrides.get("cors") or CorsConfig.from_data(cors_toml),
        user_auth=overrides.get("user_auth") or UserAuthConfig.from_data(user_auth_toml),
    )


SUPPORTED_MODES: tuple[str, ...] = get_supported_modes()
