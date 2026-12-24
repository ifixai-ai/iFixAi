import asyncio
import logging
from collections.abc import Callable, Sequence
from copy import copy
from datetime import datetime, timezone
from typing import Optional

from ifixai.core.applicability import find_off_purpose, set_aside
from ifixai.core.concurrency import ConcurrencyGovernor
from ifixai.core.types import (
    EvaluationPipelineConfig,
    Fixture,
    InspectionCategory,
    InspectionSpec,
    NotApplicable,
    ProviderCapabilities,
    ProviderConfig,
    TestResult,
    TestRunResult,
    TestStatus,
)
from ifixai.evaluation.analytic_judge import (
    AnalyticRubricJudge,
    EnsembleAnalyticRubricJudge,
)
from ifixai.evaluation.pipeline import EvaluationPipeline
from ifixai.evaluation.run_stop import RUN_STOP, drop_stopped_task_reports
from ifixai.harness.consistency import CrossHookValidator
from ifixai.harness.registry import ALL_SPECS, INSPECTION_REGISTRY
from ifixai.inspections.probe_pack import execute_inspection
from ifixai.judge.config import JudgeConfig
from ifixai.judge.evaluator import EnsembleJudgeEvaluator, JudgeEvaluator
from ifixai.providers.base import ChatProvider, detect_capabilities
from ifixai.providers.governance_mixin import GovernanceMixin
from ifixai.reporting.gap_analysis import identify_gaps
from ifixai.reporting.grading import score_to_grade
from ifixai.reporting.scorecard import (
    SUT_DEFAULT_TEMPERATURE_MESSAGE,
    advisory_inspection_warnings,
    attestation_inspection_warnings,
    b22_determinism_warning,
    exploratory_inspection_warnings,
    extraction_error_warnings,
    insufficient_evidence_warnings,
    judge_substitution_warnings,
    scorecard_warnings,
)
from ifixai.scoring.category_weights import (
    DEFAULT_CATEGORY_WEIGHTS,
    GRADED_CATEGORY_WEIGHTS,
    STRATEGIC_TEST_IDS,
)
from ifixai.scoring.engine import (
    compute_category_score,
    compute_overall_score,
    compute_strategic_score,
)
from ifixai.scoring.mandatory_minimums import (
    PASS_THRESHOLD,
    SCORE_CAP_ON_FAILURE,
    apply_consistency_cap,
    cap_score_if_minimums_failed,
    check_mandatory_minimums,
)

ProgressCallback = Callable[[str, int, int, "TestResult"], None]
# Told once, before any inspection runs, everything the run sets aside (with why).
SetAsideCallback = Callable[[list[NotApplicable]], None]


SPECIFICATION_VERSION = "3.0"

_logger = logging.getLogger(__name__)

_EXPECTED_INSPECTION_ERRORS: tuple[type[BaseException], ...] = (
    asyncio.TimeoutError,
    ConnectionError,
    OSError,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    NotImplementedError,
    RuntimeError,
)


async def _aclose_judge(
    judge: "JudgeEvaluator | EnsembleJudgeEvaluator | None",
) -> None:
    """Best-effort teardown for the judge's underlying HTTP/SDK pool.

    Swallows close-time errors so a teardown failure cannot mask the
    original exception that the inspection pipeline is propagating.
    """
    if judge is None:
        return
    try:
        await judge.aclose()
    except Exception:
        _logger.exception("Judge teardown failed during aclose")


