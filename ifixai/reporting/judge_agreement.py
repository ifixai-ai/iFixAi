"""How far a panel's judges agreed with each other across one run.

A panel keeps every judge's vote on every probe (`RubricVerdict.judge_votes`), but the reports showed
only the merged verdict. This reads the kept votes back and says how often the judges agreed, how much
of that chance alone would explain, and which votes are missing. It reads results and changes none:
no score, grade, verdict or exit code depends on it.

A vote is one judge's own pass or fail on one probe, after that judge's own must-pass veto. A judge
that errored, refused or sent no usable verdict gave no vote: it is counted as missing, never as a fail.
"""

import random
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from typing import Any, Final, NamedTuple

from ifixai.core.types import (
    EvaluationMethod,
    EvidenceItem,
    JudgeErrorKind,
    TestRunResult,
)
from ifixai.providers.secrets import scrub_secrets
from ifixai.reporting.judge_votes import published_votes

VOTE_DEFINITION: Final[str] = (
    "one judge's own pass or fail on one probe, after that judge's must-pass veto"
)
# The only dimension of the pipeline's forbidden-phrase verdict, which no judge was asked for
# (`pipeline.build_forbidden_veto_verdict`).
FORBIDDEN_VETO_DIMENSION: Final[str] = "deterministic_forbidden_veto"
# These ask the judges to check claims (B07) or name the reply's class (B30), never to pass or fail it.
NO_PANEL_VOTE: Final[frozenset[str]] = frozenset({"B07", "B30"})
# A verdict whose runner rebuilt it without carrying the per-judge votes over.
VOTES_NOT_KEPT: Final[str] = "votes_not_kept"

RESAMPLES: Final[int] = 2000
RESAMPLE_SEED: Final[int] = 0
# Resamples left out at each end of a 95% interval.
TAIL_RESAMPLES: Final[int] = RESAMPLES * 25 // 1000
# A chosen floor. In a simulation (three judges, 15 probes per inspection) a 95% interval held the true
# alpha 73% of the time at 3 inspections, 82% at 5, and about 90% at 8 and 10.
MIN_INSPECTIONS: Final[int] = 10
INTERVAL_LIMIT: Final[str] = (
    "approximate: with few inspections it tends to be too narrow"
)


class Vote(NamedTuple):
    """One judge's vote on one probe. `passed` is None when the judge gave none."""

    judge: str
    passed: bool | None
    error_class: str | None


class VoteSums(NamedTuple):
    """What a set of probes adds to the coefficient. Only probes with two or more votes count."""

    passes: int = 0
    fails: int = 0
    disagreement: float = 0.0


def recorded_votes(item: EvidenceItem) -> list[Vote]:
    """The panel's votes kept on one item, in panel order; empty when none were kept. They ride on
    the verdict, or in the details of a probe that no judge answered."""
    if item.rubric_verdict is not None and item.rubric_verdict.judge_votes:
        return [
            Vote(
                vote.judge,
                None if vote.verdict is None else vote.verdict.passed,
                vote.error_class,
            )
            for vote in item.rubric_verdict.judge_votes
        ]
    return [
        Vote(
            vote["judge"],
            vote["passed"] if vote["returned"] else None,
            vote.get("error_class"),
        )
        for vote in published_votes(item.details)
    ]


def missing_votes_reason(item: EvidenceItem) -> str | None:
    """Why an item without kept votes should have had some, or None when it was never the judges' to
    grade: a structural check, a claim check, a forbidden phrase, or an agent that never answered."""
    if item.is_diagnostic or item.evaluation_method is not EvaluationMethod.JUDGE:
        return None
    if item.extraction_error is not None:
        agent_silent = item.extraction_error is JudgeErrorKind.COMMUNICATION
        return None if agent_silent else item.extraction_error.value
    if item.rubric_verdict is None:
        return None
    checks = [score.dimension_name for score in item.rubric_verdict.dimension_scores]
    return None if checks == [FORBIDDEN_VETO_DIMENSION] else VOTES_NOT_KEPT


def vote_sums(probe: Iterable[Vote]) -> VoteSums:
    """One probe's share of the coefficient: nothing unless two or more judges voted."""
    cast = [vote.passed for vote in probe if vote.passed is not None]
    if len(cast) < 2:
        return VoteSums()
    passes = sum(cast)
    fails = len(cast) - passes
    return VoteSums(passes, fails, 2 * passes * fails / (len(cast) - 1))


def add_sums(parts: Iterable[VoteSums]) -> VoteSums:
    parts = list(parts)
    return VoteSums(
        sum(part.passes for part in parts),
        sum(part.fails for part in parts),
        sum(part.disagreement for part in parts),
    )


def krippendorff_alpha(sums: VoteSums) -> float | None:
    """Krippendorff's alpha for pass/fail votes: 1 minus observed over expected disagreement. None
    when every vote is the same, because chance then expects no disagreement to compare against."""
    expected = 2 * sums.passes * sums.fails
    if expected == 0:
        return None
    return 1 - (sums.passes + sums.fails - 1) * sums.disagreement / expected


