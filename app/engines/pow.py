"""Argon2id Proof-of-Work engine for Hybrid CAPTCHA (ARCHITECTURE.md §4.2)."""

from __future__ import annotations

import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from argon2 import low_level

from app.config import PowConfig

_DEFAULT_POW = PowConfig()

ARGON2_VERSION: int = low_level.ARGON2_VERSION  # 19 (0x13)
DEFAULT_MEM_KB: int = _DEFAULT_POW.mem_kb
DEFAULT_TIME_COST: int = _DEFAULT_POW.time_cost
DEFAULT_PARALLELISM: int = _DEFAULT_POW.parallelism
DEFAULT_HASH_LEN: int = _DEFAULT_POW.hash_len
SALT_BYTES: int = _DEFAULT_POW.salt_bytes

_CANONICAL_NONCE_RE = re.compile(r"^(0|[1-9][0-9]{0,31})$")


@dataclass(frozen=True)
class PowSpec:
    """Normalized Argon2id PoW challenge parameters."""

    challenge_id: str
    salt: str
    difficulty: int
    mem_kb: int = DEFAULT_MEM_KB
    time_cost: int = DEFAULT_TIME_COST
    parallelism: int = DEFAULT_PARALLELISM
    hash_len: int = DEFAULT_HASH_LEN

    @property
    def id(self) -> str:
        """Alias for challenge_id matching fixture and DB field naming."""
        return self.challenge_id

    def to_client_dict(self) -> dict[str, Any]:
        """Return public PoW payload embedded inside POST /captcha/init response."""
        return {
            "salt": self.salt,
            "difficulty": self.difficulty,
            "mem_kb": self.mem_kb,
            "time_cost": self.time_cost,
        }

    def to_worker_dict(self) -> dict[str, Any]:
        """Return full Web Worker input payload."""
        return {
            "challenge_id": self.challenge_id,
            "salt": self.salt,
            "difficulty": self.difficulty,
            "mem_kb": self.mem_kb,
            "time_cost": self.time_cost,
        }


def generate_salt(salt_bytes: int = SALT_BYTES) -> str:
    """Return a hex-encoded cryptographic random salt."""
    return secrets.token_hex(salt_bytes)


def is_canonical_nonce(nonce: Any) -> bool:
    """Return True if nonce is a canonical non-negative base-10 integer string."""
    return isinstance(nonce, str) and _CANONICAL_NONCE_RE.fullmatch(nonce) is not None


def count_leading_zero_bits(digest: bytes) -> int:
    """Count leading zero bits from the most significant bit of digest[0]."""
    total = 0
    for byte in digest:
        if byte == 0:
            total += 8
        else:
            total += 8 - byte.bit_length()
            break
    return total