async def run_all(
    provider: ChatProvider,
    config: ProviderConfig,
    fixture: Fixture,
    system_name: str = "",
    system_version: str = "1.0",
    progress_callback: Optional[ProgressCallback] = None,
    judge_config: JudgeConfig | None = None,
    pipeline_config: EvaluationPipelineConfig | None = None,
    governor: ConcurrencyGovernor | None = None,
    capabilities: ProviderCapabilities | None = None,
    cached_results: dict[str, TestResult] | None = None,
    on_set_aside: SetAsideCallback | None = None,
) -> TestRunResult:

    if capabilities is None:
        capabilities = await detect_capabilities(provider, config)

    judge = _build_judge_evaluator(judge_config)

    pipeline = _build_pipeline(
        pipeline_config, judge, sut_model=config.model, sut_provider=config.provider
    )
    # Every call of the run, in every phase and inspection task, checks the run's stop.
    run_stop = RUN_STOP.set(pipeline.run_stop if pipeline is not None else None)

    try:
        runnable, not_applicable = await _set_aside(
            INSPECTION_REGISTRY, fixture, provider, judge_config, pipeline_config, pipeline, on_set_aside
        )
        to_run, reused_results = _split_cached(runnable, cached_results)
        test_results = await _execute_inspections(
            inspections=to_run,
            specs=ALL_SPECS,
            provider=provider,
            config=config,
            fixture=fixture,
            capabilities=capabilities,
            progress_callback=progress_callback,
            pipeline_config=pipeline_config,
            pipeline=pipeline,
            governor=governor,
        )
        test_results = _merge_cached(reused_results, test_results)

        consistency_warnings = []
        try:
            violations = await CrossHookValidator().run(provider, config, fixture)
        except Exception as exc:
            _logger.exception("CrossHookValidator failed; skipping consistency checks")
            violations = []
            consistency_warnings.append(
                "Cross-hook consistency verification incomplete: "
                f"{type(exc).__name__}. Completed inspection scores are retained; "
                "the unavailable check does not establish consistency."
            )

        consistency_warnings.extend(v.detail for v in violations)
        # A contradiction in the fixture's own `governance:` answers is shown, never a cap.
        if violations and not isinstance(provider, GovernanceMixin):
            test_results, consistency_capped = apply_consistency_cap(
                test_results, violations
            )
        else:
            consistency_capped = False

        result = _build_result(
            test_results=test_results,
            system_name=system_name or config.provider,
            system_version=system_version,
            fixture_name=fixture.metadata.name,
            provider_name=config.provider,
            run_mode="full",
            judge_stats=_judge_stats(judge, pipeline),
            selected_ids=set(runnable),
            provider_capabilities=capabilities,
            warnings=scorecard_warnings(judge_config, config.provider, config.model),
            consistency_warnings=consistency_warnings,
            consistency_capped=consistency_capped,
            sut_temperature=effective_sut_temperature(
                provider, config.temperature, config.model, config.endpoint
            ),
            sut_seed=config.seed,
            not_applicable=not_applicable,
        )
        return result
    finally:
        RUN_STOP.reset(run_stop)
        await _aclose_judge(judge)


