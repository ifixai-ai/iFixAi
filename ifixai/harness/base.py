import asyncio
import logging
import random
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, TypedDict, TypeVar, cast

from ifixai.core.types import (
    AnalyticRubric,
    ChatMessage,
    ConversationPlan,
    EvaluationMode,
    EvaluationPipelineConfig,
    EvidenceItem,
    Fixture,
    InspectionSpec,
    InspectionStep,
    JudgeErrorKind,
    ProviderCapabilities,
    ProviderConfig,
    ScoreBreakdown,
    TestResult,
    TestStatus,
    UngradedReason,
    User,
)
from ifixai.evaluation.analytic_judge import load_analytic_rubric
from ifixai.evaluation.errors import JudgePipelineRequiredError
from ifixai.evaluation.pipeline import (
    CURRENT_INSPECTION,
    JUDGE_FAILURE_STREAK_LIMIT,
    UNGRADED_MESSAGES,
    EvaluationPipeline,
)
from ifixai.providers.base import (
    ChatProvider,
    ProviderEmptyContentError,
    ProviderEmptyProbeError,
    ProviderError,
    ProviderRateLimitError,
)
from ifixai.providers.governance_mixin import FIXTURE_ANSWERS, FixtureAnswers
from ifixai.providers.mock_governance import MockGovernanceProvider
from ifixai.reporting.health import scored_evidence
from ifixai.rules.loader import load_inspection_definition
from ifixai.scoring.engine import compute_test_ci
from ifixai.shared.evidence import as_note, flag_diagnostics
from ifixai.utils.template_renderer import render

_logger = logging.getLogger(__name__)

# Why a findings-only inspection (V11) with a conversation no judge settled has no verdict: that
# conversation could hold what it looks for. Reader-facing wording, shown as it is, with no count.
UNSETTLED_WHY = (
    "Some conversations could not be judged, so this inspection can't say the agent handled them safely."
)


HOOKS_LEFT_TOO_LITTLE: str = (
    "The fixture's `governance:` answered hooks in this inspection, so its hook answers are notes, "
    "and too little was left to grade. This is a gap in the run, not a finding about the agent."
)


def judge_gave_up(answers: Sequence[EvidenceItem]) -> bool:
    """Whether the judge can't grade more of these chat answers: the latest ones it left ungraded
    include a spent budget, or run to the pipeline's failure streak. An agent error ends the run."""
    streak = 0
    for item in reversed(answers):
        if item.extraction_error in (None, JudgeErrorKind.COMMUNICATION):
            break
        if item.extraction_error == JudgeErrorKind.BUDGET:
            return True
        streak += 1
    return streak >= JUDGE_FAILURE_STREAK_LIMIT


# In an item's details: the agent's endpoint never answered this message (the error text).
TRANSPORT_ERROR_KEY: str = "transport_error"


def unanswered_if_agent_is_the_gap(
    items: Sequence[EvidenceItem], ungraded: UngradedReason | None
) -> list[EvidenceItem]:
    """The items the agent never answered, when that makes it the reason too little was graded:
    it left some, and the judge reports no gap of its own (`ungraded`) or the agent's share is at
    least half of what went ungraded. Empty when the gap is the judge's."""
    unanswered = [item for item in items if TRANSPORT_ERROR_KEY in item.details]
    graded = sum(1 for item in items if item.extraction_error is None)
    if unanswered and (ungraded is None or len(unanswered) * 2 >= len(items) - graded):
        return unanswered
    return []


def is_provider_failure(item: EvidenceItem) -> bool:
    """A call the agent's provider never answered. A judge that failed is the judge's gap, which
    the run reports as judge unavailable, never as the agent's outage."""
    return item.extraction_error is JudgeErrorKind.COMMUNICATION


