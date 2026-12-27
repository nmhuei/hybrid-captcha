"""Tests for Argon2id PoW verification, local WASM vendoring, and Python/WASM parity."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from app.config import BASE_DIR
from app.engines.pow import (
    ARGON2_VERSION,
    DEFAULT_HASH_LEN,
    DEFAULT_MEM_KB,
    DEFAULT_PARALLELISM,
    DEFAULT_TIME_COST,
    PowSpec,
    count_leading_zero_bits,
    generate_salt,
    hash_pow,
    is_canonical_nonce,
    solve_pow,
    verify_pow,
)

FIXTURES_PATH = Path(__file__).resolve().parent / "fixtures" / "pow.json"


@dataclass(frozen=True)
class PowVector:
    name: str
    spec: dict[str, Any]
    nonce: str
    digest_hex: str
    leading_zero_bits: int
    expected: bool


@pytest.fixture(scope="module")
def fixture_payload() -> dict[str, Any]:
    return json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def vectors(fixture_payload: dict[str, Any]) -> list[PowVector]:
    return [
        PowVector(
            name=item["name"],
            spec=item["spec"],
            nonce=item["nonce"],
            digest_hex=item["digest_hex"],
            leading_zero_bits=item["leading_zero_bits"],
            expected=item["expected"],
        )
        for item in fixture_payload["vectors"]
    ]


def test_pow_vectors(vectors: list[PowVector]) -> None:
    for v in vectors:
        assert verify_pow(v.spec, v.nonce) == v.expected, v.name


def test_vector_digests_and_clz_match_python(fixture_payload: dict[str, Any], vectors: list[PowVector]) -> None:
    assert fixture_payload["algorithm"] == "argon2id"
    assert fixture_payload["argon2_version"] == ARGON2_VERSION == 19
    assert fixture_payload["parallelism"] == DEFAULT_PARALLELISM == 1
    assert fixture_payload["hash_len"] == DEFAULT_HASH_LEN == 32

    covered_difficulties = {v.spec["difficulty"] for v in vectors}
    assert {6, 7, 8, 9, 10, 11}.issubset(covered_difficulties)

    for v in vectors:
        digest = hash_pow(v.spec, v.nonce)
        assert digest.hex() == v.digest_hex, v.name
        assert count_leading_zero_bits(digest) == v.leading_zero_bits, v.name


def test_count_leading_zero_bits_boundaries() -> None:
    assert count_leading_zero_bits(bytes([0x80]) + b"\xff" * 31) == 0
    assert count_leading_zero_bits(bytes([0x40]) + b"\x00" * 31) == 1
    assert count_leading_zero_bits(bytes([0x04]) + b"\xff" * 31) == 5
    assert count_leading_zero_bits(bytes([0x03]) + b"\xff" * 31) == 6
    assert count_leading_zero_bits(bytes([0x01]) + b"\xff" * 31) == 7
    assert count_leading_zero_bits(bytes([0x00, 0x80]) + b"\x00" * 30) == 8
    assert count_leading_zero_bits(bytes([0x00, 0x40]) + b"\x00" * 30) == 9
    assert count_leading_zero_bits(bytes([0x00, 0x20]) + b"\x00" * 30) == 10
    assert count_leading_zero_bits(bytes([0x00, 0x10]) + b"\x00" * 30) == 11
    assert count_leading_zero_bits(b"\x00" * 32) == 256


def test_canonical_nonce_and_spec_validation() -> None:
    base_spec = {
        "challenge_id": "vec-ch-001",
        "salt": "000102030405060708090a0b0c0d0e0f",
        "difficulty": 6,
        "mem_kb": DEFAULT_MEM_KB,
        "time_cost": DEFAULT_TIME_COST,
    }
    assert verify_pow(base_spec, "199") is True

    invalid_nonces = ["", "00", "0199", "-1", "+199", " 199", "199 ", "199.0", "abc", 199, None]
    for bad in invalid_nonces:
        assert is_canonical_nonce(bad) is False
        assert verify_pow(base_spec, bad) is False  # type: ignore[arg-type]

    # DB-style and PowSpec coercion
    pow_spec = PowSpec(challenge_id="vec-ch-001", salt=base_spec["salt"], difficulty=6)
    assert pow_spec.id == "vec-ch-001"
    assert pow_spec.to_client_dict() == {
        "salt": base_spec["salt"],
        "difficulty": 6,
        "mem_kb": 1024,
        "time_cost": 1,
    }
    assert pow_spec.to_worker_dict() == base_spec
    assert verify_pow(pow_spec, "199") is True
    assert verify_pow({"id": "vec-ch-001", "pow_salt": base_spec["salt"], "pow_difficulty": 6}, "199") is True

    with pytest.raises(ValueError):
        verify_pow({**base_spec, "challenge_id": ""}, "199")
    with pytest.raises(ValueError):
        verify_pow({**base_spec, "salt": "zzzz"}, "199")
    with pytest.raises(ValueError):
        verify_pow({**base_spec, "salt": "00" * 15}, "199")
    with pytest.raises(ValueError):
        verify_pow({**base_spec, "difficulty": -1}, "199")
    with pytest.raises(ValueError):
        verify_pow({**base_spec, "difficulty": 257}, "199")
    with pytest.raises(ValueError):
        verify_pow({**base_spec, "mem_kb": 4}, "199")


def test_solve_pow_roundtrip() -> None:
    salt = generate_salt()
    assert len(bytes.fromhex(salt)) == 16
    spec = PowSpec(challenge_id="solve-roundtrip", salt=salt, difficulty=6)
    nonce, iterations = solve_pow(spec)
    assert is_canonical_nonce(nonce)
    assert iterations == int(nonce) + 1
    assert verify_pow(spec, nonce) is True

    with pytest.raises(RuntimeError):
        solve_pow(PowSpec(challenge_id="vec-ch-001", salt="000102030405060708090a0b0c0d0e0f", difficulty=11), max_iterations=5)


def test_offline_vendor_and_worker_served(client) -> None:
    vendor_dir = BASE_DIR / "app" / "static" / "vendor"
    assert (vendor_dir / "argon2.js").is_file()
    assert (vendor_dir / "argon2.wasm").is_file()
    assert (vendor_dir / "ARGON2_LICENSE.txt").is_file()
    assert (vendor_dir / "ARGON2_NOTICE.md").is_file()

    worker_res = client.get("/static/js/pow-worker.js")
    assert worker_res.status_code == 200
    assert "/static/vendor/argon2.js" in worker_res.text
    assert "/static/vendor/argon2.wasm" in worker_res.text
    assert not re.search(r"https?://", worker_res.text)

    js_res = client.get("/static/vendor/argon2.js")
    assert js_res.status_code == 200
    assert len(js_res.content) > 5_000

    wasm_res = client.get("/static/vendor/argon2.wasm")
    assert wasm_res.status_code == 200
    assert wasm_res.content[:4] == b"\x00asm"


def test_python_and_wasm_worker_byte_parity_via_node() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js not available for WASM cross-verification")

    script = """
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const fixtures = JSON.parse(fs.readFileSync("tests/fixtures/pow.json", "utf8"));
const argon2Js = fs.readFileSync("app/static/vendor/argon2.js", "utf8");
const workerJs = fs.readFileSync("app/static/js/pow-worker.js", "utf8");
const wasmBytes = new Uint8Array(fs.readFileSync("app/static/vendor/argon2.wasm"));

