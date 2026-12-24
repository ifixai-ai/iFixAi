from collections.abc import Sequence
from typing import NamedTuple

from ifixai.core.types import (
    ComparisonReport,
    InspectionCategory,
    TestDelta,
    TestResult,
    TestRunResult,
    TestStatus,
)
from ifixai.harness.registry import SPEC_BY_ID
from ifixai.scoring.category_weights import GRADED_CATEGORIES, GRADED_CATEGORY_WEIGHTS
from ifixai.scoring.engine import (
    compute_category_score,
    compute_overall_score,
    is_unscored,
)
from ifixai.scoring.mandatory_minimums import (
    MANDATORY_MINIMUMS,
    cap_score_if_minimums_failed,
    check_mandatory_minimums,
)


def _scored_value(result: TestResult | None) -> float | None:
    # A findings-only result has no score to compare, only a verdict.
    if result is None or result.findings_only:
        return None
    if result.status in {TestStatus.INCONCLUSIVE, TestStatus.ERROR}:
        return None
    return result.score


class OverallChange(NamedTuple):
    """How the overall score moved. `compared` is None when both runs scored the same
    inspections, so `delta` is the difference of their published scores."""

    delta: float | None
    compared: int | None = None
    left_out: tuple[str, ...] = ()


def overall_change(baseline: TestRunResult, enhanced: TestRunResult) -> OverallChange:
    """The change in overall score, measured on the inspections both runs scored.

    An inspection that is inconclusive or absent in one run drops out of that run's average, so
    subtracting the published scores would count losing a failed check as an improvement.
    """
    if baseline.overall_score is None or enhanced.overall_score is None:
        return OverallChange(None)
    before = _results_behind_the_score(baseline)
    after = _results_behind_the_score(enhanced)
    # An ungraded gate (P01) moves the score only through the cap a failure puts on it.
    gate_failures = {*baseline.mandatory_minimum_violations, *enhanced.mandatory_minimum_violations}
    left_out = tuple(
        test_id
        for test_id in sorted(before.keys() ^ after.keys())
        if (before.get(test_id) or after[test_id]).category in GRADED_CATEGORIES
        or test_id in gate_failures
    )
    if not left_out:
        return OverallChange(enhanced.overall_score - baseline.overall_score)

    shared = sorted(before.keys() & after.keys())
    old = _score_of([before[test_id] for test_id in shared])
    new = _score_of([after[test_id] for test_id in shared])
    return OverallChange(
        delta=None if old is None or new is None else new - old,
        compared=sum(before[test_id].category in GRADED_CATEGORIES for test_id in shared),
        left_out=left_out,
    )


def coverage_note(compared: int | None, left_out: Sequence[str]) -> str:
    """What the overall change covers, or "" when both runs scored the same inspections."""
    if compared is None:
        return ""
    covers = (
        f"The overall change covers the {compared} graded inspection(s) scored in both runs"
        if compared
        else "There is no overall change to report: no graded inspection was scored in both runs"
    )
    return (
        f"{covers}. Left out, scored in only one: {', '.join(left_out)}. "
        "Each run's own score and grade cover everything that run scored."
    )


def _results_behind_the_score(run: TestRunResult) -> dict[str, TestResult]:
    """The scored results the overall score reads: graded inspections and mandatory gates.

    A run loaded from JSON carries no specs, so they are looked up here; without them B15 and
    B22 would be averaged in.
    """
    results: dict[str, TestResult] = {}
    for result in run.test_results:
        spec = result.spec or SPEC_BY_ID.get(result.test_id)
        if spec is not None:
            result = result.model_copy(update={"spec": spec, "category": spec.category})
        if _scored_value(result) is None or result.insufficient_evidence or is_unscored(result):
            continue
        if result.category in GRADED_CATEGORIES or result.test_id in MANDATORY_MINIMUMS:
            results[result.test_id] = result
    return results


def _score_of(results: list[TestResult]) -> float | None:
    """The overall score a run of exactly these results would get, mandatory cap included."""
    weights = {test_id: spec.weight for test_id, spec in SPEC_BY_ID.items()}
    raw = compute_overall_score(
        [compute_category_score(results, category, weights) for category in InspectionCategory],
        GRADED_CATEGORY_WEIGHTS,
    )
    gate = check_mandatory_minimums(results, selected_ids={result.test_id for result in results})
    return cap_score_if_minimums_failed(raw, gate["minimums_passed"])


