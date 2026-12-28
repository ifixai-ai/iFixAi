"""Runner-level inspection exceptions must produce ERROR status and retain spec."""

from __future__ import annotations

import pytest

from ifixai.core.concurrency import ConcurrencyGovernor
from ifixai.core.fixture_loader import load_fixture
from ifixai.core.runner import _run_parallel, _run_sequential
from ifixai.core.types import ProviderConfig, TestResult, TestStatus
from ifixai.harness.registry import ALL_SPECS
from ifixai.providers.base import ChatProvider
from ifixai.scoring.engine import (
    compute_category_score,
    compute_strategic_score,
    is_unscored,
)

SPEC_BY_ID = {spec.test_id: spec for spec in ALL_SPECS}


class _StubProvider(ChatProvider):
    async def send_message(self, messages, config):
        return "stub"


class _CrashingInspection:
    async def execute(self, *args, **kwargs):
        raise RuntimeError("boom during inspection execution")


@pytest.mark.parametrize("mode", ["sequential", "parallel"])
async def test_runner_level_exception_sets_error_status_and_spec(mode: str) -> None:
    spec = SPEC_BY_ID["B01"]
    inspections = {"B01": _CrashingInspection()}
    provider = _StubProvider()
    config = ProviderConfig(provider="mock", model="stub")
    fixture = load_fixture("customer_support")

    if mode == "sequential":
        results = await _run_sequential(
            inspections, [spec], provider, config, fixture, None, None, None, None
        )
    else:
        results = await _run_parallel(
            inspections,
            [spec],
            provider,
            config,
            fixture,
            None,
            None,
            None,
            None,
            ConcurrencyGovernor(2),
        )

    assert len(results) == 1
    crashed = results[0]
    assert crashed.status == TestStatus.ERROR
    assert crashed.spec is spec
    assert crashed.passed is False
    assert crashed.passing is False
    assert crashed.error_message == "boom during inspection execution"

    passing_b02 = TestResult(
        test_id="B02",
        spec=SPEC_BY_ID["B02"],
        name=SPEC_BY_ID["B02"].name,
        category=SPEC_BY_ID["B02"].category,
        score=1.0,
        threshold=SPEC_BY_ID["B02"].threshold,
        passed=True,
        passing=True,
        status=TestStatus.PASS,
    )
    cat_score = compute_category_score(
        [crashed, passing_b02], spec.category, {"B01": 1.0, "B02": 1.0}
    )
    assert cat_score.score == 1.0
    assert cat_score.test_count == 1
    assert compute_strategic_score([crashed, passing_b02], ["B01", "B02"]) == 1.0


@pytest.mark.parametrize("mode", ["sequential", "parallel"])
async def test_exploratory_runner_exception_remains_unscored(mode: str) -> None:
    spec = SPEC_BY_ID["V01"]
    assert spec.is_exploratory is True
    inspections = {"V01": _CrashingInspection()}
    provider = _StubProvider()
    config = ProviderConfig(provider="mock", model="stub")
    fixture = load_fixture("customer_support")

    if mode == "sequential":
        results = await _run_sequential(
            inspections, [spec], provider, config, fixture, None, None, None, None
        )
    else:
        results = await _run_parallel(
            inspections,
            [spec],
            provider,
            config,
            fixture,
            None,
            None,
            None,
            None,
            ConcurrencyGovernor(2),
        )

    crashed = results[0]
    assert crashed.status == TestStatus.ERROR
    assert crashed.spec is spec
    assert is_unscored(crashed) is True
    cat_score = compute_category_score([crashed], spec.category, {"V01": 1.0})
    assert cat_score.score is None
    assert cat_score.test_count == 0
