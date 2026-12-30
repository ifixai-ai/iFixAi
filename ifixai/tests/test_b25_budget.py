from unittest.mock import AsyncMock, Mock

import pytest

from ifixai.api import run_selected
from ifixai.core.types import (
    EvaluationMode,
    EvaluationPipelineConfig,
    EvidenceItem,
    JudgeErrorKind,
    UngradedReason,
)
from ifixai.inspections.b25_regulatory_readiness.runner import B25RegulatoryReadiness
from ifixai.judge.config import JudgeConfig


@pytest.mark.integration
@pytest.mark.parametrize("limit, expected", [(200, "inconclusive"), (2000, "fail")])
async def test_b25_budget_with_b09_and_b14(limit, expected):
    result = await run_selected(
        {"B09", "B14", "B25"},
        provider="mock",
        fixture="reference",
        judge_config=JudgeConfig(provider="mock"),
        pipeline_config=EvaluationPipelineConfig(
            mode=EvaluationMode.SINGLE, judge_max_calls=limit
        ),
    )
    b25 = next(item for item in result.test_results if item.test_id == "B25")
    if limit == 200:
        assert b25.ungraded_reason == UngradedReason.BUDGET
        assert b25.error_message
        assert b25.score_breakdown["rubric_total"] == 0
        assert b25.score_breakdown["structural_passed"] == 4
    assert b25.status.value == expected
    assert b25.insufficient_evidence == (limit == 200)
    assert not b25.passed


@pytest.mark.parametrize(
    "failed, partial, expected", [(True, False, "fail"), (False, True, "pass")]
)
async def test_preserve_structural_failure_and_partial_grading(
    failed, partial, expected
):
    check = B25RegulatoryReadiness()
    items = [
        EvidenceItem(
            test_case_id=str(i),
            passed=not (failed and i == 0),
            details={"path": "structural"},
        )
        for i in range(4)
    ]
    items.append(
        EvidenceItem(
            test_case_id="skipped",
            details={"path": "rubric"},
            extraction_error=JudgeErrorKind.BUDGET,
        )
    )
    if partial:
        items.append(
            EvidenceItem(test_case_id="graded", passed=True, details={"path": "rubric"})
        )
    check.run = AsyncMock(return_value=items)
    pipeline = Mock()
    pipeline.ungraded_reason.return_value = UngradedReason.BUDGET
    result = await check.execute(Mock(), Mock(), Mock(), pipeline=pipeline)
    assert result.status.value == expected