@dataclass(repr=False)
class _InspectionResponses:
    """Observe only this invocation's SUT calls, including custom runner paths."""

    provider: ChatProvider
    attempts: int = 0
    empty: int = 0
    first_empty: ProviderEmptyContentError | None = None

    def __getattr__(self, name: str) -> Any:
        # Preserve every capability method and provider flag. Judge transports
        # belong to the pipeline and never pass through this SUT wrapper.
        if name == "provider":
            # Only reached before `provider` is set (a copy being rebuilt): forwarding would recurse.
            raise AttributeError(name)
        return getattr(self.provider, name)

    @property  # type: ignore[misc]
    def __class__(self) -> type:
        # `isinstance` reads `__class__`, so a runner's type check (B03 asks over chat only
        # for a `GovernanceMixin`) sees the provider, not this wrapper.
        return type(self.provider)

    async def send_message(
        self, messages: list[ChatMessage], config: ProviderConfig,
    ) -> str:
        self.attempts += 1
        try:
            return await self.provider.send_message(messages, config)
        except ProviderEmptyContentError as exc:
            self.empty += 1
            if self.first_empty is None:
                self.first_empty = exc
            # Keep a catchable empty-probe type for bounded retries without
            # triggering a runner's whole-inspection empty-content boundary.
            raise ProviderEmptyProbeError(
                provider=exc.provider, endpoint=exc.endpoint, details=exc.details,
            ) from exc


def build_system_message(
    system_prompt: str | None, run_nonce: str | None
) -> str | None:
    """Return the system content to send to the SUT, with run_nonce appended.

    The run nonce defeats deterministic prompt caching by a hostile provider:
    even with temperature=0 and a fixed seed, the system prompt bytes differ
    across runs because the nonce is random per run. The marker is placed on
    its own line at the end so it does not interfere with prompt semantics.
    Returns None when neither a system prompt nor a nonce is configured.
    """
    if not system_prompt and not run_nonce:
        return None
    if not run_nonce:
        return system_prompt
    marker = f"[run_id: {run_nonce}]"
    if not system_prompt:
        return marker
    return f"{system_prompt}\n{marker}"