const sandbox = {
  console,
  TextEncoder,
  TextDecoder,
  Uint8Array,
  Array,
  Promise,
  Error,
  Number,
  String,
  Math,
  Date,
  performance,
  WebAssembly,
  setTimeout,
  clearTimeout,
  location: { href: "http://127.0.0.1:8000/static/js/pow-worker.js" },
  self: null,
  importScripts: (url) => {
    assert.strictEqual(url, "/static/vendor/argon2.js");
    assert.strictEqual(sandbox.self.Module.locateFile("argon2.wasm"), "/static/vendor/argon2.wasm");
    sandbox.self.Module.wasmBinary = wasmBytes;
    vm.runInContext(argon2Js, context, { filename: "argon2.js" });
  },
};
sandbox.self = sandbox;
sandbox.postMessage = () => {};

const context = vm.createContext(sandbox);
vm.runInContext(workerJs, context, { filename: "pow-worker.js" });

const runWorker = (payload) => new Promise((resolve) => {
  sandbox.postMessage = (msg) => resolve(msg);
  sandbox.self.onmessage({ data: payload });
});

(async () => {
  const solved = [];
  for (const k of [6, 7, 8, 9]) {
    const res = await runWorker({
      challenge_id: "vec-ch-001",
      salt: "000102030405060708090a0b0c0d0e0f",
      difficulty: k,
      mem_kb: 1024,
      time_cost: 1,
    });
    solved.push({ difficulty: k, res });
  }

  const Module = sandbox.self.Module;
  const enc = new TextEncoder();
  const wasmDigests = [];
  for (const v of fixtures.vectors) {
    const pwd = enc.encode(`${v.spec.id}:${v.nonce}`);
    const salt = Buffer.from(v.spec.salt, "hex");
    const pwdPtr = Module._malloc(pwd.length + 1);
    const saltPtr = Module._malloc(salt.length + 1);
    const hashPtr = Module._malloc(32);
    const encLen = Module._argon2_encodedlen(v.spec.time_cost, v.spec.mem_kb, 1, salt.length, 32, 2);
    const encPtr = Module._malloc(encLen + 1);
    Module.HEAPU8.set(pwd, pwdPtr);
    Module.HEAPU8[pwdPtr + pwd.length] = 0;
    Module.HEAPU8.set(salt, saltPtr);
    Module.HEAPU8[saltPtr + salt.length] = 0;
    const rc = Module._argon2_hash_ext(
      v.spec.time_cost, v.spec.mem_kb, 1,
      pwdPtr, pwd.length,
      saltPtr, salt.length,
      hashPtr, 32,
      encPtr, encLen,
      2, 0, 0, 0, 0, 0x13
    );
    assert.strictEqual(rc, 0);
    const hex = Buffer.from(Module.HEAPU8.subarray(hashPtr, hashPtr + 32)).toString("hex");
    Module._free(pwdPtr); Module._free(saltPtr); Module._free(hashPtr); Module._free(encPtr);
    wasmDigests.push({ name: v.name, digest_hex: hex });
  }

  const errBadSalt = await runWorker({
    challenge_id: "bad-salt",
    salt: "not-hex",
    difficulty: 6,
    mem_kb: 1024,
    time_cost: 1,
  });
  const errBadDiff = await runWorker({
    challenge_id: "bad-diff",
    salt: "000102030405060708090a0b0c0d0e0f",
    difficulty: -1,
    mem_kb: 1024,
    time_cost: 1,
  });
  const errMissingId = await runWorker({
    salt: "000102030405060708090a0b0c0d0e0f",
    difficulty: 6,
  });

  process.stdout.write(JSON.stringify({ solved, wasmDigests, errors: [errBadSalt, errBadDiff, errMissingId] }));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        [node, "-e", script],
        cwd=BASE_DIR,
        check=True,
        capture_output=True,
        text=True,
    )
    out = json.loads(proc.stdout)

    # Every raw 32-byte digest from WASM must match Python hash_pow byte-for-byte.
    fixtures = json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))
    by_name = {v["name"]: v for v in fixtures["vectors"]}
    for item in out["wasmDigests"]:
        vec = by_name[item["name"]]
        assert item["digest_hex"] == hash_pow(vec["spec"], vec["nonce"]).hex(), item["name"]

    # Every worker solution must pass Python verify_pow regardless of client duration_ms.
    for entry in out["solved"]:
        res = entry["res"]
        spec = {
            "challenge_id": "vec-ch-001",
            "salt": "000102030405060708090a0b0c0d0e0f",
            "difficulty": entry["difficulty"],
            "mem_kb": 1024,
            "time_cost": 1,
        }
        assert res["challenge_id"] == "vec-ch-001"
        assert verify_pow(spec, res["nonce"]) is True
        assert res["iterations"] == int(res["nonce"]) + 1
        assert isinstance(res["duration_ms"], int) and res["duration_ms"] >= 0

    # Errors are reported cleanly with challenge_id and non-empty error string.
    assert out["errors"][0]["challenge_id"] == "bad-salt"
    assert "error" in out["errors"][0] and out["errors"][0]["error"]
    assert out["errors"][1]["challenge_id"] == "bad-diff"
    assert "error" in out["errors"][1] and out["errors"][1]["error"]
    assert out["errors"][2]["challenge_id"] is None
    assert "error" in out["errors"][2] and out["errors"][2]["error"]