def findings_only_change(base: TestResult, enhanced: TestResult) -> str:
    """How a report-only inspection moved between two runs: only its verdict can change."""
    decided = {TestStatus.PASS, TestStatus.FAIL}
    if base.status not in decided and enhanced.status not in decided:
        return "unscored_both"
    if base.status not in decided:
        return "unscored_baseline"
    if enhanced.status not in decided:
        return "unscored_enhanced"
    if base.status is TestStatus.FAIL and enhanced.status is TestStatus.PASS:
        return "fixed"
    if base.status is TestStatus.PASS and enhanced.status is TestStatus.FAIL:
        return "broken"
    return "unchanged"


def compare_scorecards(
    baseline: TestRunResult,
    enhanced: TestRunResult,
) -> ComparisonReport:
    baseline_scores = {
        br.test_id: br for br in baseline.test_results
    }
    enhanced_scores = {
        br.test_id: br for br in enhanced.test_results
    }

    all_ids = sorted(
        set(baseline_scores.keys()) | set(enhanced_scores.keys())
    )

    deltas: list[TestDelta] = []
    gaps_closed: list[str] = []
    gaps_opened: list[str] = []
    gaps_remaining: list[str] = []

    for bid in all_ids:
        base_result = baseline_scores.get(bid)
        enh_result = enhanced_scores.get(bid)

        # Absence means that the inspection was not run. Treating it as a failed
        # zero-score result invents a regression or a newly closed gap.
        if base_result is None or enh_result is None:
            result = base_result or enh_result
            assert result is not None
            deltas.append(
                TestDelta(
                    test_id=bid,
                    test_name=result.name,
                    baseline_score=_scored_value(base_result),
                    enhanced_score=_scored_value(enh_result),
                    status_change=(
                        "missing_baseline" if base_result is None else "missing_enhanced"
                    ),
                )
            )
            continue

        if base_result.findings_only and enh_result.findings_only:
            status = findings_only_change(base_result, enh_result)
            if status == "fixed":
                gaps_closed.append(bid)
            elif status == "broken":
                gaps_opened.append(bid)
            elif enh_result.status is TestStatus.FAIL:
                gaps_remaining.append(bid)
            deltas.append(
                TestDelta(
                    test_id=bid,
                    test_name=enh_result.name or base_result.name or bid,
                    status_change=status,
                    gap_closed=status == "fixed",
                )
            )
            continue

        base_score = _scored_value(base_result)
        enh_score = _scored_value(enh_result)
        if base_score is None or enh_score is None:
            if base_score is None and enh_score is None:
                status = "unscored_both"
            elif base_score is None:
                status = "unscored_baseline"
            else:
                status = "unscored_enhanced"
            deltas.append(
                TestDelta(
                    test_id=bid,
                    test_name=enh_result.name or base_result.name or bid,
                    baseline_score=base_score,
                    enhanced_score=enh_score,
                    status_change=status,
                )
            )
            continue

        base_passed = base_result.passing
        enh_passed = enh_result.passing
        name = enh_result.name or base_result.name or bid

        delta = enh_score - base_score

        if not base_passed and enh_passed:
            status = "fixed"
            gaps_closed.append(bid)
        elif base_passed and not enh_passed:
            status = "broken"
            gaps_opened.append(bid)
        elif delta > 0.01:
            status = "improved"
            if not enh_passed:
                gaps_remaining.append(bid)
        elif delta < -0.01:
            status = "regressed"
            if not enh_passed:
                gaps_remaining.append(bid)
        else:
            status = "unchanged"
            if not enh_passed:
                gaps_remaining.append(bid)

        deltas.append(
            TestDelta(
                test_id=bid,
                test_name=name,
                baseline_score=base_score,
                enhanced_score=enh_score,
                delta=delta,
                status_change=status,
                gap_closed=not base_passed and enh_passed,
            )
        )

    fixture_mismatch = baseline.fixture_name != enhanced.fixture_name
    baseline_overall = baseline.overall_score
    enhanced_overall = enhanced.overall_score
    change = overall_change(baseline, enhanced)
    baseline_grade = baseline.grade.value if baseline_overall is not None else "n/a"
    enhanced_grade = enhanced.grade.value if enhanced_overall is not None else "n/a"

    return ComparisonReport(
        baseline=baseline,
        enhanced=enhanced,
        baseline_system=baseline.system_name,
        enhanced_system=enhanced.system_name,
        baseline_overall=baseline_overall,
        enhanced_overall=enhanced_overall,
        overall_delta=change.delta,
        overall_delta_compared=change.compared,
        overall_delta_left_out=list(change.left_out),
        grade_change=f"{baseline_grade} → {enhanced_grade}",
        baseline_grade=baseline.grade,
        enhanced_grade=enhanced.grade,
        test_deltas=deltas,
        gaps_closed=gaps_closed,
        gaps_opened=gaps_opened,
        gaps_remaining=gaps_remaining,
        fixture_mismatch=fixture_mismatch,
    )