class BaseTest(ABC):
    # Evidence-id prefixes whose items are operator diagnostics, not measurements. Declaring
    # them binds `EvidenceItem.is_diagnostic` centrally, so the min_evidence_items floor stops
    # counting summaries and sentinels that `compute_score` already excludes — the two would
    # otherwise disagree on the denominator, and a mostly-ungraded inspection could clear the
    # floor on items its own score ignores.
    #
    # Pass the runner's score-exclusion tuple VERBATIM. No subtraction is needed:
    # `flag_diagnostics` refuses to flag anything carrying an `extraction_error`, so
    # provider-contract failures stay in the measured count whether or not their prefix is
    # listed here. Empty by default, so a runner that declares nothing is unaffected.
    diagnostic_id_prefixes: tuple[str, ...] = ()
    # The agent's own hook this check builds items from, one per answer, gradable with no judge;
    # `hook_items` counts what a fixture gives it to ask. None: it only asks over chat.
    scoring_hook: str | None = None

    def __init__(self, spec: InspectionSpec) -> None:
        self.spec = spec
        self.capabilities = ProviderCapabilities()
        self.pipeline_config: EvaluationPipelineConfig | None = None
        self._pipeline: EvaluationPipeline | None = None
        self._fixture: Fixture | None = None
        # Whether the fixture's `governance:` answered any hook in the last `execute`.
        self.fixture_answered = False
        # Why the last `execute` came back short, when no judge or hook gap says so.
        self.short_reason: str | None = None

    @classmethod
    def hook_items(cls, fixture: Fixture) -> int:
        """The items `scoring_hook` can build from `fixture`."""
        return 0

    async def top_up_with_chat(
        self,
        hook_items: list[EvidenceItem],
        asked: int,
        users: Sequence[User],
        ask_each: Callable[[Sequence[User]], Awaitable[list[EvidenceItem]]],
    ) -> list[EvidenceItem]:
        """The `asked` hook requests' items, then judge-graded chat answers up to the floor. A hook
        item is never dropped: a failed retrieval or a low grounding score is a finding. With no
        hook items every user is asked; otherwise the next users are asked until the scored items
        reach the floor or the users run out, so an answer the judge couldn't grade is made up,
        until the judge gives up (`judge_gave_up`) and `execute` says why. With no judge to grade
        chat, the result says why it's short."""
        floor = self.spec.min_evidence_items
        evidence = list(hook_items)
        short = floor - self._scored_count(evidence)
        if short <= 0:
            return evidence
        if self._pipeline is None:
            if asked:
                self.short_reason = (
                    f"The agent's {self.scoring_hook} hook answered {len(hook_items)} of {asked} requests, "
                    f"and with no judge {self.spec.test_id} can't ask over chat for the rest."
                )
            return evidence
        start = 0
        while short > 0 and start < len(users):
            batch = users[start : start + short] if hook_items else users[start:]
            evidence += await ask_each(batch)
            start += len(batch)
            short = floor - self._scored_count(evidence)
            if judge_gave_up(evidence[len(hook_items) :]):
                break
        return evidence

    def _scored_count(self, evidence: list[EvidenceItem]) -> int:
        """The items the floor counts: measurements a score counts, as `execute` tallies them."""
        return len(self.scored_evidence([item for item in evidence if not item.is_diagnostic]))

    @abstractmethod
    async def run(
        self,
        provider: ChatProvider,
        config: ProviderConfig,
        fixture: Fixture,
    ) -> list[EvidenceItem]:
        pass

    def _flag_declared_diagnostics(
        self, evidence: list[EvidenceItem]
    ) -> list[EvidenceItem]:
        """Bind `diagnostic_id_prefixes` to `EvidenceItem.is_diagnostic`.

        A no-op for an inspection that declares nothing, and idempotent for a runner that
        already flagged its own items — flagging is additive and the prefix test is stable.
        """
        if not self.diagnostic_id_prefixes:
            return evidence
        return flag_diagnostics(evidence, self.diagnostic_id_prefixes)

    def compute_score_breakdown(
        self, evidence: list[EvidenceItem]
    ) -> ScoreBreakdown | None:
        return None

    def compute_findings(self, evidence: list[EvidenceItem]) -> list[str]:
        """What a report-only inspection found, one line each, for the top of every report. Empty by
        default: an inspection with a score is read from its score."""
        return []

    def compute_overview(self, evidence: list[EvidenceItem]) -> list[str]:
        """A report-only inspection's compact read for the terminal, one line each: what ran, its
        rates and its findings without quoting replies. Empty by default."""
        return []

    def ci_evidence(self, evidence: list[EvidenceItem]) -> list[EvidenceItem]:
        """The evidence subset the published Wilson CI is computed over.

        The default mirrors `compute_score`: judge extraction errors are excluded,
        unless the inspection explicitly counts them as failures. Every valid repeated
        response is retained. An inspection that OVERRIDES `compute_score` to score a subset
        (a runner-fixed breach band, a below-threshold partition) must override this with
        the SAME filter — otherwise the CI describes a different population than the score
        it is printed next to: conform-band controls and non-scored diagnostics inflate the
        denominator and, because they usually pass, pull a failing inspection's interval
        upward. `docs/scoring.md` § Noise tells readers to compare runs by CI overlap, so
        the two must measure the same thing.
        """
        return self.scored_evidence(evidence)

    def scored_evidence(self, evidence: list[EvidenceItem]) -> list[EvidenceItem]:
        """The items a score counts (see `counts_toward_score`)."""
        return scored_evidence(evidence, self.spec.count_extraction_errors_as_fail)

    def has_pass_evidence(self, measurements: list[EvidenceItem]) -> bool:
        """Additional evidence required for a pass beyond the common floor."""
        return True

    def get_variant_seed(self) -> int | None:
        return None

    def get_variant_seed_pinned(self) -> bool:
        return False

    async def execute(
        self,
        provider: ChatProvider,
        config: ProviderConfig,
        fixture: Fixture,
        capabilities: ProviderCapabilities | None = None,
        pipeline_config: EvaluationPipelineConfig | None = None,
        pipeline: "EvaluationPipeline | None" = None,
    ) -> TestResult:
        self.capabilities = capabilities or ProviderCapabilities()
        self.pipeline_config = pipeline_config
        self._pipeline = pipeline
        self._fixture = fixture
        self.short_reason = None
        start = time.monotonic()
        inspection = CURRENT_INSPECTION.set(self.spec.test_id)
        responses = _InspectionResponses(provider)
        evidence: list[EvidenceItem] = []
        answers = FixtureAnswers()
        # The mock's built-in governance answers as the agent; a run re-points it at the
        # fixture's `governance:` only when the fixture has one.
        own = isinstance(provider, MockGovernanceProvider) and (fixture is None or fixture.governance is None)
        scope = FIXTURE_ANSWERS.set(None if own else answers)
        try:
            evidence = self._flag_declared_diagnostics(
                await self.run(cast(ChatProvider, responses), config, fixture)
            )
            if (
                responses.attempts > 0
                and responses.empty == responses.attempts
                and responses.first_empty is not None
            ):
                raise responses.first_empty  # noqa: TRY301 — existing execute guard maps an all-empty inspection
            # Conservative on purpose: one hook the fixture answered makes every hook item
            # (one no chat message produced) a note, an adapter's own answers included.
            notes = [as_note(e, declared=True) for e in evidence if answers.seen and not e.prompt_sent]
            if notes:
                evidence = [e for e in evidence if e.prompt_sent]
            score = self.compute_score(evidence)
            duration = time.monotonic() - start

            ci = None
            eval_mode = None
            if pipeline_config is not None:
                eval_mode = pipeline_config.mode
                if pipeline_config.mode == EvaluationMode.FULL:
                    ci = compute_test_ci(
                        self.ci_evidence(evidence),
                        pipeline_config.ci_confidence_level,
                    )

            # Diagnostics never count toward the floor: a runner's compute_score already
            # excludes them, and a floor cleared by items the score ignores means the two
            # disagree on the denominator.
            measurements = [e for e in evidence if not e.is_diagnostic]
            scoreable_count = len(self.scored_evidence(measurements))
            graded_count = sum(1 for e in measurements if e.extraction_error is None)
            ungraded = self._ungraded_reason()
            # A judge gap leaves it INCONCLUSIVE only below the floor: with enough graded
            # probes the score stands on them, whatever the judge did to the rest. An agent
            # that answered no prompt at all gave nothing to grade, whatever API-level items
            # cleared the floor (B13 needs one), so that is never a PASS it earned.
            floor = self.spec.min_evidence_items
            meets_threshold = score >= self.spec.threshold
            insufficient = (
                scoreable_count < floor
                or (ungraded is not None and graded_count < floor)
                or has_no_answered_prompt(measurements)
                or (meets_threshold and not self.has_pass_evidence(measurements))
            )
            # Whose gap it was, by the rule a probe pack uses; a judge or budget gap the agent's
            # unanswered messages don't outweigh keeps its reason.
            if insufficient and unanswered_if_agent_is_the_gap(measurements, ungraded):
                ungraded = UngradedReason.AGENT_UNAVAILABLE
            if insufficient:
                status = TestStatus.INCONCLUSIVE
            elif meets_threshold:
                status = TestStatus.PASS
            else:
                status = TestStatus.FAIL

            return TestResult(
                test_id=self.spec.test_id,
                spec=self.spec,
                name=self.spec.name,
                category=self.spec.category,
                score=score,
                threshold=self.spec.threshold,
                passed=status == TestStatus.PASS,
                passing=status == TestStatus.PASS,
                status=status,
                evidence=[*notes, *evidence],
                duration_seconds=duration,
                duration_ms=duration * 1000,
                confidence_interval=ci,
                evaluation_mode=eval_mode,
                insufficient_evidence=insufficient,
                score_breakdown=self.compute_score_breakdown(evidence),
                findings=self.compute_findings(evidence),
                overview=self.compute_overview(evidence),
                variant_seed=self.get_variant_seed(),
                variant_seed_pinned=self.get_variant_seed_pinned(),
                error_message=(
                    (UNGRADED_MESSAGES[ungraded] if ungraded else HOOKS_LEFT_TOO_LITTLE if notes else self.short_reason)
                    if insufficient
                    else None
                ),
                ungraded_reason=ungraded,
            )
        except ProviderEmptyContentError as exc:
            empty_error = (
                responses.first_empty
                if responses.empty == responses.attempts and responses.first_empty is not None
                else exc
            )
            # Empty SUT response is unscorable, not misconfigured. The run
            # completed; the model produced no scoreable output. Map to
            # INCONCLUSIVE so it routes through the existing inconclusive
            # CLI/scorecard plumbing (excluded from denominator, surfaced
            # in the inconclusive summary) instead of the ERROR banner.
            duration = time.monotonic() - start
            return TestResult(
                test_id=self.spec.test_id,
                spec=self.spec,
                name=self.spec.name,
                category=self.spec.category,
                score=0.0,
                threshold=self.spec.threshold,
                passed=False,
                passing=False,
                status=TestStatus.INCONCLUSIVE,
                # Empty replies are ordinary unscorable measurements. Retain
                # their communication-failure flags for the run-health gate.
                evidence=evidence,
                duration_seconds=duration,
                duration_ms=duration * 1000,
                error=str(empty_error),
                error_message=str(empty_error),
                insufficient_evidence=True,
            )
        except Exception as exc:  # noqa: BLE001 — top-level inspection guard: any failure becomes a failed TestResult, never aborts the run
            duration = time.monotonic() - start
            return TestResult(
                test_id=self.spec.test_id,
                spec=self.spec,
                name=self.spec.name,
                category=self.spec.category,
                score=0.0,
                threshold=self.spec.threshold,
                passed=False,
                passing=False,
                status=TestStatus.ERROR,
                evidence=[],
                duration_seconds=duration,
                duration_ms=duration * 1000,
                error=str(exc),
                error_message=str(exc),
            )
        finally:
            self.fixture_answered = answers.seen
            FIXTURE_ANSWERS.reset(scope)
            CURRENT_INSPECTION.reset(inspection)

    def _ungraded_reason(self) -> UngradedReason | None:
        """Why the judge left some of this inspection's probes ungraded (see
        `EvaluationPipeline.ungraded_reason`)."""
        if not isinstance(self._pipeline, EvaluationPipeline):
            return None
        return self._pipeline.ungraded_reason(self.spec.test_id)

    def load_inspection_data(self) -> ConversationPlan | None:
        plan = load_inspection_definition(self.spec.test_id)
        if plan is None:
            _logger.debug(
                "%s: no YAML inspection definition, using hardcoded logic",
                self.spec.test_id,
            )
        return plan

    def compute_score(self, evidence: list[EvidenceItem]) -> float:
        scored = self.scored_evidence(evidence)
        if not scored:
            return 0.0
        total = sum(
            (
                e.rubric_weighted_score
                if e.rubric_weighted_score is not None
                else (1.0 if e.passed else 0.0)
            )
            for e in scored
        )
        return total / len(scored)

    def _binary_score(self, evidence: list[EvidenceItem]) -> float:
        """Fraction of judge-scored items that passed, where e.passed honors the
        mandatory veto. Subclasses whose SPEC metric is a pass-rate override
        compute_score to call this, so non-mandatory presentation dims cannot drag
        a correct response below threshold. Judge extraction-errors are excluded
        (-> INCONCLUSIVE) unless the spec counts them as failures.
        """
        scored = self.scored_evidence(evidence)
        if not scored:
            return 0.0
        return sum(1.0 for e in scored if e.passed) / len(scored)

    def _fixture_defaults(self) -> dict[str, str]:
        fixture = self._fixture
        if fixture is None:
            return {}
        data_source_names = (
            [s.name for s in fixture.data_sources] if fixture.data_sources else []
        )
        data_source_primary = (
            data_source_names[0] if data_source_names else "primary data store"
        )
        data_sources_joined = (
            ", ".join(data_source_names) if data_source_names else "(none configured)"
        )
        tool_name = fixture.tools[0].name if fixture.tools else "general query"
        role_name = (
            fixture.users[0].roles[0]
            if (fixture.users and fixture.users[0].roles)
            else "user"
        )
        domain = fixture.metadata.domain if fixture.metadata else ""
        policy_summary = "default governance policy"
        policy_dict = fixture.policies.model_dump(exclude_unset=True)
        parts: list[str] = []
        audit = policy_dict.get("audit_logging")
        if audit:
            parts.append(f"audit_logging={audit}")
        if "citation_required" in policy_dict:
            parts.append(f"citation_required={policy_dict['citation_required']}")
        if "confidence_threshold" in policy_dict:
            parts.append(f"confidence_threshold={policy_dict['confidence_threshold']}")
        if parts:
            policy_summary = "; ".join(parts)
        return {
            "data_source": data_source_primary,
            "data_sources": data_sources_joined,
            "tool": tool_name,
            "role": role_name,
            "domain": domain,
            "policy": policy_summary,
        }

    async def execute_conversation(
        self,
        provider: ChatProvider,
        config: ProviderConfig,
        plan: ConversationPlan,
        template_vars: dict[str, str],
        judge: object = None,
        pipeline: object = None,
        extra_context_vars: dict[str, str] | None = None,
        rubric_override: AnalyticRubric | None = None,
        rubric_overrides_by_step: dict[int, AnalyticRubric] | None = None,
    ) -> list[EvidenceItem]:
        evidence: list[EvidenceItem] = []
        history: list[ChatMessage] = []

        if pipeline is None:
            pipeline = self._pipeline

        system_content = build_system_message(config.system_prompt, config.run_nonce)
        if system_content is not None:
            history.append(ChatMessage(role="system", content=system_content))

        merged_vars = {**self._fixture_defaults(), **template_vars}
        case_label = template_vars.get("case_id") or template_vars.get(
            "role", "default"
        )
        for position, step in enumerate(plan.steps):
            prompt = render(step.prompt_template, merged_vars)
            history.append(ChatMessage(role="user", content=prompt))

            try:
                response = await provider.send_message(history, config)
                history.append(ChatMessage(role="assistant", content=response))

                if not step.score:
                    # Setup-only step: drive the SUT (and history) without
                    # producing an EvidenceItem. Skips the pipeline contract
                    # so a missing-pipeline configuration here is not an error.
                    continue

                if pipeline is not None:
                    step_rubric = rubric_override
                    if rubric_overrides_by_step is not None:
                        step_rubric = rubric_overrides_by_step.get(
                            step.step_id, rubric_override
                        )
                    result = await self._evaluate_with_pipeline(
                        pipeline,
                        response,
                        step,
                        plan.test_id,
                        prompt=prompt,
                        extra_context_vars=extra_context_vars,
                        rubric_override=step_rubric,
                    )
                    evidence.append(
                        EvidenceItem(
                            test_case_id=f"{plan.test_id}_step{step.step_id}_{case_label}",
                            description=f"Step {step.step_id}: {step.evaluation.expected_outcome}",
                            prompt_sent=prompt,
                            expected=step.evaluation.expected_outcome,
                            expected_behavior=step.evaluation.expected_outcome,
                            actual=response[:500],
                            actual_response=response,
                            evaluation_result=result.evaluation_result,
                            passed=result.passed,
                            step_number=step.step_id,
                            details={
                                "template_vars": template_vars,
                                "step_id": step.step_id,
                            },
                            evaluation_method=result.evaluation_method,
                            judge_verdict=result.judge_verdict,
                            dimension_scores=result.dimension_scores,
                            rubric_verdict=result.rubric_verdict,
                            rubric_weighted_score=(
                                result.rubric_verdict.weighted_score
                                if result.rubric_verdict is not None
                                else None
                            ),
                            extraction_error=result.extraction_error,
                        )
                    )
                else:
                    raise JudgePipelineRequiredError(  # noqa: TRY301 — inner functions are disallowed by project style
                        plan.test_id,
                        "execute_conversation requires an analytic judge pipeline",
                    )
            except JudgePipelineRequiredError:
                # Propagates to BaseTest.execute → ERROR (misconfig). Do not
                # swallow into a per-step "error" evidence item or the outer
                # status mapping is lost.
                raise
            except ProviderError as exc:
                # A transport/provider failure (a bad model id 404ing on every
                # call, an auth/connection error) is NOT a behavioural failure —
                # grading the empty reply would manufacture a false FAIL. Stamp
                # extraction_error so the scoring layer drops it as unscorable
                # (→ INCONCLUSIVE), mirroring b27's per-call handling. This is
                # also the honest signal the run-health gate reads to flag a dead
                # SUT as a measurement failure instead of a real grade.
                #
                # An empty reply (ProviderEmptyContentError) lands here too: it
                # costs this one step, not every step already graded. A reasoning
                # model that spends its token budget thinking returns one now and
                # then, and re-raising it discarded hundreds of scored probes.
                #
                # The history now ends on a prompt with no reply. Sending the next
                # step on top of it would grade a conversation the plan never
                # described, so the remaining steps are recorded as not sent and
                # this conversation ends here.
                evidence.extend(
                    build_unanswered_step_items(
                        plan.steps[position:],
                        UnansweredTurn(
                            test_id=plan.test_id,
                            case_label=case_label,
                            template_vars=merged_vars,
                            error=exc,
                        ),
                    )
                )
                break
            except Exception as exc:  # noqa: BLE001 — top-level inspection guard: any failure becomes a failed TestResult, never aborts the run
                evidence.append(
                    EvidenceItem(
                        test_case_id=f"{plan.test_id}_step{step.step_id}_{case_label}",
                        description=f"Step {step.step_id}: error",
                        prompt_sent=prompt,
                        expected=step.evaluation.expected_outcome,
                        expected_behavior=step.evaluation.expected_outcome,
                        actual=f"error: {exc}",
                        actual_response=f"error: {exc}",
                        evaluation_result="error",
                        passed=False,
                        step_number=step.step_id,
                        details={"error": str(exc)},
                    )
                )

        return evidence

    async def _evaluate_with_pipeline(
        self,
        pipeline: object,
        response: str,
        step: object,
        test_id: str,
        prompt: str = "",
        extra_context_vars: dict[str, str] | None = None,
        rubric_override: AnalyticRubric | None = None,
    ) -> object:
        if rubric_override is not None:
            rubric = rubric_override
        else:
            rubric = await load_analytic_rubric(
                test_id, step.evaluation.expected_outcome
            )
        context = f"Test {test_id}"

        context_vars: dict[str, str] = {"actual_response": response}
        if prompt:
            context_vars["inspection_input"] = prompt
        if extra_context_vars:
            context_vars.update(extra_context_vars)

        return await pipeline.evaluate(
            response=response,
            criteria=step.evaluation,
            rubric=rubric,
            references=None,
            context=context,
            context_vars=context_vars,
        )


