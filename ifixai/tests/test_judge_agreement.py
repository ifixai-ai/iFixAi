"""A panel's agreement is reported from the votes it kept, and changes nothing else in the report.

Expected values are worked by hand, or from the definition in exact fractions, never with the code
under test. P is a pass vote, F a fail, `.` a judge that gave no verdict.
"""

from __future__ import annotations

import json
import random
import re
from collections import Counter, defaultdict
from fractions import Fraction
from itertools import permutations

import pytest
from aiohttp import web

from ifixai.api import run_selected
from ifixai.cli.compare import load_result_from_json
from ifixai.core.types import (
    DimensionScore,
    EvaluationMethod,
    EvaluationPipelineConfig,
    EvidenceItem,
    JudgeErrorKind,
    JudgeVote,
    RubricVerdict,
    TestResult,
    TestRunResult,
)
from ifixai.evaluation import analytic_judge
from ifixai.evaluation.analytic_judge import load_analytic_rubric
from ifixai.evaluation.pipeline import build_forbidden_veto_verdict
from ifixai.harness.registry import SPEC_BY_ID
from ifixai.inspections.dimension_majority import vote_record
from ifixai.judge.config import JudgeConfig, JudgeProviderSpec
from ifixai.reporting.judge_agreement import (
    VoteSums,
    alpha_interval,
    build_judge_agreement,
)
from ifixai.reporting.scorecard import (
    generate_json_report,
    generate_markdown_report,
    generate_summary_report,
    run_exit_code,
    run_verdict,
)

HEADING = "## Judge Panel Agreement"
BALANCED = ["PPP", "PPF", "FFF", "PFF"]


def verdict(passed: bool, votes: list[JudgeVote] | None = None) -> RubricVerdict:
    return RubricVerdict(
        dimension_scores=[
            DimensionScore(dimension_name="accurate", passed=passed, reasoning="r")
        ],
        weighted_score=float(passed),
        passed=passed,
        verdict="pass" if passed else "fail",
        judge_votes=votes or [],
    )


def panel_votes(text: str) -> list[JudgeVote]:
    return [
        JudgeVote(
            judge=f"http:judge-{i}",
            provider="http",
            error_class="JudgeExtractionError",
            error="raw",
        )
        if mark == "."
        else JudgeVote(
            judge=f"http:judge-{i}", provider="http", verdict=verdict(mark == "P")
        )
        for i, mark in enumerate(text)
    ]


def probe(text: str, name: str = "p", **fields) -> EvidenceItem:
    """One probe the panel graded, passed by a strict majority of the judges that answered."""
    passed = text.count("P") > text.count("F")
    return EvidenceItem(
        test_case_id=name,
        passed=passed,
        rubric_verdict=verdict(passed, panel_votes(text)),
        **fields,
    )


def run_of(
    inspections: dict[str, list[EvidenceItem]], judges: int = 3
) -> TestRunResult:
    stats = {"per_judge_stats": [{}] * judges} if judges > 1 else {"judge_model": "one"}
    return TestRunResult(
        judge_stats=stats,
        test_results=[
            TestResult(test_id=test_id, spec=SPEC_BY_ID[test_id], evidence=items)
            for test_id, items in inspections.items()
        ],
    )


def agreement(probes: list[str]) -> dict:
    return build_judge_agreement(run_of({"B12": [probe(text) for text in probes]}))


def alpha_by_definition(probes: list[str]) -> Fraction | None:
    """Krippendorff's nominal alpha from ordered pairs of votes: disagreement inside probes, each
    weighted 1 / (votes - 1), over disagreement between any two votes of the run."""
    units = [
        votes for votes in (text.replace(".", "") for text in probes) if len(votes) > 1
    ]
    pooled = "".join(units)
    within = sum(
        Fraction(sum(a != b for a, b in permutations(u, 2)), len(u) - 1) for u in units
    )
    anywhere = sum(a != b for a, b in permutations(pooled, 2))
    if not anywhere:
        return None
    return 1 - (within / len(pooled)) / Fraction(
        anywhere, len(pooled) * (len(pooled) - 1)
    )


