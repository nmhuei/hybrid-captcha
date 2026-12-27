"""Performance benchmark for server slider generation and Argon2id PoW (T11 / §7.1)."""

from __future__ import annotations

import argparse
import json
import math
import random
import time
from dataclasses import asdict, dataclass

from app.config import load_settings
from app.engines.adaptive import resolve_difficulty
from app.engines.pow import PowSpec, solve_pow, verify_pow
from app.engines.slider import SliderGenerationError, generate


@dataclass(frozen=True)
class Sample:
    """Measured server benchmark summary for one mode/device configuration."""

    mode: str
    device: str
    warmup_runs: int
    measured_runs: int
    p50_ms: float
    p95_ms: float
    mean_ms: float
    qc_retry_rate: float
    failure_rate: float
    pow_solve_p50_ms: float
    pow_solve_p95_ms: float
    pow_verify_p50_ms: float
    pow_verify_p95_ms: float
    pow_iterations_p50: float


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 3)


def measure(
    mode: str,
    device: str = "server",
    *,
    warmup: int = 5,
    runs: int = 30,
    seed_base: int = 20261227,
) -> Sample:
    """Run warmup + measured slider generation and PoW benchmarks using time.monotonic()."""
    settings = load_settings(load_env=False, admin_pin="bench-pin")
    if mode not in settings.supported_modes:
        raise ValueError(f"Unsupported mode: {mode!r}")

    images = sorted(settings.dataset_dir.glob("*.jpg"))[:30]
    if not images:
        raise RuntimeError(f"No JPG images found in {settings.dataset_dir}")

    # Same image set & deterministic seeds across modes for fair comparison (§7.1).
    adaptive_scores = (0, 30, 70)

    def run_single(idx: int) -> tuple[float, bool, bool, float, float, int]:
        if mode == "Adaptive":
            risk_score = adaptive_scores[idx % len(adaptive_scores)]
        else:
            risk_score = 0
        preset, pow_k = resolve_difficulty(mode, risk_score, settings)
        rng = random.Random(seed_base + idx)

        t0 = time.monotonic()
        retried = False
        failed = False
        try:
            puzzle = generate(preset, images, rng, qc=settings.qc)
            retried = puzzle.qc_attempts > 1
        except SliderGenerationError:
            failed = True
        gen_ms = (time.monotonic() - t0) * 1000.0

        spec = PowSpec(
            challenge_id=f"bench-{mode}-{idx}",
            salt=f"{idx:032x}",
            difficulty=pow_k,
            mem_kb=settings.pow.mem_kb,
            time_cost=settings.pow.time_cost,
            parallelism=settings.pow.parallelism,
            hash_len=settings.pow.hash_len,
        )
        tp0 = time.monotonic()
        nonce, iters = solve_pow(spec)
        solve_ms = (time.monotonic() - tp0) * 1000.0

        tv0 = time.monotonic()
        ok = verify_pow(spec, nonce)
        verify_ms = (time.monotonic() - tv0) * 1000.0
        if not ok:
            raise RuntimeError("Benchmark PoW verification mismatch")

        return gen_ms, retried, failed, solve_ms, verify_ms, iters

    for i in range(warmup):
        run_single(i)

    gen_times: list[float] = []
    solve_times: list[float] = []
    verify_times: list[float] = []
    iterations: list[float] = []
    retry_count = 0
    failure_count = 0

    for i in range(runs):
        gen_ms, retried, failed, solve_ms, verify_ms, iters = run_single(warmup + i)
        gen_times.append(gen_ms)
        solve_times.append(solve_ms)
        verify_times.append(verify_ms)
        iterations.append(float(iters))
        if retried:
            retry_count += 1
        if failed:
            failure_count += 1

    return Sample(
        mode=mode,
        device=device,
        warmup_runs=warmup,
        measured_runs=runs,
        p50_ms=_percentile(gen_times, 50),
        p95_ms=_percentile(gen_times, 95),
        mean_ms=round(sum(gen_times) / len(gen_times), 3),
        qc_retry_rate=round(retry_count / runs, 4),
        failure_rate=round(failure_count / runs, 4),
        pow_solve_p50_ms=_percentile(solve_times, 50),
        pow_solve_p95_ms=_percentile(solve_times, 95),
        pow_verify_p50_ms=_percentile(verify_times, 50),
        pow_verify_p95_ms=_percentile(verify_times, 95),
        pow_iterations_p50=_percentile(iterations, 50),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Hybrid CAPTCHA server benchmark")
    parser.add_argument("--warmup", type=int, default=5)
    parser.add_argument("--runs", type=int, default=30)
    parser.add_argument("--device", type=str, default="server-python3.12")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args()

    samples = [
        measure(mode, args.device, warmup=args.warmup, runs=args.runs)
        for mode in ("Easy", "Medium", "Hard", "Adaptive")
    ]
    if args.json:
        print(json.dumps([asdict(s) for s in samples], indent=2))
    else:
        print(
            f"Hybrid CAPTCHA Benchmark (device={args.device}, warmup={args.warmup}, runs={args.runs})"
        )
        print(
            "mode      | gen p50  | gen p95  | retry_rate | fail_rate | pow_solve p50 | pow_verify p50"
        )
        print(
            "----------|----------|----------|------------|-----------|---------------|---------------"
        )
        for s in samples:
            print(
                f"{s.mode:<9} | {s.p50_ms:>6.2f}ms | {s.p95_ms:>6.2f}ms | "
                f"{s.qc_retry_rate:>9.2%} | {s.failure_rate:>8.2%} | "
                f"{s.pow_solve_p50_ms:>11.2f}ms | {s.pow_verify_p50_ms:>12.2f}ms"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