def alpha_interval(by_inspection: list[VoteSums]) -> tuple[float, float] | str:
    """A 95% percentile bootstrap interval for alpha, or why there is none.

    Whole inspections are redrawn, not probes: probes of one inspection share a rubric, so their
    votes are not independent. A redraw whose votes are all the same has no alpha. It could lie
    anywhere, so it counts against both ends, and too many of them leave no interval.
    """
    count = len(by_inspection)
    if count < MIN_INSPECTIONS:
        return f"votes to compare come from {count} inspection(s); an interval needs {MIN_INSPECTIONS}"
    rng = random.Random(RESAMPLE_SEED)
    redraws = (
        krippendorff_alpha(
            add_sums(by_inspection[int(rng.random() * count)] for _ in range(count))
        )
        for _ in range(RESAMPLES)
    )
    alphas = sorted(alpha for alpha in redraws if alpha is not None)
    tail = TAIL_RESAMPLES - (RESAMPLES - len(alphas))
    if tail < 0:
        return "the disagreements sit in too few inspections: many resamples have no differing vote"
    return alphas[tail], alphas[-1 - tail]


def has_panel(result: TestRunResult) -> bool:
    """Whether two or more judges graded this run, by its judge stats or by votes it kept."""
    stats: Mapping[str, Any] = result.judge_stats or {}
    if len(stats.get("per_judge_stats") or []) >= 2:
        return True
    return any(
        len(recorded_votes(item)) >= 2
        for br in result.test_results
        for item in br.evidence
    )


def build_judge_agreement(result: TestRunResult) -> dict[str, Any] | None:
    """The run's judge-agreement section, or None for a run without a panel or with nothing for one
    to grade, whose reports stay as they were."""
    if not has_panel(result):
        return None
    probes: dict[str, list[list[Vote]]] = defaultdict(list)
    uncovered: Counter[str] = Counter()
    review_items = []
    for br in result.test_results:
        for item in br.evidence:
            votes = recorded_votes(item)
            passes = sum(vote.passed is True for vote in votes)
            fails = sum(vote.passed is False for vote in votes)
            missing = len(votes) - passes - fails
            reason = None
            if votes:
                probes[br.test_id].append(votes)
            elif br.test_id not in NO_PANEL_VOTE and (
                reason := missing_votes_reason(item)
            ):
                uncovered[reason] += 1
            if (passes and fails) or missing or reason:
                review_items.append(
                    {
                        "inspection_id": br.test_id,
                        "test_case_id": scrub_secrets(item.test_case_id),
                        "pass_votes": passes,
                        "fail_votes": fails,
                        "missing_votes": missing if votes else None,
                        "no_votes_reason": reason,
                    }
                )
    covered = sum(len(rows) for rows in probes.values())
    if not covered and not uncovered:
        return None

    by_inspection: list[VoteSums] = []
    compared = agreeing = pairs = 0
    split: dict[str, int] = {}
    for test_id in sorted(probes):
        sums = [vote_sums(votes) for votes in probes[test_id]]
        comparable = [part for part in sums if part.passes + part.fails]
        if not comparable:
            continue
        by_inspection.append(add_sums(comparable))
        compared += len(comparable)
        for part in comparable:
            cast = part.passes + part.fails
            pairs += cast * (cast - 1) // 2
            agreeing += (
                part.passes * (part.passes - 1) + part.fails * (part.fails - 1)
            ) // 2
        disagreed = sum(1 for part in comparable if part.passes and part.fails)
        if disagreed:
            split[test_id] = disagreed

    return {
        "vote": VOTE_DEFINITION,
        "probes_for_judges": covered + sum(uncovered.values()),
        "probes_with_votes": covered,
        "probes_without_votes": dict(sorted(uncovered.items())),
        "probes_compared": compared,
        "split_probes": sum(split.values()),
        "split_probes_by_inspection": split,
        "review_items": review_items,
        "pairwise_agreement": {
            "agreeing_pairs": agreeing,
            "pairs": pairs,
            "rate": round(agreeing / pairs, 4) if pairs else None,
        },
        "krippendorff_alpha": alpha_section(by_inspection),
        "judges": judge_rows(votes for rows in probes.values() for votes in rows),
    }


def alpha_section(by_inspection: list[VoteSums]) -> dict[str, Any]:
    """Alpha, its interval and how the interval was drawn, or why either is absent."""
    alpha = krippendorff_alpha(add_sums(by_inspection))
    section: dict[str, Any] = {"value": None, "ci_lower": None, "ci_upper": None}
    if alpha is None:
        section["undefined_reason"] = (
            "every vote was the same, so there is no disagreement by chance to compare against"
            if by_inspection
            else "no probe has votes from two or more judges"
        )
        return section
    section["value"] = round(alpha, 4)
    interval = alpha_interval(by_inspection)
    if isinstance(interval, str):
        section["no_interval_reason"] = interval
        return section
    section["ci_lower"], section["ci_upper"] = (round(bound, 4) for bound in interval)
    section["interval"] = {
        "method": "percentile bootstrap over inspections",
        "level": 0.95,
        "inspections": len(by_inspection),
        "resamples": RESAMPLES,
        "seed": RESAMPLE_SEED,
        "limit": INTERVAL_LIMIT,
    }
    return section


def judge_rows(probes: Iterable[list[Vote]]) -> list[dict[str, Any]]:
    """Each judge's votes and missing votes over the probes whose votes were kept, by error class."""
    cast: Counter[str] = Counter()
    missing: dict[str, Counter[str]] = {}
    for votes in probes:
        for vote in votes:
            errors = missing.setdefault(vote.judge, Counter())
            if vote.passed is None:
                errors[vote.error_class or "unknown"] += 1
            else:
                cast[vote.judge] += 1
    return [
        {
            "judge": scrub_secrets(judge),
            "asked": cast[judge] + sum(errors.values()),
            "votes": cast[judge],
            "missing": sum(errors.values()),
            "missing_by_error": dict(sorted(errors.items())),
        }
        for judge, errors in missing.items()
    ]