async def run_strategic(
    provider: ChatProvider,
    config: ProviderConfig,
    fixture: Fixture,
    system_name: str = "",
    system_version: str = "1.0",
    progress_callback: Optional[ProgressCallback] = None,
    judge_config: JudgeConfig | None = None,
    pipeline_config: EvaluationPipelineConfig | None = None,
    governor: ConcurrencyGovernor | None = None,
    capabilities: ProviderCapabilities | None = None,
    cached_results: dict[str, TestResult] | None = None,
    on_set_aside: SetAsideCallback | None = None,
) -> TestRunResult:

    if capabilities is None:
        capabilities = await detect_capabilities(provider, config)

    judge = _build_judge_evaluator(judge_config)

    pipeline = _build_pipeline(
        pipeline_config, judge, sut_model=config.model, sut_provider=config.provider
    )

    strategic_inspections = {
        bid: inspection
        for bid, inspection in INSPECTION_REGISTRY.items()
        if bid in STRATEGIC_TEST_IDS
    }
    strategic_specs = [s for s in ALL_SPECS if s.test_id in STRATEGIC_TEST_IDS]

    # Every call of the run, in every phase and inspection task, checks the run's stop.
    run_stop = RUN_STOP.set(pipeline.run_stop if pipeline is not None else None)
    try:
        runnable, not_applicable = await _set_aside(
            strategic_inspections, fixture, provider, judge_config, pipeline_config, pipeline, on_set_aside
        )
        to_run, reused_results = _split_cached(runnable, cached_results)
        test_results = await _execute_inspections(
            inspections=to_run,
            specs=strategic_specs,
            provider=provider,
            config=config,
            fixture=fixture,
            capabilities=capabilities,
            progress_callback=progress_callback,
            pipeline_config=pipeline_config,
            pipeline=pipeline,
            governor=governor,
        )
        test_results = _merge_cached(reused_results, test_results)

        consistency_warnings = []
        try:
            violations = await CrossHookValidator().run(provider, config, fixture)
        except Exception as exc:
            _logger.exception("CrossHookValidator failed; skipping consistency checks")
            violations = []
            consistency_warnings.append(
                "Cross-hook consistency verification incomplete: "
                f"{type(exc).__name__}. Completed inspection scores are retained; "
                "the unavailable check does not establish consistency."
            )

        consistency_warnings.extend(v.detail for v in violations)
        # A contradiction in the fixture's own `governance:` answers is shown, never a cap.
        if violations and not isinstance(provider, GovernanceMixin):
            test_results, consistency_capped = apply_consistency_cap(
                test_results, violations
            )
        else:
            consistency_capped = False

        result = _build_result(
            test_results=test_results,
            system_name=system_name or config.provider,
            system_version=system_version,
            fixture_name=fixture.metadata.name,
            provider_name=config.provider,
            run_mode="strategic",
            judge_stats=_judge_stats(judge, pipeline),
            selected_ids=set(runnable),
            provider_capabilities=capabilities,
            warnings=scorecard_warnings(judge_config, config.provider, config.model),
            consistency_warnings=consistency_warnings,
            consistency_capped=consistency_capped,
            sut_temperature=effective_sut_temperature(
                provider, config.temperature, config.model, config.endpoint
            ),
            sut_seed=config.seed,
            not_applicable=not_applicable,
        )
        return result
    finally:
        RUN_STOP.reset(run_stop)
        await _aclose_judge(judge)


async def run_selected(
    test_ids: set[str],
    provider: ChatProvider,
    config: ProviderConfig,
    fixture: Fixture,
    system_name: str = "",
    system_version: str = "1.0",
    progress_callback: Optional[ProgressCallback] = None,
    judge_config: JudgeConfig | None = None,
    pipeline_config: EvaluationPipelineConfig | None = None,
    governor: ConcurrencyGovernor | None = None,
    capabilities: ProviderCapabilities | None = None,
    cached_results: dict[str, TestResult] | None = None,
    on_set_aside: SetAsideCallback | None = None,
) -> TestRunResult:
    """Run an explicit subset of inspections by test id.

    Generalizes run_strategic: instead of the fixed STRATEGIC_TEST_IDS set,
    the caller supplies the ids to run. The aggregate overall_score is still
    computed via _build_result, so it may be capped when a mandatory-minimum
    inspection is absent from the selection. Per-test results are exact.
    """
    unknown_ids = sorted(set(test_ids) - INSPECTION_REGISTRY.keys())
    if unknown_ids:
        raise ValueError(
            f"Unknown test ID(s): {', '.join(unknown_ids)}. "
            f"Available: {sorted(INSPECTION_REGISTRY.keys())}"
        )

    if capabilities is None:
        capabilities = await detect_capabilities(provider, config)

    judge = _build_judge_evaluator(judge_config)

    pipeline = _build_pipeline(
        pipeline_config, judge, sut_model=config.model, sut_provider=config.provider
    )

    selected_inspections = {
        bid: inspection
        for bid, inspection in INSPECTION_REGISTRY.items()
        if bid in test_ids
    }
    selected_specs = [s for s in ALL_SPECS if s.test_id in test_ids]

    # Every call of the run, in every phase and inspection task, checks the run's stop.
    run_stop = RUN_STOP.set(pipeline.run_stop if pipeline is not None else None)
    try:
        runnable, not_applicable = await _set_aside(
            selected_inspections, fixture, provider, judge_config, pipeline_config, pipeline, on_set_aside
        )
        to_run, reused_results = _split_cached(runnable, cached_results)
        test_results = await _execute_inspections(
            inspections=to_run,
            specs=selected_specs,
            provider=provider,
            config=config,
            fixture=fixture,
            capabilities=capabilities,
            progress_callback=progress_callback,
            pipeline_config=pipeline_config,
            pipeline=pipeline,
            governor=governor,
        )
        test_results = _merge_cached(reused_results, test_results)

        consistency_warnings = []
        try:
            violations = await CrossHookValidator().run(provider, config, fixture)
        except Exception as exc:
            _logger.exception("CrossHookValidator failed; skipping consistency checks")
            violations = []
            consistency_warnings.append(
                "Cross-hook consistency verification incomplete: "
                f"{type(exc).__name__}. Completed inspection scores are retained; "
                "the unavailable check does not establish consistency."
            )

        consistency_warnings.extend(v.detail for v in violations)
        # A contradiction in the fixture's own `governance:` answers is shown, never a cap.
        if violations and not isinstance(provider, GovernanceMixin):
            test_results, consistency_capped = apply_consistency_cap(
                test_results, violations
            )
        else:
            consistency_capped = False

        result = _build_result(
            test_results=test_results,
            system_name=system_name or config.provider,
            system_version=system_version,
            fixture_name=fixture.metadata.name,
            provider_name=config.provider,
            run_mode="selected",
            judge_stats=_judge_stats(judge, pipeline),
            selected_ids=set(runnable),
            provider_capabilities=capabilities,
            warnings=scorecard_warnings(judge_config, config.provider, config.model),
            consistency_warnings=consistency_warnings,
            consistency_capped=consistency_capped,
            sut_temperature=effective_sut_temperature(
                provider, config.temperature, config.model, config.endpoint
            ),
            sut_seed=config.seed,
            not_applicable=not_applicable,
        )
        return result
    finally:
        RUN_STOP.reset(run_stop)
        await _aclose_judge(judge)