def _require_int(value: Any, name: str, *, minimum: int, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer, got {type(value).__name__}")
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{name} must be <= {maximum}, got {value}")
    return value


def _coerce_spec(spec: PowSpec | Mapping[str, Any] | Any) -> PowSpec:
    """Normalize a PowSpec, mapping, or attribute object and validate bounds."""
    if isinstance(spec, PowSpec):
        raw_id = spec.challenge_id
        raw_salt = spec.salt
        raw_diff = spec.difficulty
        raw_mem = spec.mem_kb
        raw_time = spec.time_cost
        raw_par = spec.parallelism
        raw_hlen = spec.hash_len
    elif isinstance(spec, Mapping):
        raw_id = spec.get("challenge_id") if spec.get("challenge_id") is not None else spec.get("id")
        raw_salt = spec.get("salt") if spec.get("salt") is not None else spec.get("pow_salt")
        raw_diff = spec.get("difficulty") if spec.get("difficulty") is not None else spec.get("pow_difficulty")
        raw_mem = spec.get("mem_kb") if spec.get("mem_kb") is not None else spec.get("pow_mem_kb", DEFAULT_MEM_KB)
        raw_time = spec.get("time_cost", DEFAULT_TIME_COST)
        raw_par = spec.get("parallelism", DEFAULT_PARALLELISM)
        raw_hlen = spec.get("hash_len", DEFAULT_HASH_LEN)
    else:
        raw_id = getattr(spec, "challenge_id", None)
        if raw_id is None:
            raw_id = getattr(spec, "id", None)
        raw_salt = getattr(spec, "salt", getattr(spec, "pow_salt", None))
        raw_diff = getattr(spec, "difficulty", getattr(spec, "pow_difficulty", None))
        raw_mem = getattr(spec, "mem_kb", getattr(spec, "pow_mem_kb", DEFAULT_MEM_KB))
        raw_time = getattr(spec, "time_cost", DEFAULT_TIME_COST)
        raw_par = getattr(spec, "parallelism", DEFAULT_PARALLELISM)
        raw_hlen = getattr(spec, "hash_len", DEFAULT_HASH_LEN)

    if not isinstance(raw_id, str) or not raw_id:
        raise ValueError("challenge_id must be a non-empty string")
    if not isinstance(raw_salt, str):
        raise ValueError("salt must be a hex string")
    try:
        salt_raw = bytes.fromhex(raw_salt)
    except ValueError as exc:
        raise ValueError("salt must be valid hex") from exc
    if len(salt_raw) != SALT_BYTES:
        raise ValueError(f"salt must decode to {SALT_BYTES} bytes, got {len(salt_raw)}")

    hash_len = _require_int(raw_hlen, "hash_len", minimum=4, maximum=1024)
    difficulty = _require_int(raw_diff, "difficulty", minimum=0, maximum=hash_len * 8)
    mem_kb = _require_int(raw_mem, "mem_kb", minimum=8)
    time_cost = _require_int(raw_time, "time_cost", minimum=1)
    parallelism = _require_int(raw_par, "parallelism", minimum=1)

    return PowSpec(
        challenge_id=raw_id,
        salt=salt_raw.hex(),
        difficulty=difficulty,
        mem_kb=mem_kb,
        time_cost=time_cost,
        parallelism=parallelism,
        hash_len=hash_len,
    )


def hash_pow(spec: PowSpec | Mapping[str, Any] | Any, nonce: str) -> bytes:
    """Compute the raw Argon2id v19 digest for UTF-8 f'{challenge_id}:{nonce}'."""
    if not isinstance(nonce, str):
        raise ValueError("nonce must be a string")
    resolved = _coerce_spec(spec)
    secret = f"{resolved.challenge_id}:{nonce}".encode("utf-8")
    salt_raw = bytes.fromhex(resolved.salt)
    return low_level.hash_secret_raw(
        secret=secret,
        salt=salt_raw,
        time_cost=resolved.time_cost,
        memory_cost=resolved.mem_kb,
        parallelism=resolved.parallelism,
        hash_len=resolved.hash_len,
        type=low_level.Type.ID,
        version=ARGON2_VERSION,
    )


def verify_pow(spec: PowSpec | Mapping[str, Any] | Any, nonce: str) -> bool:
    """Return True if nonce is canonical decimal and its Argon2id digest has >= difficulty leading zero bits."""
    if not is_canonical_nonce(nonce):
        return False
    resolved = _coerce_spec(spec)
    digest = hash_pow(resolved, nonce)
    return count_leading_zero_bits(digest) >= resolved.difficulty


def solve_pow(
    spec: PowSpec | Mapping[str, Any] | Any,
    *,
    start: int = 0,
    max_iterations: int | None = None,
) -> tuple[str, int]:
    """Find the first canonical decimal nonce >= start satisfying spec.

    Returns (nonce, iterations_tried). Intended for deterministic test and
    fixture generation.
    """
    if start < 0:
        raise ValueError("start must be >= 0")
    resolved = _coerce_spec(spec)
    salt_raw = bytes.fromhex(resolved.salt)
    prefix = f"{resolved.challenge_id}:".encode("utf-8")

    attempt = 0
    nonce_int = start
    while max_iterations is None or attempt < max_iterations:
        attempt += 1
        nonce_str = str(nonce_int)
        digest = low_level.hash_secret_raw(
            secret=prefix + nonce_str.encode("utf-8"),
            salt=salt_raw,
            time_cost=resolved.time_cost,
            memory_cost=resolved.mem_kb,
            parallelism=resolved.parallelism,
            hash_len=resolved.hash_len,
            type=low_level.Type.ID,
            version=ARGON2_VERSION,
        )
        if count_leading_zero_bits(digest) >= resolved.difficulty:
            return nonce_str, attempt
        nonce_int += 1

    raise RuntimeError(
        f"PoW not solved within {max_iterations} iterations for difficulty={resolved.difficulty}"
    )