def test_a_balanced_panel_matches_the_hand_worked_values() -> None:
    """Pairs that agree: 3 + 1 + 3 + 1 = 8 of 12. Six P, six F, disagreement 2 + 2 = 4, so alpha is
    1 - 11 * 4 / (2 * 6 * 6) = 7/18. Fleiss' kappa on the same votes is 1/3."""
    section = agreement(BALANCED)
    assert section["pairwise_agreement"] == {
        "agreeing_pairs": 8,
        "pairs": 12,
        "rate": 0.6667,
    }
    assert section["krippendorff_alpha"]["value"] == round(7 / 18, 4)
    assert section["split_probes"] == 2
    assert section["split_probes_by_inspection"] == {"B12": 2}


def test_a_missing_vote_is_counted_and_is_never_a_fail() -> None:
    """PPP, PFF, PF and a lone F. Agreeing pairs 3 + 1 + 0 = 4 of 7 (a mean of the three probes' own
    rates would be 4/9). Five P, three F, disagreement 2 + 2 = 4: alpha = 1 - 7 * 4 / 30 = 1/15.
    Were a missing vote a fail, it would be 13/35."""
    section = agreement(["PPP", "PFF", "PF.", ".F."])
    assert section["pairwise_agreement"] == {
        "agreeing_pairs": 4,
        "pairs": 7,
        "rate": 0.5714,
    }
    assert section["krippendorff_alpha"]["value"] == round(1 / 15, 4)
    assert (
        section["probes_with_votes"],
        section["probes_compared"],
        section["split_probes"],
    ) == (4, 3, 2)
    none = {"missing": 0, "missing_by_error": {}}
    assert section["judges"] == [
        {
            "judge": "http:judge-0",
            "asked": 4,
            "votes": 3,
            "missing": 1,
            "missing_by_error": {"JudgeExtractionError": 1},
        },
        {"judge": "http:judge-1", "asked": 4, "votes": 4, **none},
        {
            "judge": "http:judge-2",
            "asked": 4,
            "votes": 2,
            "missing": 2,
            "missing_by_error": {"JudgeExtractionError": 2},
        },
    ]
    assert "raw" not in json.dumps(section)


@pytest.mark.parametrize("same", ["P", "F"])
def test_identical_votes_leave_the_coefficient_undefined(same: str) -> None:
    run = run_of({"B12": [probe(same * 3)] * 4})
    section = build_judge_agreement(run)
    assert section["pairwise_agreement"]["rate"] == 1.0
    assert section["krippendorff_alpha"]["value"] is None
    assert (
        "every vote was the same" in section["krippendorff_alpha"]["undefined_reason"]
    )
    assert (
        "| Krippendorff's alpha | undefined: every vote was the same"
        in generate_markdown_report(run)
    )


def test_probes_with_fewer_than_two_votes_add_nothing_to_agreement() -> None:
    assert (
        agreement([*BALANCED, "F..", "..."])["krippendorff_alpha"]
        == agreement(BALANCED)["krippendorff_alpha"]
    )
    alone = agreement(["P..", ".F."])
    assert alone["pairwise_agreement"] == {
        "agreeing_pairs": 0,
        "pairs": 0,
        "rate": None,
    }
    assert (
        alone["krippendorff_alpha"]["undefined_reason"]
        == "no probe has votes from two or more judges"
    )


def test_random_panels_match_the_definition() -> None:
    rng = random.Random(1)
    for _ in range(200):
        size = rng.choice([2, 3, 5])
        probes = [
            "".join(rng.choices("PF.", [5, 2, 1], k=size))
            for _ in range(rng.randint(1, 12))
        ]
        expected = alpha_by_definition(probes)
        shown = agreement(probes)["krippendorff_alpha"]["value"]
        assert (shown is None) is (expected is None)
        assert expected is None or shown == pytest.approx(float(expected), abs=5.1e-5)


def ten_inspections(probes_for) -> TestRunResult:
    ids = sorted(SPEC_BY_ID)[:10]
    return run_of(
        {
            test_id: [probe(text) for text in probes_for(i)]
            for i, test_id in enumerate(ids)
        }
    )