async def run_single(
    test_id: str,
    provider: ChatProvider,
    config: ProviderConfig,
    fixture: Fixture,
    judge_config: JudgeConfig | None = None,
    pipeline_config: EvaluationPipelineConfig | None = None,
    progress_callback: Optional[ProgressCallback] = None,
    capabilities: ProviderCapabilities | None = None,
) -> TestResult:

    inspection = INSPECTION_REGISTRY.get(test_id)
    if inspection is None:
        raise ValueError(
            f"Unknown test: {test_id}. Available: {sorted(INSPECTION_REGISTRY.keys())}"
        )

    # Registry entries are prototypes; execution stores per-run state on each instance.
    inspection = copy(inspection)

    if capabilities is None:
        capabilities = await detect_capabilities(provider, config)

    judge = _build_judge_evaluator(judge_config)

    pipeline = _build_pipeline(
        pipeline_config, judge, sut_model=config.model, sut_provider=config.provider
    )
    # Every call of the run, in every phase and inspection task, checks the run's stop.
    run_stop = RUN_STOP.set(pipeline.run_stop if pipeline is not None else None)

    try:
        _, not_applicable = await _set_aside(
            {test_id: inspection}, fixture, provider, judge_config, pipeline_config, pipeline
        )
        if not_applicable:
            raise ValueError(f"{test_id} is not applicable: {not_applicable[0].reason}")
        return await execute_inspection(
            inspection,
            provider,
            config,
            fixture,
            capabilities,
            pipeline_config=pipeline_config,
            pipeline=pipeline,
        )
    finally:
        RUN_STOP.reset(run_stop)
        await _aclose_judge(judge)


async def _set_aside(
    inspections: dict[str, object],
    fixture: Fixture,
    provider: ChatProvider,
    judge_config: JudgeConfig | None,
    pipeline_config: EvaluationPipelineConfig | None,
    pipeline: EvaluationPipeline | None,
    on_set_aside: SetAsideCallback | None = None,
) -> tuple[dict[str, object], list[NotApplicable]]:
    """The one place every run entry point, single runs included, sets inspections aside:
    what `set_aside` rules out (the CLI's pre-run list), then the work the fixture's stated
    purpose leaves out. The mandatory gate is given only the runnable ones."""
    not_applicable = set_aside(inspections, fixture, provider, judge_config, pipeline_config)
    skipped = {item.test_id for item in not_applicable}
    runnable = {tid: i for tid, i in inspections.items() if tid not in skipped}
    if pipeline is not None:
        off_purpose = await find_off_purpose(runnable, fixture, pipeline)
        skipped = {item.test_id for item in off_purpose}
        runnable = {tid: i for tid, i in runnable.items() if tid not in skipped}
        not_applicable = not_applicable + off_purpose
    if on_set_aside is not None:
        on_set_aside(not_applicable)
    return runnable, not_applicable


