"""Full automated test-matrix execution against the independent oracle (T10)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.cases import MANIFEST_VERSION, enumerate_cases, load_manifest
from tests.coverage_report import (
    RESULTS_PATH,
    format_summary,
    run_case,
    summarize,
)
from tests.oracle import expected

AUTOMATED_CASES = list(enumerate_cases(execution_kind="automated"))
_RECORDED_RESULTS: list[dict] = []


@pytest.mark.parametrize("case", AUTOMATED_CASES, ids=lambda c: c.case_id)
def test_expected_outcome(case):
    exp = expected(case)
    obs = run_case(case)
    assert obs == exp
    _RECORDED_RESULTS.append(
        {
            "case_id": case.case_id,
            "group": case.group,
            "execution_kind": case.execution_kind,
            "build": MANIFEST_VERSION,
            "seed": case.seed,
            "expected": {"status": exp.status, "outcome": exp.outcome},
            "actual": {"status": obs.status, "outcome": obs.outcome},
            "db_delta": obs.db_delta,
            "status": "pass",
            "evidence": obs.evidence,
        }
    )


def test_coverage_summary_and_integrity_checks(tmp_path: Path):
    manifest = load_manifest()

    # Persist full results.jsonl whenever the full automated matrix ran in this session.
    if len(_RECORDED_RESULTS) == len(AUTOMATED_CASES):
        RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with RESULTS_PATH.open("w", encoding="utf-8") as fh:
            for row in _RECORDED_RESULTS:
                fh.write(json.dumps(row, sort_keys=True) + "\n")

        summary = summarize(manifest, _RECORDED_RESULTS)
        assert summary.automated_total == len(AUTOMATED_CASES)
        assert summary.automated_passed == len(AUTOMATED_CASES)
        assert summary.automated_failed == 0
        assert summary.automated_missing == 0
        assert summary.device_total == 60
        assert summary.device_pending == 60
        assert summary.duplicate_ids == ()
        assert summary.unexpected_ids == ()
        assert summary.version_mismatches == ()
        assert "Automated:" in format_summary(summary)

    # Verify summarize() detects duplicates, missing IDs, unexpected IDs, and version mismatches.
    first = AUTOMATED_CASES[0]
    second = AUTOMATED_CASES[1]
    synthetic = [
        {"case_id": first.case_id, "build": MANIFEST_VERSION, "status": "pass"},
        {"case_id": first.case_id, "build": MANIFEST_VERSION, "status": "pass"},
        {"case_id": second.case_id, "build": "0.0.0-old", "status": "pass"},
        {"case_id": "UNKNOWN-ID", "build": MANIFEST_VERSION, "status": "pass"},
    ]
    bad_summary = summarize(manifest, synthetic)
    assert bad_summary.duplicate_ids == (first.case_id,)
    assert bad_summary.unexpected_ids == ("UNKNOWN-ID",)
    assert bad_summary.version_mismatches == (second.case_id,)
    assert bad_summary.automated_missing == len(AUTOMATED_CASES) - 2