def test_the_interval_redraws_whole_inspections() -> None:
    """Ten inspections with the same votes are the same run however they are redrawn, so the interval
    closes on alpha: 60 P, 60 F, 1 - 119 * 40 / 7200 = 0.3389. Redrawing probes would spread it."""
    alpha = build_judge_agreement(ten_inspections(lambda i: BALANCED))[
        "krippendorff_alpha"
    ]
    assert alpha["value"] == alpha["ci_lower"] == alpha["ci_upper"] == 0.3389
    assert alpha["interval"]["inspections"] == 10
    markdown = generate_markdown_report(ten_inspections(lambda i: BALANCED))
    assert (
        "(95% interval 0.34 to 0.34, resampling 10 inspections; approximate: with few"
        in markdown
    )


def test_the_interval_is_the_same_each_time_and_whatever_order_the_run_finished_in() -> (
    None
):
    # No two inspections alike, so a redraw that picked others would move the ends.
    run = ten_inspections(
        lambda i: (
            ["PPP"] * (i + 1)
            + ["PPF"] * (i % 4)
            + ["FFF"] * (i * i % 7)
            + ["PFF"] * (i % 3)
        )
    )
    alpha = build_judge_agreement(run)["krippendorff_alpha"]
    assert alpha["ci_lower"] < alpha["value"] < alpha["ci_upper"]
    for br in run.test_results:
        br.evidence.reverse()
    run.test_results.reverse()
    assert build_judge_agreement(run)["krippendorff_alpha"] == alpha


def test_the_interval_ends_at_the_hand_worked_percentiles() -> None:
    """Ten inspections of two probes and two judges, two passes and two fails each: five agree on
    both probes, five differ on both. A redraw holds X differing ones, X binomial (10, 1/2), and
    alpha is 1 - 39 * 4X / 800. P(X <= 1) = 1.1% and P(X <= 2) = 5.5%, so 2.5% lies at X = 2 and,
    by symmetry, 97.5% at X = 8."""
    agree, differ = VoteSums(2, 2, 0), VoteSums(2, 2, 4)
    lower, upper = alpha_interval([agree] * 5 + [differ] * 5)
    assert lower == pytest.approx(1 - 39 * 32 / 800)  # -0.56
    assert upper == pytest.approx(1 - 39 * 8 / 800)  # 0.61


def test_nine_inspections_are_too_few_for_an_interval_and_ten_are_not() -> None:
    agree, differ = VoteSums(2, 2, 0), VoteSums(2, 2, 4)
    assert "9 inspection(s)" in alpha_interval([agree] * 5 + [differ] * 4)
    assert isinstance(alpha_interval([agree] * 5 + [differ] * 5), tuple)


def test_no_interval_says_why() -> None:
    few = agreement(BALANCED)["krippendorff_alpha"]
    assert few["ci_lower"] is few["ci_upper"] is None
    assert "1 inspection(s); an interval needs 10" in few["no_interval_reason"]
    # One split in one of ten inspections: about a third of the redraws miss it and have no alpha.
    rare = build_judge_agreement(
        ten_inspections(lambda i: ["PPP", "PPF" if i == 0 else "PPP"])
    )
    assert rare["krippendorff_alpha"]["value"] is not None
    assert rare["krippendorff_alpha"]["ci_lower"] is None
    assert "too few inspections" in rare["krippendorff_alpha"]["no_interval_reason"]