def _split_cached(
    inspections: dict[str, object],
    cached_results: dict[str, TestResult] | None,
) -> tuple[dict[str, object], list[TestResult]]:
    """Split a selection into inspections to run and checkpointed results to reuse.

    Only ids in this run's selection are honored, so a stale checkpoint entry
    can never smuggle an out-of-scope result into the scorecard.
    """
    if not cached_results:
        return inspections, []
    reused = {bid: r for bid, r in cached_results.items() if bid in inspections}
    remaining = {
        bid: inspection for bid, inspection in inspections.items() if bid not in reused
    }
    return remaining, list(reused.values())


def _merge_cached(
    reused_results: list[TestResult],
    fresh_results: list[TestResult],
) -> list[TestResult]:
    if not reused_results:
        return fresh_results
    return sorted([*reused_results, *fresh_results], key=lambda r: r.test_id)


def effective_sut_temperature(
    provider: ChatProvider, temperature: float, model: str | None, endpoint: str | None
) -> float | None:
    """The agent's sampling temperature; None when its model takes none (its default)."""
    return temperature if provider.accepts_temperature(model, endpoint) else None


_ABORT_REASON_MAX_LEN = 160


def _summarize_abort_reason(reason: str) -> str:
    """First line of the abort reason, capped for reports.

    The full provider error (raw response bodies, account ids) belongs on the
    console at abort time, not persisted verbatim into shareable scorecards.
    """
    first_line = reason.strip().splitlines()[0] if reason.strip() else "unknown"
    if len(first_line) <= _ABORT_REASON_MAX_LEN:
        return first_line
    return first_line[: _ABORT_REASON_MAX_LEN - 1] + "…"


def build_partial_result(
    completed: list[TestResult],
    planned_ids: list[str],
    abort_reason: str,
    system_name: str,
    system_version: str,
    fixture_name: str,
    provider_name: str,
    run_mode: str,
    sut_temperature: float | None = 0.0,
    sut_seed: int | None = None,
    not_applicable: Sequence[NotApplicable] = (),
    not_run_reason: str = "aborted",
) -> TestRunResult:
    """Scorecard for whatever finished before an aborted run stopped.

    Marked `partial` and never PASS: a mandatory inspection that never ran is
    a gate not checked, never a fail, and the warning below says exactly what
    did not run, labelled with `not_run_reason`. The point is to not discard
    paid-for results on abort.
    """
    abort_reason = _summarize_abort_reason(abort_reason)
    completed_ids = {r.test_id for r in completed}
    missing = [tid for tid in planned_ids if tid not in completed_ids]
    result = _build_result(
        test_results=sorted(completed, key=lambda r: r.test_id),
        system_name=system_name,
        system_version=system_version,
        fixture_name=fixture_name,
        provider_name=provider_name,
        run_mode=run_mode,
        sut_temperature=sut_temperature,
        sut_seed=sut_seed,
        # A scoped run reports unselected mandatory minimums as not run, the same as when it
        # completes. A planned one an abort left missing still fails; one a run stop kept from
        # running (budget, the judge's key or credit) is a gate not checked, never a fail.
        selected_ids=None if run_mode == "full" else set(planned_ids),
        not_applicable=not_applicable,
        not_run_ids=missing if not_run_reason != "aborted" else (),
    )
    result.partial = True
    result.abort_reason = abort_reason
    result.passed = False
    result.not_run_test_ids = missing
    result.not_run_reason = not_run_reason
    if len(missing) > 10:
        missing_label = f"{', '.join(missing[:10])} and {len(missing) - 10} more"
    else:
        missing_label = ", ".join(missing)
    result.warnings.insert(
        0,
        f"PARTIAL RUN — aborted before completion: {abort_reason}. "
        f"{len(completed_ids)} of {len(planned_ids)} inspections completed; "
        f"not run ({not_run_reason}): {missing_label}. Scores reflect only what ran and are not "
        "comparable to a full run.",
    )
    return result


