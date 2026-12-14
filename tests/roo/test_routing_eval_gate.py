"""Hermetic gate for exact-match routing and the committed deterministic baseline."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str((Path(__file__).resolve().parents[2] / "roo-standalone")))

from tests.evals.routing import runner


@pytest.fixture(scope="module")
def results():
    cases = runner.run_eval(mode="deterministic")
    summary = runner.summarize(cases)
    print(f"Offline routing eval: evaluated={summary['evaluated']} unevaluated={summary['unevaluated']}")
    return cases


def test_fast_path_cases_route_deterministically_correct(results):
    failures = []
    checked = 0
    for result in results:
        if "fast-path" not in result.case.tags:
            continue
        checked += 1
        if result.verdict != "correct" or result.prediction.layer != "fast":
            failures.append(
                f"{result.case.id}: {result.verdict} via {result.prediction.layer} "
                f"(got={result.prediction.skill}, expected={result.case.expect_skill}, "
                f"mismatches={result.mismatches})"
            )
    assert checked > 0, "no fast-path cases found in the dataset"
    assert not failures, "fast-path regressions:\n" + "\n".join(failures)


def test_nothing_is_deterministically_misrouted(results):
    failures = [
        f"{result.case.id}: {result.prediction.layer} -> {result.prediction.skill} "
        f"(expected {result.case.expect_skill or 'none'}) {result.case.text[:60]!r}"
        for result in results
        if result.verdict == "misroute"
    ]
    assert not failures, (
        "deterministic misroutes — did someone reintroduce keyword/regex routing?\n"
        + "\n".join(failures)
    )


def test_no_regression_vs_committed_baseline(results):
    baseline = runner.load_baseline()
    assert baseline is not None, "The deterministic routing baseline must be committed"
    assert baseline.get("mode") == "deterministic", "CI requires a deterministic routing baseline"
    regressions, _improvements = runner.compare_to_baseline(results, baseline)
    assert not regressions, (
        "Routing regressions vs baseline. Review each result before regenerating it:\n"
        + "\n".join(regressions)
    )
