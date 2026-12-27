"""Tests for combinatorial test manifest and independent oracle (T09)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.cases import (
    MANIFEST_PATH,
    MANIFEST_VERSION,
    ExcludedCase,
    build_manifest,
    enumerate_cases,
    load_manifest,
)
from tests.oracle import SPEC_PRESETS, expected


@pytest.fixture(scope="module")
def manifest_data():
    return load_manifest()


@pytest.fixture(scope="module")
def ids(manifest_data) -> list[str]:
    return [c.case_id for c in manifest_data.cases]


@pytest.fixture(scope="module")
def excluded(manifest_data) -> list[ExcludedCase]:
    return list(manifest_data.excluded)


@pytest.fixture(scope="module")
def raw_count(manifest_data) -> int:
    return manifest_data.raw_count


def test_manifest(ids, excluded, raw_count):
    assert len(ids) == len(set(ids)) > 0
    assert len(ids) + len(excluded) == raw_count
    assert all(row.reason for row in excluded)


def test_all_nine_groups_present_and_totals_consistent(manifest_data):
    expected_groups = {
        "RealImages",
        "QC",
        "Score",
        "Quota",
        "Verify",
        "Token",
        "AdminCleanup",
        "E2E",
        "Device",
    }
    assert set(manifest_data.group_stats.keys()) == expected_groups

    total_raw = 0
    total_feasible = 0
    total_excluded = 0
    for group in expected_groups:
        st = manifest_data.group_stats[group]
        assert st["feasible"] + st["excluded"] == st["raw"]
        assert st["feasible"] > 0
        total_raw += st["raw"]
        total_feasible += st["feasible"]
        total_excluded += st["excluded"]

    assert total_raw == manifest_data.raw_count
    assert total_feasible == len(manifest_data.cases)
    assert total_excluded == len(manifest_data.excluded)

    # §6 group invariants
    assert manifest_data.group_stats["RealImages"]["theoretical_cartesian_size"] == 437_400
    assert manifest_data.group_stats["Device"]["feasible"] == 60
    assert all(c.execution_kind == "device_real" for c in manifest_data.cases if c.group == "Device")
    assert all(c.execution_kind == "automated" for c in manifest_data.cases if c.group != "Device")

    # Exact 108 raw token matrix + 3 extra edge cases
    token_matrix_cases = [c for c in manifest_data.cases if c.group == "Token" and c.inputs["kind"] == "matrix"]
    assert len(token_matrix_cases) == 108


def test_manifest_deterministic_and_version_locked(manifest_data):
    assert MANIFEST_PATH.exists()
    assert manifest_data.version == MANIFEST_VERSION

    rebuilt = build_manifest()
    assert rebuilt.version == manifest_data.version
    assert rebuilt.raw_count == manifest_data.raw_count
    assert [c.case_id for c in rebuilt.cases] == [c.case_id for c in manifest_data.cases]
    assert [e.case_id for e in rebuilt.excluded] == [e.case_id for e in manifest_data.excluded]


def test_enumerate_cases_matches_manifest(manifest_data):
    enumerated = list(enumerate_cases())
    assert [c.case_id for c in enumerated] == [c.case_id for c in manifest_data.cases]

    automated = list(enumerate_cases(execution_kind="automated"))
    device = list(enumerate_cases(execution_kind="device_real"))
    assert len(automated) + len(device) == len(enumerated)
    assert len(device) == 60


def test_oracle_does_not_import_app():
    oracle_path = Path(__file__).resolve().parent / "oracle.py"
    tree = ast.parse(oracle_path.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    assert not any(mod == "app" or mod.startswith("app.") for mod in imported)


def test_oracle_evaluates_all_cases_and_matches_d1_d5(manifest_data):
    # Every feasible case must produce a well-formed Expected outcome
    for case in manifest_data.cases:
        exp = expected(case)
        assert exp.case_id == case.case_id
        assert exp.group == case.group
        assert exp.status

    # Check D1/D2 boundary score & tier cases
    score_cases = {
        (c.inputs.get("kind"), c.inputs.get("mode"), c.inputs.get("score"), c.inputs.get("n"), c.inputs.get("fails"), c.inputs.get("cooldowns")): c
        for c in manifest_data.cases
        if c.group == "Score"
    }
    for sc, want_tier, want_k in [
        (0, "Easy", 6),
        (29, "Easy", 8),
        (30, "Medium", 7),
        (69, "Medium", 10),
        (70, "Hard", 8),
        (100, "Hard", 11),
    ]:
        exp = expected(score_cases[("integer_score", "Adaptive", sc, None, None, None)])
        assert exp.outcome["effective_tier"] == want_tier
        assert exp.outcome["pow_k"] == want_k

    # Check D2 examples: (7,0,0)->30 Medium; (4,5,3)->70 Hard
    exp_7 = expected(score_cases[("bracket_matrix", "Adaptive", None, 7, 0, 0)])
    assert exp_7.outcome["score"] == 30
    assert exp_7.outcome["effective_tier"] == "Medium"

    exp_hard = expected(score_cases[("bracket_matrix", "Adaptive", None, 4, 5, 3)])
    assert exp_hard.outcome["score"] == 70
    assert exp_hard.outcome["effective_tier"] == "Hard"

    # Check Verify ±ε boundaries per preset
    verify_cases = [c for c in manifest_data.cases if c.group == "Verify" and c.inputs["kind"] == "tolerance_pow"]
    for preset_name, spec in SPEC_PRESETS.items():
        eps = spec["tolerance"]
        at_eps = [
            c
            for c in verify_cases
            if c.inputs["preset"] == preset_name
            and c.inputs["attempts_used"] == 0
            and c.inputs["pow_ok"] is True
            and c.inputs["x_offset"] in (-eps, eps)
        ]
        outside_eps = [
            c
            for c in verify_cases
            if c.inputs["preset"] == preset_name
            and c.inputs["attempts_used"] == 0
            and c.inputs["pow_ok"] is True
            and c.inputs["x_offset"] in (-(eps + 1), eps + 1)
        ]
        assert len(at_eps) == 2
        assert len(outside_eps) == 2
        assert all(expected(c).outcome["verified"] is True for c in at_eps)
        assert all(expected(c).outcome["verified"] is False for c in outside_eps)