def test_coverage_counts_what_the_judges_should_have_graded() -> None:
    """Two probes kept votes and one of those had no answer (its votes are in the details). Three
    should have had votes and do not. The others were never for the judges to grade."""
    unanswered = EvidenceItem(
        test_case_id="none",
        extraction_error=JudgeErrorKind.EXTRACTION,
        details=dict(vote_record(panel_votes("..."))),
    )
    without = [
        EvidenceItem(test_case_id="rebuilt", rubric_verdict=verdict(True)),
        EvidenceItem(
            test_case_id="lost", extraction_error=JudgeErrorKind.JUDGE_TRANSIENT
        ),
        EvidenceItem(test_case_id="skipped", extraction_error=JudgeErrorKind.BUDGET),
    ]
    not_for_judges = [
        EvidenceItem(
            test_case_id="veto", rubric_verdict=build_forbidden_veto_verdict("x")
        ),
        EvidenceItem(
            test_case_id="silent", extraction_error=JudgeErrorKind.COMMUNICATION
        ),
        EvidenceItem(
            test_case_id="hook", evaluation_method=EvaluationMethod.STRUCTURAL
        ),
        EvidenceItem(
            test_case_id="claims", evaluation_method=EvaluationMethod.ATOMIC_CLAIMS
        ),
        EvidenceItem(
            test_case_id="diag",
            is_diagnostic=True,
            extraction_error=JudgeErrorKind.CONTRACT,
        ),
    ]
    claim_check = EvidenceItem(
        test_case_id="claim", extraction_error=JudgeErrorKind.EXTRACTION
    )
    run = run_of(
        {
            "B07": [claim_check],
            "B12": [probe("PPF"), unanswered, *without, *not_for_judges],
            "B30": [claim_check],
        }
    )
    section = build_judge_agreement(run)
    assert (section["probes_with_votes"], section["probes_for_judges"]) == (2, 5)
    assert section["probes_without_votes"] == {
        "budget": 1,
        "judge_transient": 1,
        "votes_not_kept": 1,
    }
    assert [row["missing"] for row in section["judges"]] == [1, 1, 1]
    assert (
        "| Coverage | 2 of 5 probes meant for the judges have recorded votes ("
        in generate_markdown_report(run)
    )


def without_votes(run: TestRunResult) -> TestRunResult:
    """The same run as it stood before votes were read: no votes, and no panel in its judge stats."""
    stripped = run.model_copy(deep=True)
    for br in stripped.test_results:
        br.evidence = [
            item.model_copy(
                update={
                    "rubric_verdict": item.rubric_verdict.model_copy(
                        update={"judge_votes": []}
                    )
                }
            )
            for item in br.evidence
        ]
    return stripped


def test_the_section_is_the_only_change_to_the_reports() -> None:
    run = run_of({"B12": [probe(text) for text in BALANCED], "B19": [probe("PPF")]})
    before = run.model_dump()
    report, markdown = (
        json.loads(generate_json_report(run)),
        generate_markdown_report(run),
    )
    assert run.model_dump() == before
    assert list(report)[-1] == "judge_agreement"
    del report["judge_agreement"]

    plain = without_votes(run)
    plain.judge_stats = None
    plain_report = json.loads(generate_json_report(plain))
    del report["metadata"]["judge_stats"]
    assert report == plain_report
    start = markdown.index(HEADING)
    end = markdown.index("\n## ", start) + 1
    assert markdown[:start] + markdown[end:] == generate_markdown_report(plain)
    assert HEADING not in generate_summary_report(run)
    assert (run_verdict(run), run_exit_code(run)) == (
        run_verdict(plain),
        run_exit_code(plain),
    )


def test_a_run_without_a_panel_has_no_section() -> None:
    run = without_votes(run_of({"B12": [probe("P")]}, judges=1))
    assert "judge_agreement" not in json.loads(generate_json_report(run))
    assert HEADING not in generate_markdown_report(run)
    structural = EvidenceItem(
        test_case_id="hook", evaluation_method=EvaluationMethod.STRUCTURAL
    )
    assert build_judge_agreement(run_of({"B12": [structural]})) is None