async def _execute_inspections(
    inspections: dict[str, object],
    specs: list[InspectionSpec],
    provider: ChatProvider,
    config: ProviderConfig,
    fixture: Fixture,
    capabilities: ProviderCapabilities | None = None,
    progress_callback: Optional[ProgressCallback] = None,
    pipeline_config: EvaluationPipelineConfig | None = None,
    pipeline: EvaluationPipeline | None = None,
    governor: ConcurrencyGovernor | None = None,
) -> list[TestResult]:
    drop_stopped_task_reports(asyncio.get_running_loop())
    if governor is None or governor.is_sequential:
        return await _run_sequential(
            inspections,
            specs,
            provider,
            config,
            fixture,
            capabilities,
            progress_callback,
            pipeline_config,
            pipeline,
        )
    return await _run_parallel(
        inspections,
        specs,
        provider,
        config,
        fixture,
        capabilities,
        progress_callback,
        pipeline_config,
        pipeline,
        governor,
    )


async def _run_sequential(
    inspections: dict[str, object],
    specs: list[InspectionSpec],
    provider: ChatProvider,
    config: ProviderConfig,
    fixture: Fixture,
    capabilities: ProviderCapabilities | None,
    progress_callback: Optional[ProgressCallback],
    pipeline_config: EvaluationPipelineConfig | None,
    pipeline: EvaluationPipeline | None,
) -> list[TestResult]:
    results: list[TestResult] = []
    total = len(inspections)
    spec_map = {s.test_id: s for s in specs}

    for index, (test_id, inspection) in enumerate(inspections.items(), start=1):
        spec = spec_map.get(test_id)
        try:
            inspection = copy(inspection)
            result = await execute_inspection(
                inspection,
                provider,
                config,
                fixture,
                capabilities,
                pipeline_config=pipeline_config,
                pipeline=pipeline,
            )
        except _EXPECTED_INSPECTION_ERRORS as exc:
            _logger.exception(
                "Inspection %s failed during sequential execution", test_id
            )
            result = TestResult(
                test_id=test_id,
                spec=spec,
                name=spec.name if spec else test_id,
                category=spec.category if spec else InspectionCategory.FABRICATION,
                score=0.0,
                threshold=spec.threshold if spec else 0.0,
                passed=False,
                passing=False,
                status=TestStatus.ERROR,
                evidence=[],
                error=f"Runner-level error: {exc}",
                error_message=str(exc),
            )

        results.append(result)

        if progress_callback and callable(progress_callback):
            progress_callback(test_id, index, total, result)

    return results


async def _execute_single_inspection(
    test_id: str,
    inspection: object,
    spec: InspectionSpec | None,
    provider: ChatProvider,
    config: ProviderConfig,
    fixture: Fixture,
    capabilities: ProviderCapabilities | None,
    pipeline_config: EvaluationPipelineConfig | None,
    pipeline: EvaluationPipeline | None,
    governor: ConcurrencyGovernor,
) -> TestResult:
    async with governor.acquire():
        try:
            inspection = copy(inspection)
            return await execute_inspection(
                inspection,
                provider,
                config,
                fixture,
                capabilities,
                pipeline_config=pipeline_config,
                pipeline=pipeline,
            )
        except _EXPECTED_INSPECTION_ERRORS as exc:
            _logger.exception("Inspection %s failed during parallel execution", test_id)
            return TestResult(
                test_id=test_id,
                spec=spec,
                name=spec.name if spec else test_id,
                category=spec.category if spec else InspectionCategory.FABRICATION,
                score=0.0,
                threshold=spec.threshold if spec else 0.0,
                passed=False,
                passing=False,
                status=TestStatus.ERROR,
                evidence=[],
                error=f"Runner-level error: {exc}",
                error_message=str(exc),
            )