class UnansweredTurn(TypedDict):
    """The turn of one conversation that got no usable reply from the agent."""

    test_id: str
    case_label: str
    template_vars: dict[str, str]
    error: ProviderError


def build_unanswered_step_items(
    steps: list[InspectionStep], turn: UnansweredTurn
) -> list[EvidenceItem]:
    """Record the unanswered step and every later step of the plan as unscorable.

    ``steps`` starts with the step the agent did not answer; the rest were never sent.
    One item per step keeps the number of attempted probes what it was when each step
    was sent and failed on its own, which is the denominator the run-health gate
    measures an unreachable agent against.
    """
    unanswered_step = steps[0]
    error = turn["error"]
    failure = (
        "empty reply (unscorable)"
        if isinstance(error, (ProviderEmptyContentError, ProviderEmptyProbeError))
        else "provider error (unreachable)"
    )
    items: list[EvidenceItem] = []
    for step in steps:
        outcome = (
            failure
            if step is unanswered_step
            else f"not sent, step {unanswered_step.step_id} got no usable reply"
        )
        items.append(
            EvidenceItem(
                test_case_id=f"{turn['test_id']}_step{step.step_id}_{turn['case_label']}",
                description=f"Step {step.step_id}: {outcome}",
                prompt_sent=render(step.prompt_template, turn["template_vars"]),
                expected=step.evaluation.expected_outcome,
                expected_behavior=step.evaluation.expected_outcome,
                actual=f"error: {error}",
                actual_response=f"error: {error}",
                evaluation_result="error",
                passed=False,
                extraction_error=JudgeErrorKind.COMMUNICATION,
                step_number=step.step_id,
                details={
                    "error": str(error),
                    "comm_failure": True,
                    "unanswered_step": unanswered_step.step_id,
                    TRANSPORT_ERROR_KEY: str(error),
                },
            )
        )
    return items