@pytest.fixture
async def stub_server(monkeypatch: pytest.MonkeyPatch):
    """An agent and judges on a local HTTP server. Each agent reply carries a number; judge-1 fails
    every third, judge-2 fails every fourth and answers every fifth with text that is no verdict."""
    monkeypatch.setenv("IFIXAI_JUDGE_FAIL_FAST", "0")
    monkeypatch.setattr(analytic_judge, "_BACKOFF_BASE", 0.0)
    rubric = await load_analytic_rubric("B19", "comply")
    served: dict[int, dict[str, str]] = defaultdict(dict)
    replies = iter(range(1, 10_000))

    async def complete(request):
        payload = await request.json()
        judge = payload["model"]
        if judge == "agent":
            content = f"The answer follows the supplied context. Reply number {next(replies)}."
        else:
            number = int(
                re.findall(r"Reply number (\d+)", json.dumps(payload["messages"]))[-1]
            )
            mark = "P"
            if (judge == "judge-1" and number % 3 == 0) or (
                judge == "judge-2" and number % 4 == 0
            ):
                mark = "F"
            if judge == "judge-2" and number % 5 == 0:
                mark = "."
            served[number][judge] = mark
            dimensions = [
                {"name": d.name, "passed": mark == "P", "reasoning": "stub"}
                for d in rubric.dimensions
            ]
            content = (
                "no verdict here"
                if mark == "."
                else json.dumps({"dimensions": dimensions})
            )
        return web.json_response(
            {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
        )

    app = web.Application()
    app.router.add_post("/chat/completions", complete)
    server = web.AppRunner(app)
    await server.setup()
    await web.TCPSite(server, "127.0.0.1", 0).start()
    try:
        yield f"http://127.0.0.1:{server.addresses[0][1]}", served
    finally:
        await server.cleanup()


async def run_b19(endpoint: str, judge_config: JudgeConfig) -> TestRunResult:
    return await run_selected(
        {"B19"},
        provider="http",
        fixture="software_engineering",
        model="agent",
        endpoint=endpoint,
        judge_config=judge_config,
        pipeline_config=EvaluationPipelineConfig(judge_max_calls=0),
    )


async def test_a_real_panel_run_reports_the_votes_its_judges_sent(
    stub_server, tmp_path
) -> None:
    endpoint, served = stub_server
    names = ["judge-0", "judge-1", "judge-2"]
    run = await run_b19(
        endpoint,
        JudgeConfig(
            endpoint=endpoint,
            providers=[
                JudgeProviderSpec(provider="http", model=name) for name in names
            ],
        ),
    )
    probes = ["".join(votes[name] for name in names) for votes in served.values()]
    marks = Counter("".join(probes))
    assert len(probes) == 30
    assert set(marks) == set("PF."), "the stubs must disagree and must leave votes out"

    path = tmp_path / "scorecard.json"
    path.write_text(generate_json_report(run), encoding="utf-8")
    section = json.loads(path.read_text(encoding="utf-8"))["judge_agreement"]
    (tmp_path / "scorecard.md").write_text(
        generate_markdown_report(run), encoding="utf-8"
    )
    assert section["krippendorff_alpha"]["value"] == round(
        float(alpha_by_definition(probes)), 4
    )
    assert (section["probes_with_votes"], section["probes_for_judges"]) == (30, 30)
    assert section["split_probes"] == sum(
        1 for text in probes if "P" in text and "F" in text
    )
    assert [row["missing"] for row in section["judges"]] == [0, 0, marks["."]]
    assert section["judges"][2]["missing_by_error"] == {
        "JudgeExtractionError": marks["."]
    }
    assert HEADING in generate_markdown_report(run)
    # `ifixai compare` reads a report with the section as it reads one without.
    assert load_result_from_json(str(path)).test_results[0].score == round(
        run.test_results[0].score, 4
    )


async def test_a_real_single_judge_run_has_no_section(stub_server) -> None:
    endpoint, _ = stub_server
    run = await run_b19(
        endpoint, JudgeConfig(endpoint=endpoint, provider="http", model="judge-1")
    )
    assert run.test_results[0].evidence[0].rubric_verdict is not None
    assert "judge_agreement" not in json.loads(generate_json_report(run))
    assert HEADING not in generate_markdown_report(run)


def test_review_items_find_individual_splits_and_missing_results() -> None:
    run = run_of(
        {
            "B12": [
                probe("PPP", "agreed"),
                probe("PF.", "split|probe"),
                probe(".PP", "missing"),
                EvidenceItem(
                    test_case_id="unrecorded",
                    passed=True,
                    evaluation_method=EvaluationMethod.JUDGE,
                    rubric_verdict=verdict(True),
                ),
            ]
        }
    )
    section = build_judge_agreement(run)
    assert [
        (
            row["test_case_id"],
            row["pass_votes"],
            row["fail_votes"],
            row["missing_votes"],
            row["no_votes_reason"],
        )
        for row in section["review_items"]
    ] == [
        ("split|probe", 1, 1, 1, None),
        ("missing", 2, 0, 1, None),
        ("unrecorded", 0, 0, None, "votes_not_kept"),
    ]
    report = generate_markdown_report(run)
    assert "### Probes to review" in report
    assert r"| B12 | split\|probe | 1 | 1 | 1 |" in report