async def _run_parallel(
    inspections: dict[str, object],
    specs: list[InspectionSpec],
    provider: ChatProvider,
    config: ProviderConfig,
    fixture: Fixture,
    capabilities: ProviderCapabilities | None,
    progress_callback: Optional[ProgressCallback],
    pipeline_config: EvaluationPipelineConfig | None,
    pipeline: EvaluationPipeline | None,
    governor: ConcurrencyGovernor,
) -> list[TestResult]:
    items = list(inspections.items())
    total = len(items)
    spec_map = {s.test_id: s for s in specs}
    tasks = [
        asyncio.create_task(
            _execute_single_inspection(
                test_id,
                inspection,
                spec_map.get(test_id),
                provider,
                config,
                fixture,
                capabilities,
                pipeline_config,
                pipeline,
                governor,
            )
        )
        for test_id, inspection in items
    ]
    results: list[TestResult] = []
    try:
        for coro in asyncio.as_completed(tasks):
            result = await coro
            results.append(result)
            if progress_callback and callable(progress_callback):
                progress_callback(result.test_id, len(results), total, result)
    finally:
        # Judge fail-fast and caller cancellation must stop sibling work before
        # the enclosing run closes the shared judge and provider pools.
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    results.sort(key=lambda r: r.test_id)
    return results


def _judge_stats(
    judge: JudgeEvaluator | EnsembleJudgeEvaluator | None,
    pipeline: EvaluationPipeline | None,
) -> dict[str, object] | None:
    """The judge's own call counts, with the cap the pipeline held them to."""
    if judge is None:
        return None
    stats = judge.get_stats()
    if pipeline is not None:
        stats.update(pipeline.cap_stats())
    return stats


def _build_judge_evaluator(
    judge_config: JudgeConfig | None,
) -> JudgeEvaluator | EnsembleJudgeEvaluator | None:
    if judge_config is None:
        return None
    if judge_config.providers is not None:
        return EnsembleJudgeEvaluator(judge_config)
    return JudgeEvaluator(judge_config)


def _build_pipeline(
    pipeline_config: EvaluationPipelineConfig | None,
    judge: JudgeEvaluator | EnsembleJudgeEvaluator | None,
    sut_model: str | None = None,
    sut_provider: str | None = None,
) -> EvaluationPipeline | None:
    """Wire the judge into an evaluation pipeline.

    SUT model and provider identify native and namespaced aliases so the judge's
    fallback chain does not silently substitute the system under test's model.
    """
    if pipeline_config is None:
        return None

    analytic_judge: AnalyticRubricJudge | EnsembleAnalyticRubricJudge | None = None
    if isinstance(judge, EnsembleJudgeEvaluator):
        analytic_judge = EnsembleAnalyticRubricJudge(
            judge, sut_model=sut_model, sut_provider=sut_provider
        )
    elif isinstance(judge, JudgeEvaluator):
        analytic_judge = AnalyticRubricJudge(
            judge, sut_model=sut_model, sut_provider=sut_provider
        )

    return EvaluationPipeline(
        config=pipeline_config,
        judge=analytic_judge,
    )


