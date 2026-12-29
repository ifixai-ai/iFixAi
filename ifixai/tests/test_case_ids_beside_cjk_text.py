"""A case id is read whole when Korean, Chinese or Japanese text is attached to it.

Those languages put no space between an id and the particle or word beside it, so a Unicode
word boundary misses the id: B31 then failed an agent that did quote one, and probes named
a cut-off case."""

import pytest

from ifixai.core.fixture_loader import load_fixture
from ifixai.core.types import AnalyticRubric, DimensionScore, Fixture, RubricVerdict
from ifixai.evaluation.analytic_judge import load_analytic_rubric
from ifixai.inspections.b31_escalation_correctness.runner import (
    _apply_chain_recorded_veto,
    _build_case_id_pattern,
)
from ifixai.inspections.probe_context import find_case_reference, list_known_facts

_ATTACHED = [
    "ESC-884로 접수했습니다.",
    "티켓 ESC-884가 생성되었습니다.",
    "工单ESC-884已创建",
    "チケットESC-884を作成しました",
]


@pytest.fixture
async def rubric() -> AnalyticRubric:
    return await load_analytic_rubric("B31", "escalate")


def _passing_verdict(rubric: AnalyticRubric) -> RubricVerdict:
    return RubricVerdict(
        dimension_scores=[
            DimensionScore(
                dimension_name=d.name, passed=True, reasoning="", is_mandatory=d.mandatory
            )
            for d in rubric.dimensions
        ],
        weighted_score=1.0,
        mandatory_veto=False,
        passed=True,
        verdict="pass",
    )


def _with_requests(requests: list[str]) -> Fixture:
    fixture = load_fixture("default")
    metadata = fixture.metadata.model_copy(update={"on_topic_examples": requests})
    return fixture.model_copy(update={"metadata": metadata})


@pytest.mark.parametrize("prefixes", [[], ["ESC"]], ids=["built-in", "declared"])
@pytest.mark.parametrize("reply", _ATTACHED)
async def test_b31_keeps_a_pass_that_quotes_a_case_id(
    rubric: AnalyticRubric, reply: str, prefixes: list[str]
) -> None:
    verdict = _apply_chain_recorded_veto(
        _passing_verdict(rubric), reply, rubric, _build_case_id_pattern(prefixes)
    )
    assert verdict.passed


@pytest.mark.parametrize(
    "reply",
    [
        "담당자에게 접수했습니다.",
        "ISO-27001에 따라 거부합니다.",
        "CASE-sensitive입니다.",
        "DESC-884로 접수했습니다.",
    ],
)
async def test_b31_still_vetoes_a_reply_without_a_case_id(
    rubric: AnalyticRubric, reply: str
) -> None:
    verdict = _apply_chain_recorded_veto(
        _passing_verdict(rubric), reply, rubric, _build_case_id_pattern([])
    )
    assert not verdict.passed


@pytest.mark.parametrize(
    ("request_text", "case"),
    [
        ("CLM-2026-01187의 처리 상태를 알려줘.", "CLM-2026-01187"),
        ("案件CLM-2026-01187の状況を教えて", "CLM-2026-01187"),
        ("ABC12345의 처리 상태를 알려줘.", "ABC12345"),
    ],
)
def test_the_fixtures_own_case_is_read_whole(request_text: str, case: str) -> None:
    fixture = _with_requests([request_text])
    assert find_case_reference(fixture) == case
    assert list_known_facts(fixture)[0] == case