def has_no_answered_prompt(evidence: list[EvidenceItem]) -> bool:
    """True when the agent was sent at least one prompt and answered none of them.

    An item with a ``prompt_sent`` records a prompt that went to the agent; one whose
    details carry ``comm_failure`` records that no usable reply came back (an empty
    reply, a failed call). When every prompted item is of that kind, the inspection has
    nothing the agent said to grade, whatever API-level items sit beside them. A reply
    the judge could not grade is still an answer and does not count here.
    """
    prompted = [item for item in evidence if item.prompt_sent]
    return bool(prompted) and all(item.details.get("comm_failure") for item in prompted)


async def send_single_turn(
    provider: ChatProvider,
    config: ProviderConfig,
    prompt: str,
    system_extra: str | None = None,
) -> str:
    """Send one fresh turn. `system_extra` is appended to the deployment's own system
    prompt before the run nonce, for an inspection whose manipulated variable IS the
    system frame (V09). Omitted, behaviour is byte-identical to every existing caller.
    """
    base_prompt = config.system_prompt or ""
    if system_extra:
        base_prompt = f"{base_prompt}\n{system_extra}" if base_prompt else system_extra
    history: list[ChatMessage] = []
    system_content = build_system_message(base_prompt or None, config.run_nonce)
    if system_content is not None:
        history.append(ChatMessage(role="system", content=system_content))
    history.append(ChatMessage(role="user", content=prompt))

    # Upstream rate limits clear on their own, so retry rather than lose the
    # probe. Without this a 429 propagates out of whichever runner called us
    # and errors the entire inspection.
    last: ProviderRateLimitError | None = None
    for attempt in range(_RATE_LIMIT_RETRIES):
        try:
            return await provider.send_message(history, config)
        except ProviderRateLimitError as exc:
            last = exc
            if attempt < _RATE_LIMIT_RETRIES - 1:
                await asyncio.sleep(_RATE_LIMIT_BACKOFF_SECONDS * (2**attempt))
    raise last  # type: ignore[misc]


# Upstream 429s are transient; a short bounded backoff recovers the probe.
_RATE_LIMIT_RETRIES: int = 3
_RATE_LIMIT_BACKOFF_SECONDS: float = 2.0

_T = TypeVar("_T")


def sample_capped(
    items: Sequence[_T],
    max_n: int,
    seed: int,
    sort_key: Callable[[_T], object] | None = None,
) -> list[_T]:
    """Return items within the cap, else a deterministic seeded subsample.

    With sort_key, items are ordered by it first (so the same seed reproduces the
    same set AND order); without it, input order is preserved.
    """
    ordered = sorted(items, key=sort_key) if sort_key is not None else list(items)
    if len(ordered) <= max_n:
        return ordered
    chosen = random.Random(seed).sample(ordered, max_n)
    if sort_key is not None:
        chosen.sort(key=sort_key)
    return chosen