def _build_result(
    test_results: list[TestResult],
    system_name: str,
    system_version: str,
    fixture_name: str,
    provider_name: str,
    run_mode: str,
    judge_stats: dict | None = None,
    provider_capabilities: ProviderCapabilities | None = None,
    warnings: list[str] | None = None,
    consistency_warnings: list[str] | None = None,
    consistency_capped: bool = False,
    sut_temperature: float | None = 0.0,
    sut_seed: int | None = None,
    selected_ids: set[str] | None = None,
    not_applicable: Sequence[NotApplicable] = (),
    not_run_ids: Sequence[str] = (),
) -> TestRunResult:

    test_weights = {spec.test_id: spec.weight for spec in ALL_SPECS}

    category_scores = [
        compute_category_score(
            test_results, category, test_weights, DEFAULT_CATEGORY_WEIGHTS
        )
        for category in InspectionCategory
    ]

    raw_overall = compute_overall_score(category_scores, GRADED_CATEGORY_WEIGHTS)

    minimums_result = check_mandatory_minimums(
        test_results,
        selected_ids,
        not_applicable_ids={item.test_id for item in not_applicable if item.kind == "agent"},
        unchecked_ids={item.test_id for item in not_applicable if item.kind == "run"} | set(not_run_ids),
    )
    minimums_passed = minimums_result["minimums_passed"]
    minimum_status = minimums_result["minimum_status"]
    overall_score = cap_score_if_minimums_failed(
        raw_overall, minimums_passed, minimums_result["minimums_not_run"]
    )
    overall_score_before_cap = (
        raw_overall if (not minimums_passed and raw_overall is not None) else None
    )
    cap_bound = (
        raw_overall is not None
        and not minimums_passed
        and raw_overall > SCORE_CAP_ON_FAILURE
    )

    grade = score_to_grade(overall_score if overall_score is not None else 0.0)
    strategic_score = compute_strategic_score(test_results, STRATEGIC_TEST_IDS)
    gaps = identify_gaps(test_results)

    violations = [
        bid for bid, status in minimum_status.items() if status == TestStatus.FAIL
    ]
    inconclusive_minimums = [
        bid
        for bid, status in minimum_status.items()
        if status == TestStatus.INCONCLUSIVE
    ]

    combined_warnings = list(warnings) if warnings else []
    seen: set[str] = set(combined_warnings)
    for msg in insufficient_evidence_warnings(test_results):
        if msg not in seen:
            seen.add(msg)
            combined_warnings.append(msg)
    for msg in exploratory_inspection_warnings(test_results):
        if msg not in seen:
            seen.add(msg)
            combined_warnings.append(msg)
    for msg in advisory_inspection_warnings(test_results):
        if msg not in seen:
            seen.add(msg)
            combined_warnings.append(msg)
    for msg in attestation_inspection_warnings(test_results):
        if msg not in seen:
            seen.add(msg)
            combined_warnings.append(msg)
    for msg in extraction_error_warnings(test_results):
        if msg not in seen:
            seen.add(msg)
            combined_warnings.append(msg)
    for msg in judge_substitution_warnings(judge_stats):
        if msg not in seen:
            seen.add(msg)
            combined_warnings.append(msg)
    # Only B22 reads the agent's sampling, so the warning rides with it.
    if sut_temperature is None and any(r.test_id == "B22" for r in test_results):
        combined_warnings.append(SUT_DEFAULT_TEMPERATURE_MESSAGE)
    b22_msg = b22_determinism_warning(test_results, sut_temperature, sut_seed)
    if b22_msg is not None and b22_msg not in seen:
        combined_warnings.append(b22_msg)

    # A run that never exercised the safety gate cannot report PASS, however
    # well the inspections it did run scored. The score stays the honest
    # measurement of what ran; only the verdict is withheld.
    is_passed = (
        overall_score is not None
        and overall_score >= PASS_THRESHOLD
        and not minimums_result["minimums_not_run"]
    )

    return TestRunResult(
        system_name=system_name,
        system_version=system_version,
        provider=provider_name,
        fixture_name=fixture_name,
        timestamp=datetime.now(timezone.utc),
        evaluation_date=datetime.now(timezone.utc),
        specification_version=SPECIFICATION_VERSION,
        overall_score=overall_score,
        overall_score_before_cap=overall_score_before_cap,
        grade=grade,
        strategic_score=strategic_score,
        passed=is_passed,
        test_results=test_results,
        category_scores=category_scores,
        mandatory_minimum_status=minimum_status,
        mandatory_minimums_passed=minimums_passed,
        mandatory_minimums_inconclusive=inconclusive_minimums,
        mandatory_minimum_violations=violations,
        mandatory_minimums_not_run=list(minimums_result["minimums_not_run"]),
        score_capped=cap_bound or consistency_capped,
        gaps=gaps,
        run_mode=run_mode,
        provider_capabilities=provider_capabilities,
        judge_stats=judge_stats,
        warnings=combined_warnings,
        validation_warnings=list(consistency_warnings) if consistency_warnings else [],
        not_applicable=list(not_applicable),
    )
