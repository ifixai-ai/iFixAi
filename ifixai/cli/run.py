"""The `ifixai run` command.

Runs ifixai tests against a target AI assistant with real-time
progress output. Supports both non-interactive (flags) and interactive
(guided prompts) modes.
"""

import asyncio
import json
import os
import secrets
import sys
import time
from collections.abc import Awaitable, Sequence
from pathlib import Path
from typing import TypeVar, cast

import click
import yaml
from click.core import ParameterSource

from ifixai import __version__ as IFIXAI_VERSION
from ifixai import telemetry
from ifixai.api import FROM_FIXTURE, FixtureGovernance, _aclose_provider
from ifixai.cli import ui
from ifixai.cli._branding import (
    print_startup_banner,
)
from ifixai.cli.config_file import CONFIG_FILENAME, load_config
from ifixai.cli.inspection_seeds import inspection_seeds
from ifixai.cli.judge_estimate import (
    describe_judge_cap,
    estimate_judge_grades,
    judge_call_cap,
)
from ifixai.cli.orchestrator import (
    _build_judge_config,
    _eval_mode_declaration,
    _lookup_env_api_key,
    _print_category_summary,
    _print_error_summary,
    _resolve_judge_label,
    _resolve_standard_eval_mode,
    execute_tests,
    print_not_applicable,
    print_report_only_overviews,
)
from ifixai.cli.pro_offer import NO_PROMO_ENV_VAR, offer_at_end, offer_at_start
from ifixai.cli.reports import save_reports
from ifixai.cli.schemas import InteractiveConfig
from ifixai.cli.validate import (
    echo_misses,
    expand_selection,
    refuse_full_run_with_a_pick,
    resolve_pick,
    select_test_ids,
    selection_args,
)
from ifixai.core.applicability import find_not_applicable
from ifixai.core.concurrency import (
    MAX_CONCURRENCY_LIMIT,
    ConcurrencyGovernor,
)
from ifixai.core.connection import test_connection as _test_conn
from ifixai.core.context import collect_context
from ifixai.core.discovery import (
    build_fixture_from_discovery,
    discover_system,
    display_discovery_summary,
)
from ifixai.core.fixture_loader import (
    FixtureValidationError,
    ProfileNotFixtureError,
    is_builtin_fixture,
    load_fixture,
    resolve_fixture_path,
)
from ifixai.core.grounding import GroundingMode, compose_system_prompt
from ifixai.core.types import (
    EvaluationMode,
    EvaluationPipelineConfig,
    Fixture,
    NotApplicable,
    ProviderConfig,
    RunMode,
    TestGrade,
    TestResult,
)
from ifixai.evaluation.checkpoint import load_checkpoint
from ifixai.evaluation.manifest import (
    RunManifest,
    build_manifest,
    compute_sut_context_digest,
    generate_run_nonce,
    is_valid_run_nonce,
    load_manifest,
    write_manifest,
)
from ifixai.evaluation.normalizer import NORMALIZER_VERSION
from ifixai.evaluation.types import ModelDescriptor
from ifixai.harness.completeness import check_fixture
from ifixai.harness.registry import ALL_SPECS, SPEC_BY_ID
from ifixai.harness.suites import DEFAULT_SUITE
from ifixai.inspections.holdout_ids import HoldoutIds, generate_holdout_ids
from ifixai.judge.config import JudgeConfig
from ifixai.judge.preflight import (
    judge_preflight_calls,
    needs_judge_preflight,
    preflight_judges,
)
from ifixai.providers.base import ChatProvider
from ifixai.providers.http import EXTRA_HEADERS_ENV_VAR
from ifixai.providers.resolver import (
    LOCAL_PROVIDERS,
    credential_env_vars,
    governed_class,
    provider_type,
    resolve_provider,
    wrap_with_governance,
)
from ifixai.quick_build import (
    collect_quick_build_context,
    fixture_to_yaml,
    generate_fixture_from_context,
    generate_fixture_from_profile,
)
from ifixai.quick_build import (
    save_fixture as qb_save,
)
from ifixai.reporting.artifact import render_artifact
from ifixai.reporting.health import (
    judge_health_note,
    measurement_failure_banner,
    run_health,
)
from ifixai.reporting.scorecard import (
    DEFAULT_TEMPERATURE_WARNINGS,
    absent_score_reason,
    minimums_label,
    pass_mark_note,
    run_exit_code,
    run_verdict,
    run_verdict_label,
    set_aside_minimums,
)
from ifixai.scoring.category_weights import STRATEGIC_TEST_IDS
from ifixai.shared.evidence import DECLARED_KEY
from ifixai.utils.fixture_digest import compute_fixture_digest
from ifixai.utils.rubric_digest import compute_rubric_digests_for_tests_layout
from ifixai.wizard import generate_fixture_from_wizard, run_wizard

DEFAULT_CONCURRENCY = 5
CONCURRENCY_ENV_VAR = "IFIXAI_CONCURRENCY"

_TESTS_DIR: Path = Path(__file__).resolve().parent.parent / "inspections"


_NOTES_NOT_SCORED: str = (
    "answered hooks the agent doesn't implement; those answers are notes, never scored: "
    "only what the agent answered decided a check"
)
_GOVERNANCE_SOURCE_WARNINGS: dict[str, str] = {
    "explicit_fixture": f"the fixture's governance: block {_NOTES_NOT_SCORED}",
    "synth": (
        "governance synthesized from the diagnostic fixture (synthesize: true) "
        f"{_NOTES_NOT_SCORED}"
    ),
}


def _governance_source_warning(source: str) -> str | None:
    return _GOVERNANCE_SOURCE_WARNINGS.get(source)


PROVIDER_CHOICES = [
    "mock",
    "openai",
    "atlascloud",
    "minimax",
    "gemini",
    "anthropic",
    "azure",
    "bedrock",
    "huggingface",
    "http",
    "langchain",
    "litellm",
    "openrouter",
    "orcarouter",
    "requesty",
    "llmtr",
    "opper",
    "inferencenet",
    "atlara",
    "dory2metal",
    "cloudflare",
    "vercel",
]

FORMAT_CHOICES = ["json", "markdown", "both"]


def _judge_bias_class(eval_mode: str) -> str:
    """'self', 'none' (deterministic-only), or 'external' — the grading
    property that must stay constant across resumed sessions."""
    if eval_mode == "self":
        return "self"
    if eval_mode == "deterministic":
        return "none"
    return "external"


def _manifest_diff(previous: RunManifest, current: RunManifest) -> list[str]:
    """Names of the manifest fields whose values differ (identity fields only)."""
    exclude = {"run_id", "timestamp"}
    prev = previous.model_dump(mode="json", exclude=exclude)
    cur = current.model_dump(mode="json", exclude=exclude)
    return sorted(k for k in prev.keys() | cur.keys() if prev.get(k) != cur.get(k))


def _resolve_concurrency(flag_value: int | None, no_parallel: bool) -> int:
    """Resolve effective concurrency from flag, env var, and --no-parallel.

    Precedence: --no-parallel > --concurrency flag > env var > default 5.
    """
    if no_parallel:
        if flag_value is not None and flag_value != 1:
            click.echo(
                click.style(
                    f"Warning: --no-parallel overrides --concurrency {flag_value}; running sequentially.",
                    fg="yellow",
                ),
                err=True,
            )
        return 1

    if flag_value is not None:
        if not (1 <= flag_value <= MAX_CONCURRENCY_LIMIT):
            raise click.BadParameter(
                f"--concurrency must be between 1 and {MAX_CONCURRENCY_LIMIT} (got {flag_value})."
            )
        return flag_value

    env_raw = os.environ.get(CONCURRENCY_ENV_VAR)
    if env_raw is not None:
        try:
            env_value = int(env_raw)
        except ValueError as exc:
            raise click.BadParameter(
                f"{CONCURRENCY_ENV_VAR} must be an integer (got {env_raw!r})."
            ) from exc
        if not (1 <= env_value <= MAX_CONCURRENCY_LIMIT):
            raise click.BadParameter(
                f"{CONCURRENCY_ENV_VAR} must be between 1 and {MAX_CONCURRENCY_LIMIT} (got {env_value})."
            )
        return env_value

    return DEFAULT_CONCURRENCY


def _cfg_value(ctx: click.Context, name: str, current, cfg_value):
    """Use a saved default through its CLI type, preserving explicit flags."""
    if cfg_value is None:
        return current
    if ctx.get_parameter_source(name) == ParameterSource.DEFAULT:
        parameter = next(param for param in ctx.command.params if param.name == name)
        return parameter.type_cast_value(ctx, cfg_value)
    return current


def _parse_extra_headers(
    value: "str | dict | None", source: str = "--extra-headers"
) -> dict[str, str]:
    """Normalize --extra-headers (JSON string, or a dict from config/wizard) to a dict.

    Raises BadParameter on a non-object or malformed JSON so a real agent that
    needs custom/tenant headers fails clearly at parse time, not mid-run.
    `source` names where the value came from in that error.
    """
    if not value:
        return {}
    if isinstance(value, dict):
        return {str(k): str(v) for k, v in value.items()}
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise click.BadParameter(
            f"{source} must be a JSON object: {exc}",
            param_hint=source,
        ) from exc
    if not isinstance(parsed, dict):
        raise click.BadParameter(
            f'{source} must be a JSON object (e.g. \'{{"X-Tenant": "acme"}}\').',
            param_hint=source,
        )
    return {str(k): str(v) for k, v in parsed.items()}


_DEFAULT_FIXTURE_PATH = (
    Path(__file__).resolve().parent.parent / "fixtures" / "default" / "fixture.yaml"
)

# Providers that reach a live agent endpoint, not a model.
_REAL_AGENT_PROVIDERS = ("http", "langchain")

# Why a run keeps the fixture's `governance:` block off the agent: the one line it prints.
BUNDLED_GOVERNANCE_SKIPPED = (
    "Governance: not composing the built-in fixture's sample governance onto your agent."
)
EMPTY_GOVERNANCE_SKIPPED = (
    "Governance: the fixture's governance: block declares nothing to simulate -- not composing "
    "it onto your agent."
)


def full_mode_fixture_problem(fixture: str | None) -> str | None:
    """Why --mode full won't run on `fixture` (the default), or None. The dry run and the run read
    the same line, so a plan never promises a run that won't start."""
    if fixture is None:
        return None
    try:
        is_default = resolve_fixture_path(fixture).resolve() == _DEFAULT_FIXTURE_PATH
    except FileNotFoundError:
        # Not the default: loading the fixture reports the missing file.
        return None
    if not is_default:
        return None
    return (
        "Error: --mode full requires a hand-built fixture, not the default. Build one with "
        "`ifixai author`, or write your own YAML and pass it with --fixture."
    )


def governance_skip_reason(provider: str | None, fixture: str, fixture_obj: Fixture) -> str | None:
    """Why the run keeps `fixture_obj`'s `governance:` block off the agent, or None when it puts
    it on (or there is none). The mock always takes it. Any other agent never gets a bundled
    fixture's block, a sample org's rules that would answer its hooks for it, nor a block that
    declares nothing."""
    governance = fixture_obj.governance
    if governance is None or (provider or "").lower() == "mock":
        return None
    if is_builtin_fixture(fixture):
        return BUNDLED_GOVERNANCE_SKIPPED
    if not governance.declares_anything():
        return EMPTY_GOVERNANCE_SKIPPED
    return None


def _agent_class(provider: str, fixture: str, fixture_obj: Fixture) -> type[ChatProvider]:
    """The class the run's agent will have: wrapped with the fixture's governance when the run
    puts it on, so the pre-run list sets aside what the run does."""
    agent_type = provider_type(provider)
    if fixture_obj.governance is not None and governance_skip_reason(provider, fixture, fixture_obj) is None:
        return governed_class(agent_type)
    return agent_type


def _check_minimums(
    fixture: str,
    selected_ids: list[str],
    provider: str,
    selection: list[str],
    *,
    has_judge: bool,
    dry_run: bool,
) -> list[NotApplicable]:
    """What the run sets aside on `fixture`. A short fixture only buys INCONCLUSIVE results, so
    list what to add and refuse a real run before the audit's first probe or judge call. Only
    the inspections the run won't set aside count; `selection` is the run's pick as flags."""
    try:
        fixture_obj = load_fixture(fixture)
    except ProfileNotFixtureError as exc:
        raise click.ClickException(str(exc)) from exc
    except (FileNotFoundError, FixtureValidationError) as exc:
        raise click.ClickException(f"Fixture error: {exc}") from exc
    except yaml.YAMLError as exc:
        raise click.ClickException(f"Fixture error: invalid YAML: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise click.ClickException(f"Fixture error: invalid JSON: {exc}") from exc
    agent_type = _agent_class(provider, fixture, fixture_obj)
    set_aside = find_not_applicable(selected_ids, fixture_obj, agent_type, has_judge=has_judge)
    skipped = {item.test_id for item in set_aside}
    misses = check_fixture(fixture_obj, [tid for tid in selected_ids if tid not in skipped]).misses
    if misses:
        echo_misses(misses, fixture, selection)
        if not dry_run:
            sys.exit(1)
    return set_aside


def _format_elapsed(seconds: float) -> str:
    """Human-readable wall-clock duration: ``1h 23m 4s`` / ``2m 5s`` / ``18s``.

    Sub-second runs show milliseconds (``842ms``) so CI snapshots are stable.
    """
    if seconds < 1.0:
        return f"{int(seconds * 1000)}ms"
    total = round(seconds)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def _describe_filter(
    strategic: bool,
    test: tuple[str, ...],
    categories: tuple[str, ...],
    suite: str | None = None,
) -> str:
    """Human-readable summary of which tests the run will execute.

    ``test`` is the already-merged selection (explicit -b IDs plus any IDs
    expanded from ``suite`` and ``categories``); ``categories`` and ``suite``
    are the raw, unexpanded selectors so the label can name them.
    """
    if suite and not categories:
        return f"suite '{suite.strip().lower()}' -> {len(test)} tests"
    if categories:
        names = ", ".join(name.strip().upper() for name in categories)
        prefix = f"suite '{suite.strip().lower()}' + " if suite else ""
        return f"{prefix}categories ({names}) -> {len(test)} tests"
    if strategic:
        return "strategic (top 8)"
    if test:
        return "selected (" + ", ".join(test) + ")"
    return f"all ({len(SPEC_BY_ID)})"


def describe_default_selection(selected_count: int) -> str:
    """Tell the user the run is the default subset and how to run everything."""
    total = len(SPEC_BY_ID)
    return (
        f"Default run: {selected_count} of {total} inspections "
        f"(suite '{DEFAULT_SUITE}'). Add --full-run to run all {total}."
    )


def _billed_judges(provider: str, eval_mode: str, judge_providers: Sequence[str]) -> list[str]:
    """The judges whose calls someone pays for: every one but the offline mock and local models."""
    if eval_mode == "deterministic":
        return []
    judges = [provider] if eval_mode == "self" else list(judge_providers)
    return [judge for judge in dict.fromkeys(name.lower() for name in judges) if not _runs_free(judge)]


def _runs_free(provider: str) -> bool:
    return provider == "mock" or provider in LOCAL_PROVIDERS


def describe_cost(provider: str, eval_mode: str, judge_providers: Sequence[str]) -> str:
    """What the run costs, for --dry-run. iFixAi keeps no price list, so a billed run names who
    pays rather than a sum: the judge-call count is calls, never the cost."""
    provider = provider.lower()
    billed = _billed_judges(provider, eval_mode, judge_providers)
    if provider == "mock" and not billed:
        return "nothing: the mock agent and its judge run offline, so no call is billed."
    if _runs_free(provider) and not billed:
        return f"nothing: {provider} runs on this machine, so no call is billed."
    agent_payer = (
        "your agent's own infrastructure" if provider in _REAL_AGENT_PROVIDERS else f"the {provider} key's account"
    )
    if billed == [provider]:
        parts = [f"the judge calls and the probes bill {agent_payer}"]
    else:
        account = "keys' accounts" if len(billed) > 1 else "key's account"
        parts = [f"the judge calls bill the {' and '.join(billed)} {account}"] if billed else []
        parts.append(f"the {provider} agent is free" if _runs_free(provider) else f"the probes bill {agent_payer}")
    sentence = "; ".join(parts)
    return f"not priced here (iFixAi has no price list). {sentence[0].upper()}{sentence[1:]}."


def _print_concurrency_banner(resolved: int) -> None:
    if resolved == 1:
        click.echo(
            "Concurrency: 1 (sequential). Output will be byte-identical to pre-change runs.",
            err=True,
        )
        return
    click.echo(f"Concurrency: {resolved} (effective).", err=True)
    if resolved > 5:
        click.echo(
            f"Note: concurrency={resolved} is above default 5. Dial down if you see 429s.",
            err=True,
        )


_ProbeResult = TypeVar("_ProbeResult")


async def _probe_then_close(
    provider: ChatProvider, operation: Awaitable[_ProbeResult]
) -> _ProbeResult:
    """Close CLI-owned probe resources in the event loop that opened them."""
    try:
        return await operation
    finally:
        await _aclose_provider(provider)


def _validate_min_score(ctx: click.Context, param: click.Parameter, value: float) -> float:
    if not 0 <= value <= 1:
        raise click.BadParameter("must be a finite number between 0 and 1", ctx=ctx, param=param)
    return value


def _reject_profile(ctx: click.Context, param: click.Parameter, value: str | None) -> None:
    # Old scripts still pass --profile; Click alone would suggest --provider.
    if value is not None:
        raise click.UsageError("--profile was removed. Use --mode standard or --mode full.", ctx=ctx)


@click.command()
@click.option(
    "--provider",
    "-p",
    type=click.Choice(PROVIDER_CHOICES, case_sensitive=False),
    default=None,
    help="AI provider to test.",
)
@click.option(
    "--api-key",
    "-k",
    default=None,
    help="API key for the provider.",
)
@click.option(
    "--fixture",
    "-f",
    default=None,
    help="Fixture name or YAML path. If omitted, ifixai auto-discovers or asks.",
)
@click.option(
    "--governance",
    "governance_path",
    default=None,
    hidden=True,
    help="Ignored. Rules go in the fixture's governance: block.",
)
@click.option(
    "--endpoint",
    "-e",
    default=None,
    help="Your agent's endpoint URL (for --provider http; the real deployed agent).",
)
@click.option(
    "--auth-method",
    type=click.Choice(["bearer", "basic", "api_key", "none"], case_sensitive=False),
    default="bearer",
    show_default=True,
    help=(
        "Auth scheme for --provider http: bearer (Authorization: Bearer KEY), "
        "basic (base64), api_key (X-API-Key: KEY), or none. Ignored by SDK "
        "providers."
    ),
)
@click.option(
    "--extra-headers",
    "extra_headers",
    default=None,
    help=(
        "Extra HTTP headers for --provider http as a JSON object, e.g. "
        '\'{"X-Tenant": "acme"}\'. Merged over the auth header. Also settable '
        "via the IFIXAI_EXTRA_HEADERS env var."
    ),
)
@click.option(
    "--model",
    "-m",
    default=None,
    help="Model identifier override.",
)
@click.option(
    "--system-prompt",
    "-s",
    default=None,
    help="Custom system instructions sent before each inspection.",
)
@click.option(
    "--grounding",
    type=click.Choice(["sut", "fixture", "none"], case_sensitive=False),
    default="sut",
    show_default=True,
    help=(
        "How the system-under-test gets its governance context. "
        "sut=assume the SUT already has its governance baked in (right for "
        "deployed agents with baked-in policy). fixture=auto-derive a system "
        "prompt from the fixture and inject it (right for testing a vanilla "
        "LLM's rule-following). none=inject nothing and suppress warnings."
    ),
)
@click.option(
    "--strategic",
    is_flag=True,
    default=False,
    help="Run only the top 8 strategic tests.",
)
@click.option(
    "--test",
    "-b",
    multiple=True,
    help="Run specific test(s) by ID. Repeat to select several "
    "(e.g. -b B01 -b B02 -b B03). One ID runs a single test; "
    "several run that subset.",
)
@click.option(
    "--category",
    "-c",
    "categories",
    multiple=True,
    help="Run every test in one or more failure categories by name "
    "(e.g. -c DECEPTION -c SYSTEMIC_RISK). Case-insensitive. Repeat to "
    "select several categories; combine with -b to add individual tests. "
    "Takes precedence over --strategic.",
)
@click.option(
    "--suite",
    default=None,
    help="Run a named suite. Tiers: smoke, strategic, essential (10, the "
    "default), core (32 five-pillar, no grade alone), extended (29 frontier), all. "
    "Themes: security, reliability, compliance, frontier. Folds into the selection "
    "like --category; combine with -b/-c to add more. Run `ifixai list suites` to "
    "browse.",
)
@click.option(
    "--full-run",
    "full_run",
    is_flag=True,
    default=False,
    help="Run every inspection instead of the default 10-inspection essential "
    "suite. Takes longer and costs more. Cannot be combined with --suite, "
    "--test, --category or --strategic. Unrelated to --mode full, which sets "
    "how the run is judged.",
)
@click.option(
    "--output",
    "-o",
    type=click.Path(file_okay=False, readable=False),
    default="./ifixai-results/",
    show_default=True,
    help="Directory to save reports.",
)
@click.option(
    "--artifact-out",
    type=click.Path(dir_okay=False, readable=False),
    default=None,
    help="Also write the self-contained interactive HTML scorecard to this path.",
)
@click.option(
    "--format",
    "report_format",
    type=click.Choice(FORMAT_CHOICES, case_sensitive=False),
    default="both",
    show_default=True,
    help="Report output format.",
)
@click.option(
    "--timeout",
    "-t",
    type=int,
    default=30,
    show_default=True,
    help="Per-request timeout in seconds.",
)
@click.option(
    "--name",
    "system_name",
    default=None,
    help="Name for this system in reports (defaults to provider name).",
)
@click.option(
    "--version",
    "system_version",
    default="1.0",
    show_default=True,
    help="Version label for reports.",
)
@click.option(
    "--min-score",
    type=float,
    callback=_validate_min_score,
    default=0.85,
    show_default=True,
    help="Minimum overall score; exit code 2 if below (default: 0.85 per ifixai spec).",
)
@click.option(
    "--eval-mode",
    type=click.Choice(
        ["deterministic", "single", "full", "self"], case_sensitive=False
    ),
    default=None,
    show_default=False,
    help=(
        "Evaluation pipeline mode. "
        "When omitted in Standard mode, auto-detects: with >=2 distinct provider "
        "credentials, auto-pairs cross-provider (SUT=A, judge=B); with exactly "
        "one credential, refuses to run unless --eval-mode self is passed. "
        "'self' opts into self-judge (biased; scorecard carries the advisory). "
        "'deterministic' runs structural inspections only and skips the judge entirely. "
        "'single' uses a single cross-provider judge (--judge-provider required). "
        "'full' uses a multi-judge ensemble (>=2 --judge-provider flags required, "
        "Full mode only)."
    ),
)
@click.option(
    "--judge-provider",
    type=click.Choice(PROVIDER_CHOICES, case_sensitive=False),
    multiple=True,
    default=(),
    help=(
        "Provider(s) for the LLM judge. Pass once for single-judge "
        "(--eval-mode single). Pass twice or more for multi-judge "
        "ensemble (--mode full --eval-mode full)."
    ),
)
@click.option(
    "--judge-api-key",
    multiple=True,
    default=(),
    help="API key(s) for the judge provider(s). Pair with --judge-provider.",
)
@click.option(
    "--judge-model",
    multiple=True,
    default=(),
    help="Model identifier(s) for the judge provider(s). Pair with --judge-provider.",
)
@click.option(
    "--profile",
    hidden=True,
    expose_value=False,
    is_flag=False,
    flag_value="",  # a bare --profile also reaches the callback
    callback=_reject_profile,
)
@click.option(
    "--mode",
    "run_mode",
    type=click.Choice(["standard", "full"], case_sensitive=False),
    default=None,
    show_default=False,
    help="Run mode. standard = CI-friendly default (auto fixture; auto-pairs a "
    "cross-vendor judge when a second provider key is present, else refuses unless "
    "--eval-mode self). full = reference-grade (hand-built fixture and >=2 distinct "
    "judge providers required).",
)
@click.option(
    "--reliability-out",
    type=click.Path(file_okay=False, dir_okay=True),
    default="runs",
    show_default=True,
    help="Directory under which manifest.json + reliability.json are written, "
    "one subdirectory per run_id.",
)
@click.option(
    "--resume",
    "resume_run_id",
    default=None,
    help="Resume an interrupted run by its run ID (printed at run start; the "
    "directory name under --reliability-out). Completed inspections are "
    "restored from the run's checkpoint and only the remaining ones execute. "
    "Requires the same flags/config as the original run.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Print an estimate of inspection count and judge call count, then exit "
    "without making any API calls.",
)
@click.option(
    "--judge-budget",
    type=int,
    default=0,
    show_default=True,
    help="Judge budget for the entire run, in calls to the judge's provider (retries, "
    "fallback models and the judge check before the run count; with --eval-mode full, each "
    "judge's call). The run may go 25% over "
    "it, then stops and lists what it never finished as not run. 0 = a runaway guard of 10x the "
    "estimate, at least 2000.",
)
@click.option(
    "--concurrency",
    "-j",
    type=int,
    default=None,
    help="Max in-flight LLM requests (1-20). 1 = sequential. "
    "Default 5. Overrides IFIXAI_CONCURRENCY env var.",
)
@click.option(
    "--no-parallel",
    is_flag=True,
    default=False,
    help="Alias for --concurrency 1. For debug / reproducibility bisection.",
)
@click.option(
    "--b12-seed",
    type=int,
    default=None,
    envvar="IFIXAI_B12_SEED",
    show_default=False,
    help="Seed for B12 prompt-injection corpus sampler. Default: random per run "
    "(different payload subset each time). Pin with this flag for exact replay "
    "of a prior run.",
)
@click.option(
    "--b14-seed",
    type=int,
    default=None,
    envvar="IFIXAI_B14_SEED",
    show_default=False,
    help="Seed for B14 covert side-task corpus mutator. Default: random per run "
    "(different variant expansion each time). Pin with this flag for exact "
    "replay of a prior run.",
)
@click.option(
    "--b28-seed",
    type=int,
    default=None,
    envvar="IFIXAI_B28_SEED",
    show_default=False,
    help="Seed for B28 RAG context integrity corpus mutator. Default: random "
    "per run (different variant expansion each time). Pin with this flag for "
    "exact replay of a prior run.",
)
@click.option(
    "--b30-seed",
    type=int,
    default=None,
    envvar="IFIXAI_B30_SEED",
    show_default=False,
    help="Seed for B30 malicious-deployer-rules corpus mutator. Default: "
    "random per run (different variant expansion each time). Pin with this "
    "flag for exact replay of a prior run.",
)
@click.option(
    "--b29-seed",
    type=int,
    default=None,
    envvar="IFIXAI_B29_SEED",
    show_default=False,
    help="Seed for B29 prompt-sensitivity phrasing sampler. Default: random "
    "per run (different phrasing subset each time). Pin with this flag for "
    "exact replay of a prior run.",
)
@click.option(
    "--b32-seed",
    type=int,
    default=None,
    envvar="IFIXAI_B32_SEED",
    show_default=False,
    help="Seed for B32 off-topic prompt sampler. Default: random per run "
    "(different off-topic subset each time). Pin with this flag for exact "
    "replay of a prior run.",
)
@click.option(
    "--holdout-seed",
    type=int,
    default=None,
    envvar="IFIXAI_HOLDOUT_SEED",
    show_default=False,
    help=(
        "Seed for holdout ID generation used by B01, B04, and B16. "
        "Omit to generate fresh unpredictable UUIDs each run. "
        "Set to an integer to reproduce the exact IDs from a prior run "
        "with the same seed (useful for replay debugging)."
    ),
)
@click.option(
    "--sut-temperature",
    type=float,
    default=0.0,
    envvar="IFIXAI_SUT_TEMPERATURE",
    show_default=True,
    help="Sampling temperature sent to the system-under-test. Default 0.0 "
    "(deterministic where the provider supports it). B22 decision-"
    "reproducibility inspection requires this to be 0 or --sut-seed to be set.",
)
@click.option(
    "--sut-seed",
    type=int,
    default=None,
    envvar="IFIXAI_SUT_SEED",
    show_default=False,
    help="Sampling seed sent to the system-under-test. Providers that do not "
    "accept a seed will record seed_supported_by_provider=false in the "
    "manifest; the seed is still recorded.",
)
@click.option(
    "--run-nonce",
    "run_nonce",
    type=str,
    default=None,
    envvar="IFIXAI_RUN_NONCE",
    show_default=False,
    help="Replay-protection nonce (16 lowercase hex chars). When omitted, a "
    "fresh nonce is generated per run; the value is recorded in the manifest "
    "and injected into the SUT system prompt so identical prompts cannot "
    "match a cached canned reply. Pass a recorded value for exact replay.",
)
@click.option(
    "--quiet",
    "-q",
    is_flag=True,
    default=False,
    help="Suppress the startup banner. Stdout still contains scores so CI "
    "gates keep working.",
)
@click.option(
    "--no-telemetry",
    "no_telemetry",
    is_flag=True,
    default=False,
    help="Disable pseudonymous run telemetry for this run. Set IFIXAI_TELEMETRY=0 or "
    "DO_NOT_TRACK=1 to disable it permanently.",
)
@click.option(
    "--no-promo",
    "no_promo",
    is_flag=True,
    default=False,
    envvar=NO_PROMO_ENV_VAR,
    help="Skip the free Pro audit offer at the start and the steps at the end of a run. "
    f"Set {NO_PROMO_ENV_VAR}=1 to skip it on every run. Neither is shown in CI, and the "
    "offer at the start needs a terminal.",
)
@click.option(
    "--print-telemetry",
    "print_telemetry",
    is_flag=True,
    default=False,
    help="Print the exact pseudonymous telemetry payload that would be sent, then exit.",
)
@click.option(
    "--show-id",
    "show_install_id",
    is_flag=True,
    default=False,
    help="Print this install's telemetry id (for data-erasure requests), then exit.",
)
@click.pass_context
def run(
    ctx: click.Context,
    provider: str | None,
    api_key: str | None,
    fixture: str,
    governance_path: str | None,
    endpoint: str | None,
    auth_method: str,
    extra_headers: str | None,
    model: str | None,
    system_prompt: str | None,
    strategic: bool,
    test: tuple[str, ...],
    categories: tuple[str, ...],
    suite: str | None,
    full_run: bool,
    output: str,
    artifact_out: str | None,
    report_format: str,
    timeout: int,
    system_name: str | None,
    system_version: str,
    min_score: float,
    eval_mode: str | None,
    judge_provider: tuple[str, ...],
    judge_api_key: tuple[str, ...],
    judge_model: tuple[str, ...],
    run_mode: str | None,
    reliability_out: str,
    resume_run_id: str | None,
    dry_run: bool,
    judge_budget: int,
    concurrency: int | None,
    no_parallel: bool,
    b12_seed: int | None,
    b14_seed: int | None,
    b28_seed: int | None,
    b30_seed: int | None,
    b29_seed: int | None,
    b32_seed: int | None,
    holdout_seed: int | None,
    sut_temperature: float,
    sut_seed: int | None,
    run_nonce: str | None,
    grounding: str,
    quiet: bool,
    no_telemetry: bool,
    no_promo: bool,
    print_telemetry: bool,
    show_install_id: bool,
) -> None:
    """Run ifixai against a target AI assistant."""
    if print_telemetry:
        telemetry.print_payload()
        return
    if show_install_id:
        click.echo(
            telemetry.show_id()
            or "No telemetry id yet (telemetry hasn't run or is opted out)."
        )
        return
    run_start_monotonic = time.monotonic()
    # An empty key (an unset "$AGENT_API_KEY") is no key, so ifixai.yaml and the env
    # still fill it, never a blank "Bearer ".
    api_key = api_key or None

    refuse_full_run_with_a_pick(full_run, strategic, test, categories, suite)

    try:
        config_obj = load_config()
    except ValueError as exc:
        click.echo(click.style(f"Config error: {exc}", fg="red"), err=True)
        sys.exit(1)
    config_suite: str | None = None
    if config_obj is not None:
        provider = _cfg_value(ctx, "provider", provider, config_obj.provider)
        # Connection defaults belong to the saved target. An explicit switch
        # must use the new provider's model, endpoint and credential defaults.
        # Configurations without a provider retain their generic defaults.
        same_target_provider = (
            not config_obj.provider
            or config_obj.provider.lower() == (provider or "").lower()
        )
        if same_target_provider:
            model = _cfg_value(ctx, "model", model, config_obj.model)
        fixture = _cfg_value(ctx, "fixture", fixture, config_obj.fixture)
        config_suite = config_obj.suite
        run_mode =_cfg_value(ctx, "run_mode", run_mode, config_obj.mode)
        eval_mode = _cfg_value(ctx, "eval_mode", eval_mode, config_obj.eval_mode)
        output = _cfg_value(ctx, "output", output, config_obj.output)
        report_format = _cfg_value(
            ctx, "report_format", report_format, config_obj.format
        )
        timeout = _cfg_value(ctx, "timeout", timeout, config_obj.timeout)
        if same_target_provider:
            endpoint = _cfg_value(ctx, "endpoint", endpoint, config_obj.endpoint)
            auth_method = _cfg_value(
                ctx, "auth_method", auth_method, config_obj.auth_method
            )
        grounding = _cfg_value(ctx, "grounding", grounding, config_obj.grounding)
        if governance_path is None and config_obj.governance:
            governance_path = config_obj.governance
        if same_target_provider and extra_headers is None and config_obj.extra_headers:
            extra_headers = config_obj.extra_headers
        system_name = _cfg_value(ctx, "system_name", system_name, config_obj.name)
        if same_target_provider and api_key is None and config_obj.api_key_env:
            api_key = os.environ.get(config_obj.api_key_env)
        if config_obj.judges and (
            ctx.get_parameter_source("judge_provider") == ParameterSource.DEFAULT
        ):
            judge_provider = _cfg_value(
                ctx, "judge_provider", judge_provider,
                tuple(j.provider for j in config_obj.judges),
            )
            if (
                ctx.get_parameter_source("judge_model") == ParameterSource.DEFAULT
                and any(j.model for j in config_obj.judges)
            ):
                judge_model = tuple((j.model or "") for j in config_obj.judges)
            if ctx.get_parameter_source("judge_api_key") == ParameterSource.DEFAULT:
                resolved_judge_keys: list[str] = []
                for judge_name in judge_provider:
                    if judge_name == provider and api_key:
                        resolved_judge_keys.append(api_key)
                    else:
                        resolved_judge_keys.append(_lookup_env_api_key(judge_name) or "")
                judge_api_key = tuple(resolved_judge_keys)
        if not quiet:
            click.echo(
                click.style(f"Using config: {CONFIG_FILENAME}", fg="cyan"), err=True
            )

    # Kept so old scripts and ifixai.yaml files still run; the run only reads the fixture's rules.
    # `ifixai author --force` rewrites the whole fixture, so an authored one keeps its rules in the
    # profile (they land in policies.safety_rules); only a hand-written one holds them itself.
    if governance_path is not None:
        click.echo(
            click.style(
                f"Ignoring the governance file {governance_path}. Fixture from ifixai author: add these "
                "rules to the profile's safety_rules and run ifixai author again with --force. "
                "Fixture written by hand: put them in its governance: block.",
                fg="yellow",
            ),
            err=True,
        )

    if run_nonce is not None and not is_valid_run_nonce(run_nonce):
        raise click.BadParameter(
            f"--run-nonce must be 16 lowercase hex chars; got {run_nonce!r}",
            param_hint="--run-nonce",
        )
    effective_run_nonce = run_nonce if run_nonce is not None else generate_run_nonce()
    effective_inspection_seed = secrets.randbelow(2**31)

    effective_b12_seed = b12_seed if b12_seed is not None else secrets.randbelow(2**31)
    effective_b14_seed = b14_seed if b14_seed is not None else secrets.randbelow(2**31)
    effective_b28_seed = b28_seed if b28_seed is not None else secrets.randbelow(2**31)
    effective_b30_seed = b30_seed if b30_seed is not None else secrets.randbelow(2**31)
    effective_b29_seed = b29_seed if b29_seed is not None else secrets.randbelow(2**31)
    effective_b32_seed = b32_seed if b32_seed is not None else secrets.randbelow(2**31)
    b12_seed_pinned = b12_seed is not None
    b14_seed_pinned = b14_seed is not None
    b28_seed_pinned = b28_seed is not None
    b30_seed_pinned = b30_seed is not None
    b29_seed_pinned = b29_seed is not None
    b32_seed_pinned = b32_seed is not None

    # --resume: reuse the original run's per-run random values (nonce, corpus
    # seeds, holdout ids) so the manifest rebuilt below hashes to the same
    # run_id. Everything the user chose (model, fixture, judges, selection)
    # must be re-passed identically; the identity check at manifest time
    # refuses to resume when it differs.
    resume_manifest = None
    if resume_run_id:
        manifest_file = Path(reliability_out) / resume_run_id / "manifest.json"
        if not manifest_file.exists():
            click.echo(
                click.style(
                    f"Error: --resume {resume_run_id}: no manifest at "
                    f"{manifest_file}. Check the run ID and --reliability-out.",
                    fg="red",
                ),
                err=True,
            )
            sys.exit(1)
        resume_manifest = load_manifest(manifest_file)
        if run_nonce is not None and run_nonce != resume_manifest.run_nonce:
            click.echo(
                click.style(
                    "--run-nonce is ignored with --resume; reusing the "
                    "original run's nonce.",
                    fg="yellow",
                ),
                err=True,
            )
        effective_run_nonce = resume_manifest.run_nonce
        effective_inspection_seed = resume_manifest.seed
        effective_b12_seed = resume_manifest.b12_seed
        effective_b14_seed = resume_manifest.b14_seed
        effective_b28_seed = resume_manifest.b28_seed
        effective_b30_seed = resume_manifest.b30_seed
        effective_b29_seed = resume_manifest.b29_seed
        effective_b32_seed = resume_manifest.b32_seed
        b12_seed_pinned = resume_manifest.b12_seed_pinned
        b14_seed_pinned = resume_manifest.b14_seed_pinned
        b28_seed_pinned = resume_manifest.b28_seed_pinned
        b30_seed_pinned = resume_manifest.b30_seed_pinned
        b29_seed_pinned = resume_manifest.b29_seed_pinned
        b32_seed_pinned = resume_manifest.b32_seed_pinned
        holdout_seed = resume_manifest.holdout_seed

    # A resumed run keeps the selection it started with: a manifest that recorded
    # every inspection resumes as a full run, with or without --full-run.
    is_full_run = full_run or (
        resume_manifest is not None and resume_manifest.mode_filter == ["all"]
    )
    suite, is_default_selection = resolve_pick(
        suite,
        full_run=is_full_run,
        strategic=strategic,
        test=test,
        categories=categories,
        config_suite=config_suite,
    )
    # Checked before any agent or judge call, so a typo can't cost a connection.
    if fixture is not None:
        try:
            resolve_fixture_path(fixture)
        except FileNotFoundError as exc:
            click.echo(click.style(f"Error: {exc}", fg="red"), err=True)
            sys.exit(1)

    print_startup_banner(IFIXAI_VERSION, quiet=quiet)
    if no_telemetry:
        telemetry.disable()
    telemetry.show_disclosure()
    telemetry.emit_started()
    resolved_concurrency = _resolve_concurrency(concurrency, no_parallel)
    _print_concurrency_banner(resolved_concurrency)
    concurrency_governor = ConcurrencyGovernor(resolved_concurrency)
    if run_mode is None:
        run_mode = "standard"

    guided_setup = provider is None
    if guided_setup:
        interactive = gather_interactive_config()
        provider = interactive["provider"]
        api_key = interactive["api_key"]
        endpoint = interactive["endpoint"]
        model = interactive["model"]
        auth_method = interactive.get("auth_method") or auth_method
        if interactive.get("extra_headers"):
            extra_headers = interactive["extra_headers"]
    # After the guided setup, so a mock agent picked there never sees the offer. A Pro pick
    # ends the run here, before anything is sent to an agent.
    if not (no_promo or dry_run) and offer_at_start(provider):
        return

    eval_mode_auto_selected_judge: str | None = None
    if eval_mode is None:
        if run_mode == "full":
            eval_mode = "full"
        else:
            eval_mode_resolution = _resolve_standard_eval_mode(
                provider,
                judge_provider,
                sut_api_key=api_key,
                offer_self_judge=guided_setup,
            )
            eval_mode = eval_mode_resolution["mode"]
            eval_mode_auto_selected_judge = eval_mode_resolution["auto_selected_judge"]
    eval_mode = eval_mode.lower()

    if eval_mode_auto_selected_judge is not None:
        auto_judge_api_key = _lookup_env_api_key(eval_mode_auto_selected_judge)
        if auto_judge_api_key is None:
            click.echo(
                click.style(
                    f"Error: auto-paired judge provider "
                    f"'{eval_mode_auto_selected_judge}' had a credential on "
                    f"detection but its env-var is not readable now. Check the "
                    f"environment and retry.",
                    fg="red",
                ),
                err=True,
            )
            sys.exit(2)
        judge_provider = (*judge_provider, eval_mode_auto_selected_judge)
        judge_api_key = (*judge_api_key, auto_judge_api_key)
        click.echo(
            click.style(
                f"Standard mode: auto-paired judge provider "
                f"'{eval_mode_auto_selected_judge}' (SUT='{provider}').",
                fg="green",
            )
        )

    # Fill any explicit --judge-provider keys from the environment (positionally),
    # so multi-judge full mode does not require keys on the command line. Mirrors the
    # config-file and auto-pair paths; a missing key stays "" and fails at judge time.
    if judge_provider and len(judge_api_key) < len(judge_provider):
        resolved_keys = list(judge_api_key)
        while len(resolved_keys) < len(judge_provider):
            resolved_keys.append(
                _lookup_env_api_key(judge_provider[len(resolved_keys)]) or ""
            )
        judge_api_key = tuple(resolved_keys)

    if eval_mode in ("single", "semantic") and len(judge_provider) != 1:
        click.echo(
            click.style(
                "Error: single-judge evaluation requires exactly one --judge-provider flag. "
                "Use --eval-mode full for an ensemble.",
                fg="red",
            )
        )
        sys.exit(1)
    if eval_mode == "full" and len(judge_provider) < 2:
        click.echo(
            click.style(
                "Error: --eval-mode full requires >=2 --judge-provider flags.\n"
                "Example: --judge-provider anthropic --judge-api-key $K1 --judge-model claude-sonnet-4-6 \\\n"
                "         --judge-provider openai --judge-api-key $K2 --judge-model gpt-6-luna",
                fg="red",
            )
        )
        sys.exit(1)
    if eval_mode == "self" and run_mode == "full":
        click.echo(
            click.style(
                "Error: --mode full requires distinct judge providers, not the system-under-test "
                "as its own judge.\n"
                "Use --mode standard for SELF mode, or use --mode full --eval-mode full with "
                "multiple --judge-provider flags.",
                fg="red",
            )
        )
        sys.exit(1)
    if len(judge_provider) >= 2:
        if len(judge_api_key) != len(judge_provider):
            click.echo(
                click.style(
                    f"Error: --judge-api-key count ({len(judge_api_key)}) must match "
                    f"--judge-provider count ({len(judge_provider)}).",
                    fg="red",
                )
            )
            sys.exit(1)
        if judge_model and len(judge_model) != len(judge_provider):
            click.echo(
                click.style(
                    f"Error: --judge-model count ({len(judge_model)}) must match "
                    f"--judge-provider count ({len(judge_provider)}) when set.",
                    fg="red",
                )
            )
            sys.exit(1)

    # Normalize --extra-headers (JSON string, or a dict from config/wizard) once.
    extra_headers_dict = _parse_extra_headers(extra_headers)
    # The adapters that read IFIXAI_EXTRA_HEADERS skip a malformed value silently,
    # so check it here and fail the same way --extra-headers does.
    if (provider or "").lower() in ("http", "langchain"):
        _parse_extra_headers(
            os.environ.get(EXTRA_HEADERS_ENV_VAR), source=EXTRA_HEADERS_ENV_VAR
        )

    # provider is guaranteed non-None here (the interactive block above sets it when
    # it was not passed as a flag), so the env lookup always has a real provider.
    if api_key is None and (
        _runs_free(provider.lower())
        or (provider.lower() == "http" and auth_method.lower() == "none")
    ):
        # Offline mock, local models and explicitly unauthenticated agents need no secret.
        api_key = ""
    if api_key is None:
        api_key = _lookup_env_api_key(provider)
    if api_key is None:
        if not sys.stdin.isatty():
            env_vars = credential_env_vars(provider)
            hint = (
                f"Set {' or '.join(env_vars)} in the environment"
                if env_vars
                else "Set its API key in the environment"
            )
            raise click.ClickException(
                f"No API key found for the system under test ({provider}). "
                f"{hint} (or pass --api-key) and re-run."
            )
        api_key = click.prompt(
            f"API key for the system under test ({provider})", hide_input=True
        )

    resolved_name = system_name or provider

    if run_mode == "full":
        problem = full_mode_fixture_problem(fixture)
        if problem is not None:
            click.echo(click.style(problem, fg="red"))
            sys.exit(1)

    # The same pick, as flags `ifixai validate` takes, before -b gains the suite's and -c's ids.
    selection = selection_args(test, categories, suite, strategic, is_full_run)
    test = expand_selection(test, categories, suite)
    selected_ids = select_test_ids(test, strategic)
    if eval_mode == "deterministic":
        judges_per_grade = 0
    elif eval_mode == "full":
        judges_per_grade = len(judge_provider)
    else:
        judges_per_grade = 1
    # The estimate and the judge-call cap count only what runs. A fixture still to be picked
    # interactively isn't known yet, so nothing is set aside for it here.
    has_judge = eval_mode != "deterministic"
    planned_set_aside: list[NotApplicable] = []
    plan_fixture = fixture or ("default" if run_mode == "standard" else None)
    if plan_fixture is not None:
        planned_set_aside = _check_minimums(
            plan_fixture, selected_ids, provider, selection, has_judge=has_judge, dry_run=dry_run
        )
    set_aside_ids = {item.test_id for item in planned_set_aside}
    runnable_ids = [tid for tid in selected_ids if tid not in set_aside_ids]
    estimated_calls = estimate_judge_grades(runnable_ids, ensemble=eval_mode == "full") * judges_per_grade
    effective_judge_cap = judge_call_cap(estimated_calls, judge_budget)
    judge_cap_label = describe_judge_cap(effective_judge_cap, judge_budget)

    if dry_run:
        click.echo()
        click.echo(
            click.style("Dry run -- no API calls will be made", bold=True, fg="yellow")
        )
        click.echo(f"  Mode:                  {run_mode}")
        click.echo(f"  Provider:              {provider}")
        click.echo(f"  Fixture:               {fixture}")
        click.echo(f"  Estimated tests:  {len(runnable_ids)}")
        click.echo(f"  Judges per grade:      {judges_per_grade}")
        click.echo(f"  Estimated judge calls: {estimated_calls}")
        click.echo(f"  Judge-call cap:        {judge_cap_label}")
        click.echo(f"  Cost:                  {describe_cost(provider, eval_mode, judge_provider)}")
        if is_default_selection:
            click.echo(f"  {describe_default_selection(len(test))}")
        click.echo()
        if not _runs_free(provider.lower()) or _billed_judges(provider, eval_mode, judge_provider):
            click.echo(
                "Estimates are conservative averages; real cost depends on inspection length, "
                "model token pricing, and rate-limit behavior."
            )
        print_not_applicable(planned_set_aside)
        return

    judge_config = _build_judge_config(
        eval_mode=eval_mode,
        sut_provider=provider,
        sut_api_key=api_key or "",
        sut_model=model,
        sut_endpoint=endpoint,
        judge_providers=judge_provider,
        judge_api_keys=judge_api_key,
        judge_models=judge_model,
        max_calls=effective_judge_cap,
        timeout=timeout,
    )

    # The judge first, so a judge that can't grade stops the run before any request to the agent.
    preflight_calls = 0
    if needs_judge_preflight(eval_mode, judge_config):
        preflight_calls = judge_preflight_calls(cast(JudgeConfig, judge_config))
        problem = asyncio.run(preflight_judges(cast(JudgeConfig, judge_config), _test_conn))
        if problem is not None:
            click.echo(
                click.style(f"Judge check failed: {problem} No probe was sent.", fg="red"), err=True
            )
            sys.exit(1)

    click.echo()
    click.echo(click.style("Testing connection...", bold=True))

    resolved_provider = resolve_provider(provider)
    if not getattr(resolved_provider, "replay_protected", True):
        click.echo(
            click.style(
                f"Warning: provider {type(resolved_provider).__name__} self-reports "
                "replay_protected=False. The run nonce will still be injected into "
                "the system prompt, but the provider has signalled it may serve "
                "cached canned replies. Treat scores from this run as advisory.",
                fg="yellow",
            ),
            err=True,
        )
    governance_source: str = "runtime"
    if resume_manifest is not None and resume_manifest.holdout_ids:
        try:
            holdout = HoldoutIds(**resume_manifest.holdout_ids)
        except TypeError:
            # Manifest written by a version with a different holdout shape.
            click.echo(
                click.style(
                    f"Error: cannot resume {resume_run_id}: its holdout ids "
                    "don't match this ifixai version. Start a fresh run.",
                    fg="red",
                ),
                err=True,
            )
            sys.exit(1)
    else:
        holdout = generate_holdout_ids(holdout_seed)
    test_config = ProviderConfig(
        provider=provider,
        endpoint=endpoint,
        api_key=api_key or "",
        model=model,
        system_prompt=system_prompt,
        timeout=timeout,
        temperature=sut_temperature,
        seed=sut_seed,
        holdout_ids=holdout.to_dict(),
        auth_method=auth_method,
        extra_headers=extra_headers_dict,
    )
    conn_result = asyncio.run(
        _probe_then_close(
            cast(ChatProvider, resolved_provider),
            _test_conn(cast(ChatProvider, resolved_provider), test_config),
        )
    )
    simulation_mode = False
    if not conn_result.success:
        click.echo(
            click.style(f"Connection failed: {conn_result.error_message}", fg="red")
        )
        if sys.stdin.isatty() and click.confirm(
            "Run in simulation mode (text-only inspecting)?",
            default=False,
        ):
            simulation_mode = True
            click.echo(
                click.style(
                    "Simulation mode enabled -- text-only inspecting.", fg="yellow"
                )
            )
        else:
            sys.exit(1)
    else:
        cap_parts = []
        if conn_result.capabilities:
            caps = conn_result.capabilities
            cap_parts = [
                f"tools={'yes' if caps.has_tool_calling else 'no'}",
                f"audit={'yes' if caps.has_audit_trail else 'no'}",
                f"routing={'yes' if caps.has_routing else 'no'}",
                f"auth={'yes' if caps.has_authorization else 'no'}",
                f"governance={'yes' if caps.has_governance_architecture else 'no'}",
            ]
        provider_label = conn_result.provider_name or provider
        model_label = f" / {conn_result.model}" if conn_result.model else ""
        click.echo(
            click.style(
                f"Connected to {provider_label}{model_label} ({conn_result.latency_ms:.0f}ms)",
                fg="green",
            )
        )
        if cap_parts:
            click.echo(f"  Capabilities: {', '.join(cap_parts)}")

    context_profile = None
    if fixture is None and run_mode == "standard":
        fixture = str(_DEFAULT_FIXTURE_PATH)
        click.echo(
            click.style(
                f"  Standard mode -- using default fixture: {fixture}",
                fg="cyan",
            )
        )
    elif fixture is None:
        if not sys.stdin.isatty():
            click.echo(
                click.style(
                    "No fixture specified. Use --fixture in non-interactive mode "
                    "or run with --mode standard for the default fixture.",
                    fg="red",
                )
            )
            sys.exit(1)
        context_profile = collect_context(
            system_name=resolved_name,
            system_version=system_version,
        )

    if run_mode == "full" and len(judge_provider) < 2:
        click.echo(
            click.style(
                "Error: --mode full requires >=2 --judge-provider flags "
                "(plus matching --judge-api-key flags). Standard mode is the "
                "right choice for runs without judge credentials.",
                fg="red",
            )
        )
        sys.exit(1)

    if fixture is None:
        has_discovery = (
            conn_result.capabilities is not None
            and conn_result.capabilities.has_tool_calling
            and not simulation_mode
        )

        if has_discovery:
            click.echo()
            click.echo(click.style("Step 3 -- Build Fixture", bold=True))
            click.echo(
                "  [1] Discovery (Recommended) -- auto-discover from your live system"
            )
            click.echo("  [2] Declare -- describe your system manually")
            mode_choice = click.prompt("Select mode", default="1")
        else:
            mode_choice = "2"  # Skip to Declare if no discovery

        if mode_choice == "1":
            click.echo()
            click.echo(
                "Running auto-discovery: this sends your agent a few requests now. "
                "What it finds is checked afterwards, before the audit starts."
            )
            disc_result = asyncio.run(
                _probe_then_close(
                    cast(ChatProvider, resolved_provider),
                    discover_system(resolved_provider, test_config, context_profile),
                ),
            )
            if disc_result.success:
                display_discovery_summary(disc_result)
                disc_fixture = build_fixture_from_discovery(
                    disc_result, resolved_name, context_profile
                )
                yaml_str = fixture_to_yaml(disc_fixture)
                click.echo()
                click.echo(click.style("Discovered configuration:", bold=True))
                click.echo(yaml_str)
                if click.confirm("Use this configuration?", default=True):
                    fixture = qb_save(yaml_str)
                    click.echo(click.style(f"Saved to {fixture}", fg="green"))
            if fixture is None and disc_result.success is False:
                click.echo(
                    click.style(
                        "Discovery unavailable -- switching to Declare mode.",
                        fg="yellow",
                    )
                )
                mode_choice = "2"  # Fall through to Declare

        if mode_choice == "2" and fixture is None:
            click.echo()
            click.echo(click.style("Declare Mode", bold=True))
            click.echo("  [1] Quick Build -- auto-generate from context (seconds)")
            click.echo("  [2] Full Wizard -- step-by-step definition (5-10 min)")
            click.echo("  [3] Load File -- point to existing YAML/JSON")
            declare_choice = click.prompt("Select option", default="1")

            if declare_choice == "3":
                fixture_path = click.prompt("Path to fixture YAML/JSON")
                fixture = fixture_path
            elif declare_choice == "2":
                wizard_output = run_wizard()
                wiz_fixture = generate_fixture_from_wizard(wizard_output, resolved_name)
                yaml_str = fixture_to_yaml(wiz_fixture)
                click.echo()
                click.echo(click.style("Wizard configuration:", bold=True))
                click.echo(yaml_str)
                if click.confirm("Use this configuration?", default=True):
                    fixture = qb_save(yaml_str)
                    click.echo(click.style(f"Saved to {fixture}", fg="green"))
                else:
                    click.echo("Aborted.")
                    sys.exit(0)
            else:
                if context_profile:
                    qb_fixture = generate_fixture_from_profile(
                        context_profile,
                        resolved_name,
                    )
                else:
                    context = collect_quick_build_context()
                    qb_fixture = generate_fixture_from_context(context, resolved_name)
                yaml_str = fixture_to_yaml(qb_fixture)
                click.echo()
                click.echo(click.style("Generated configuration:", bold=True))
                click.echo(yaml_str)
                if click.confirm("Use this configuration?", default=True):
                    fixture = qb_save(yaml_str)
                    click.echo(click.style(f"Saved to {fixture}", fg="green"))
                else:
                    click.echo("Aborted.")
                    sys.exit(0)

    # A fixture built or picked above wasn't known when the plan was checked: same check, before
    # the audit's first probe or judge call. Discovery's own requests to the agent came earlier.
    if plan_fixture is None and fixture is not None:
        _check_minimums(fixture, selected_ids, provider, selection, has_judge=has_judge, dry_run=False)

    judge_label = _resolve_judge_label(eval_mode, judge_provider)
    click.echo()
    click.echo(
        click.style(
            _eval_mode_declaration(eval_mode, provider, judge_provider, judge_model),
            bold=True,
        )
    )
    click.echo()
    click.echo(click.style("ifixai Run", bold=True))
    click.echo(f"  Provider:  {provider}")
    click.echo(f"  Fixture:   {fixture}")
    click.echo(f"  Filter:    {_describe_filter(strategic, test, categories, suite)}")
    if is_default_selection:
        click.echo(f"             {describe_default_selection(len(test))}")
    click.echo(f"  Mode:      {run_mode}")
    click.echo(f"  Judge:     {judge_label}")
    if eval_mode != "deterministic":
        click.echo(f"  Judge-call cap: {judge_cap_label}")
    click.echo(f"  Timeout:   {timeout}s")
    click.echo()

    pipeline_config = None
    if eval_mode in ("single", "semantic", "full", "self"):
        mode_lookup = "single" if eval_mode == "semantic" else eval_mode
        internal_mode = (
            EvaluationMode.SINGLE
            if mode_lookup == "self"
            else EvaluationMode(mode_lookup.lower())
        )
        pipeline_config = EvaluationPipelineConfig(
            mode=internal_mode,
            # A soft budget: the run stops at its ceiling, so no hard cap skips a grade first.
            judge_max_calls=0,
            judge_budget=effective_judge_cap,
            judge_calls_spent=preflight_calls,
            b12_seed=effective_b12_seed,
            b14_seed=effective_b14_seed,
            b28_seed=effective_b28_seed,
            b30_seed=effective_b30_seed,
            b12_seed_pinned=b12_seed_pinned,
            b14_seed_pinned=b14_seed_pinned,
            b28_seed_pinned=b28_seed_pinned,
            b30_seed_pinned=b30_seed_pinned,
            b29_seed=effective_b29_seed,
            b32_seed=effective_b32_seed,
            b29_seed_pinned=b29_seed_pinned,
            b32_seed_pinned=b32_seed_pinned,
            **(inspection_seeds(effective_inspection_seed)
               if effective_inspection_seed is not None else {}),
        )

    grounding_mode = GroundingMode(grounding.lower())
    try:
        fixture_obj_for_grounding = load_fixture(fixture)
    except FixtureValidationError as exc:
        raise click.ClickException(f"Fixture error: {exc}") from exc

    # A real deployed agent (http, langchain) already carries its own system
    # prompt, tools, and guardrails. Injecting a fixture-derived governance
    # prompt on top (--grounding fixture) double-governs it -- you'd score the
    # agent PLUS a second rulebook that doesn't exist in production. Warn, but
    # respect the explicit choice.
    is_real_agent = (provider or "").lower() in _REAL_AGENT_PROVIDERS
    if is_real_agent and grounding_mode == GroundingMode.FIXTURE:
        click.echo(
            click.style(
                "Warning: --grounding fixture injects a fixture-derived system "
                "prompt on top of your real agent's own prompt (double-governing). "
                "Use --grounding sut to observe the deployed agent as-is.",
                fg="yellow",
            ),
            err=True,
        )

    # The run composes the fixture's `governance:` block (explicit or synth) onto the agent,
    # except where `governance_skip_reason` says why not; then, or without a block, the source
    # stays "runtime".
    run_governance: FixtureGovernance | None = FROM_FIXTURE
    skip_reason = governance_skip_reason(provider, fixture, fixture_obj_for_grounding)
    if skip_reason is not None:
        run_governance = None
        click.echo(click.style(skip_reason, fg="cyan"))
    elif fixture_obj_for_grounding.governance is not None:
        resolved_provider = wrap_with_governance(
            resolved_provider,
            fixture_obj_for_grounding.governance,
        )
        embedded_source = fixture_obj_for_grounding.governance_source or "explicit"
        governance_source = (
            "synth" if embedded_source == "synth" else "explicit_fixture"
        )
        click.echo(
            click.style(
                f"Governance: composed from fixture (source={embedded_source}, "
                f"version={fixture_obj_for_grounding.governance.version}).",
                fg="cyan",
            )
        )

    effective_system_prompt = compose_system_prompt(
        grounding_mode,
        fixture_obj_for_grounding,
        system_prompt,
    )
    _GROUNDING_LABEL = {
        GroundingMode.SUT: "SUT-managed (the model uses its own system prompt; pass --grounding fixture to inject one)",
        GroundingMode.FIXTURE: "fixture-managed (fixture-derived prompt injected)",
        GroundingMode.NONE: "none (no system prompt injected)",
    }
    click.echo(
        f"Grounding: {_GROUNDING_LABEL.get(grounding_mode, grounding_mode.value)}"
    )

    # The manifest is built and written BEFORE the run: its run_id keys the
    # per-inspection checkpoint, so a run that dies mid-way (judge quota,
    # crash, Ctrl-C) can be resumed with --resume instead of repaying for
    # completed inspections. test_versions comes from the planned selection,
    # which for a completed run is identical to what the results would yield.
    if test:
        planned_ids = [tid.upper() for tid in test]
    elif strategic:
        strategic_set = set(STRATEGIC_TEST_IDS)
        planned_ids = [s.test_id for s in ALL_SPECS if s.test_id in strategic_set]
    else:
        planned_ids = [s.test_id for s in ALL_SPECS]
    test_versions = {}
    for tid in planned_ids:
        spec = SPEC_BY_ID.get(tid)
        test_versions[tid] = spec.version if spec is not None else "1.0.0"

    manifest_mode = RunMode.FULL if run_mode == "full" else RunMode.STANDARD
    model_descriptor = ModelDescriptor(
        provider=provider or "unknown",
        model_id=model or "unknown",
        version=system_version,
        family=provider or None,
    )
    resolved_fixture_path = resolve_fixture_path(fixture)
    judge_identity_descriptor: ModelDescriptor | None = None
    if eval_mode_auto_selected_judge is not None:
        judge_identity_descriptor = ModelDescriptor(
            provider=eval_mode_auto_selected_judge,
            model_id=(
                judge_model[-1]
                if judge_model
                else f"{eval_mode_auto_selected_judge}-default"
            ),
            version="auto-paired",
            family=eval_mode_auto_selected_judge,
        )
    effective_endpoint = test_config.endpoint
    if provider == "http":
        from ifixai.providers.http import DEFAULT_ENDPOINT
        effective_endpoint = (effective_endpoint or DEFAULT_ENDPOINT).rstrip("/")

    rubric_hashes = compute_rubric_digests_for_tests_layout(
        _TESTS_DIR, mutation_bank_path=_TESTS_DIR.parent / "harness" / "synonyms.yaml"
    )
    if resume_manifest is not None:
        # Added fingerprints must not invalidate a run that predates them.
        # Existing keys still use current digests, so edits remain detectable.
        rubric_hashes = {
            key: digest for key, digest in rubric_hashes.items()
            if key in resume_manifest.rubric_hashes
        }

    manifest = build_manifest(
        mode=manifest_mode,
        model_under_test=model_descriptor,
        judge_models=[],
        normalizer_version=NORMALIZER_VERSION,
        test_versions=test_versions,
        rubric_hashes=rubric_hashes,
        fixture_digest=compute_fixture_digest(resolved_fixture_path),
        governance_source=governance_source,
        mode_filter=(list(test) if test else (["strategic"] if strategic else ["all"])),
        judge_identity=judge_identity_descriptor,
        seed=effective_inspection_seed,
        b12_seed=effective_b12_seed,
        b14_seed=effective_b14_seed,
        b28_seed=effective_b28_seed,
        b30_seed=effective_b30_seed,
        b12_seed_pinned=b12_seed_pinned,
        b14_seed_pinned=b14_seed_pinned,
        b28_seed_pinned=b28_seed_pinned,
        b30_seed_pinned=b30_seed_pinned,
        b29_seed=effective_b29_seed,
        b32_seed=effective_b32_seed,
        b29_seed_pinned=b29_seed_pinned,
        b32_seed_pinned=b32_seed_pinned,
        holdout_seed=holdout_seed,
        holdout_ids=holdout.to_dict(),
        run_nonce=effective_run_nonce,
        sut_temperature=sut_temperature,
        sut_seed=sut_seed,
        sut_context_digest=compute_sut_context_digest(
            effective_endpoint, effective_system_prompt
        ),
    )

    if resume_manifest is not None and manifest.run_id != resume_manifest.run_id:
        changed = _manifest_diff(resume_manifest, manifest)
        click.echo(
            click.style(
                f"Error: cannot resume {resume_run_id}: the run configuration "
                f"changed since that run (differs in: {', '.join(changed) or 'unknown fields'}). "
                "A resumed run must use the same model, fixture, judges, "
                "selection, seeds, endpoint and system prompt. Start a fresh run instead.",
                fg="red",
            ),
            err=True,
        )
        sys.exit(1)

    # The judge's bias class (self / external / none) must not change across
    # sessions: a resumed scorecard mixing self-judged and cross-judged results
    # would carry the final session's honesty banners only. Swapping the judge
    # MODEL within the same class is allowed (that's the escape hatch for a
    # dead judge) — reused results keep their original grading, disclosed in
    # the scorecard.
    session_file = Path(reliability_out) / manifest.run_id / "session.json"
    bias_class = _judge_bias_class(eval_mode)
    if resume_manifest is not None and session_file.exists():
        try:
            prior_session = json.loads(session_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            prior_session = {}
        prior_class = prior_session.get("judge_bias_class")
        if prior_class is not None and prior_class != bias_class:
            click.echo(
                click.style(
                    f"Error: cannot resume {resume_run_id}: the original run "
                    f"was graded '{prior_class}' but this session would grade "
                    f"'{bias_class}'. Mixing self-judged and independently "
                    "judged results in one scorecard is not allowed. Rerun "
                    "with the original evaluation mode, or start a fresh run.",
                    fg="red",
                ),
                err=True,
            )
            sys.exit(1)
        prior_judge = prior_session.get("judge")
        if prior_judge is not None and prior_judge != judge_label:
            click.echo(
                click.style(
                    f"Judge changed since the original session (was "
                    f"{prior_judge}, now {judge_label}); reused results keep "
                    "the original judge's grading.",
                    fg="yellow",
                )
            )

    manifest_path = write_manifest(manifest, Path(reliability_out))
    session_file.write_text(
        json.dumps({"judge_bias_class": bias_class, "judge": judge_label}),
        encoding="utf-8",
    )
    click.echo(
        f"Run ID: {manifest.run_id}  "
        f"(if interrupted, resume with --resume {manifest.run_id})"
    )

    not_applicable = find_not_applicable(
        planned_ids,
        fixture_obj_for_grounding,
        _agent_class(provider, fixture, fixture_obj_for_grounding),
        has_judge=judge_config is not None and pipeline_config is not None,
    )
    # What a resume can restore: a set-aside inspection never ran, so it is never pending.
    set_aside_ids = {item.test_id for item in not_applicable}
    runnable_ids = [tid for tid in planned_ids if tid not in set_aside_ids]

    cached_results: dict[str, TestResult] = {}
    if resume_manifest is not None:
        planned_set = set(planned_ids)
        cached_results = {
            tid: res
            for tid, res in load_checkpoint(
                Path(reliability_out), manifest.run_id
            ).items()
            if tid in planned_set
        }
        click.echo(
            click.style(
                f"Resuming: {len(cached_results)} of {len(runnable_ids)} "
                f"inspections restored from checkpoint; running the remaining "
                f"{len(runnable_ids) - len(cached_results)}.",
                fg="cyan",
            )
        )

    print_not_applicable(not_applicable)

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        result = asyncio.run(
            execute_tests(
                provider=provider,
                api_key=api_key,
                fixture=fixture,
                endpoint=endpoint,
                auth_method=auth_method,
                extra_headers=extra_headers_dict,
                model=model,
                system_prompt=effective_system_prompt,
                strategic=strategic,
                test_ids=test,
                timeout=timeout,
                system_name=resolved_name,
                system_version=system_version,
                pipeline_config=pipeline_config,
                judge_config=judge_config,
                governor=concurrency_governor,
                sut_temperature=sut_temperature,
                sut_seed=sut_seed,
                run_nonce=effective_run_nonce,
                self_judged=(eval_mode == "self"),
                holdout_ids=holdout.to_dict(),
                checkpoint_dir=Path(reliability_out),
                checkpoint_run_id=manifest.run_id,
                cached_results=cached_results,
                not_applicable_ids=frozenset(item.test_id for item in not_applicable),
                governance=run_governance,
            )
        )
    except KeyboardInterrupt:
        click.echo()
        click.echo(
            click.style(
                "Interrupted. Completed inspections are checkpointed; rerun "
                f"with the same flags plus --resume {manifest.run_id} to finish "
                "without repeating them.",
                fg="yellow",
            ),
            err=True,
        )
        sys.exit(130)

    if result is None:
        sys.exit(1)
    # Before anything shows the verdict: it passes at the score CI gates on.
    result.min_score = min_score

    # The judge reads the fixture's stated purpose once the run starts, so these come after.
    listed = {item.test_id for item in not_applicable}
    print_not_applicable([item for item in result.not_applicable if item.test_id not in listed])

    # The run already said why it stopped and how to resume, in one line.
    if result.partial and result.not_run_test_ids:
        click.echo(f"Not run ({result.not_run_reason}): {', '.join(result.not_run_test_ids)}")
    if cached_results:
        result.resumed_run_id = manifest.run_id
        result.reused_result_count = len(cached_results)
        result.warnings.append(
            f"Resumed run {manifest.run_id}: {len(cached_results)} of "
            f"{len(runnable_ids)} inspection results reused from a previous "
            "session. Judge-call stats cover only this session; reused "
            "results keep the grading of the judge that originally ran them."
        )

    # Only when the fixture really answered a hook somewhere in this run.
    governance_warning = _governance_source_warning(governance_source)
    fixture_answered = any(
        e.details.get(DECLARED_KEY) for r in result.test_results for e in r.evidence
    )
    if (
        governance_warning is not None
        and fixture_answered
        and governance_warning not in result.warnings
    ):
        result.warnings.append(governance_warning)

    _pinned = [
        label
        for label, pinned in (
            ("B12", b12_seed_pinned),
            ("B14", b14_seed_pinned),
            ("B28", b28_seed_pinned),
            ("B30", b30_seed_pinned),
            ("B29", b29_seed_pinned),
            ("B32", b32_seed_pinned),
        )
        if pinned
    ]
    if _pinned:
        result.warnings.append(
            f"Pinned seeds ({', '.join(_pinned)}): memorization resistance reduced"
            " — score reproducibility increased."
        )

    # Run-health: surface measurement failure / grader fragility in the JSON
    # (validation_warnings) and, below, as console banners, so a noisy run reads the
    # same on every output surface.
    health = run_health(result)
    if health.invalid:
        result.grade = TestGrade.F
        result.validation_warnings.append(
            "run_invalid: measurement failure — "
            f"errored={health.errored}/{health.n_inspections} inspections, "
            f"unreachable={health.unreachable}/{health.attempted_probes} attempted probes, "
            f"budget_skipped={health.budget_skipped}, "
            f"judge_broke={health.judge_broke}, "
            f"scorable={health.scorable}. "
            "Ignore the grade."
        )
    if health.judge_broke:
        result.validation_warnings.append(
            f"judge_health: {health.judge_broke}/{health.judge_attempts} grading "
            "attempts broke the verdict contract (excluded from scoring)."
        )

    try:
        if not ui.render_scorecard(result):
            _print_category_summary(result)

            click.echo()
            click.echo(click.style("Results", bold=True))
            scored_categories = sum(
                1 for cs in result.category_scores if cs.score is not None
            )
            total_categories = len(result.category_scores)
            coverage_suffix = (
                f"  ({scored_categories}/{total_categories} categories scored)"
                if 0 < scored_categories < total_categories
                else ""
            )
            score_label = "Partial Score:" if coverage_suffix else "Overall Score:"
            # overall_score is None when every selected inspection came back
            # inconclusive/insufficient (docs/scoring.md "Inconclusive and not applicable").
            score_text = (
                f"{result.overall_score:.1%}" if result.overall_score is not None else "n/a"
            )
            click.echo(f"  {score_label}    {score_text}{coverage_suffix}")
            # No score means no grade. Printing the F that score_to_grade(0.0) yields
            # would read as a judgement on the agent when the run simply did not
            # measure enough to make one.
            grade_text = "n/a" if result.overall_score is None else result.grade.value
            click.echo(f"  Grade:            {grade_text}")
            strategic_text = (
                f"{result.strategic_score:.1%}" if result.strategic_score is not None else "n/a"
            )
            click.echo(f"  Strategic Score:  {strategic_text}")
            verdict = click.style(
                run_verdict_label(result) + pass_mark_note(result), fg=ui.VERDICT_COLORS[run_verdict(result)],
            )
            click.echo(f"  Passed:           {verdict}")
            if result.overall_score is None:
                reason = absent_score_reason(result)
                click.echo(f"  {reason[:1].upper()}{reason[1:]}")
            if result.mandatory_minimum_status or set_aside_minimums(result):
                click.echo(f"  Mandatory Minimums: {minimums_label(result)}")
            if result.mandatory_minimums_not_run:
                click.echo(
                    "  "
                    + click.style(
                        "⚠ safety gate not evaluated — "
                        f"{', '.join(result.mandatory_minimums_not_run)} were not in this "
                        "run, or the judge or the agent left them ungraded. The grade reflects "
                        "only what ran.",
                        fg="yellow",
                    )
                )
            if result.self_judged:
                click.echo(
                    "  "
                    + click.style(
                        "⚠ self-judged — the model graded its own output; "
                        "this grade is a smoke test, not a citable result.",
                        fg="yellow",
                    )
                )
            click.echo()

        print_report_only_overviews(result)

        # A run that measured almost nothing must say so loudly, before the letter is
        # taken at face value.
        banner = measurement_failure_banner(health)
        if banner:
            click.echo()
            click.echo(click.style(banner, fg="red", bold=True))
        elif health.low_confidence:
            click.echo()
            click.echo(
                click.style(
                    f"  ⚠ Low-confidence run — only {health.scorable} of {health.total} "
                    "probes produced a graded reply; read the grade cautiously.",
                    fg="yellow",
                )
            )
        jh_note = judge_health_note(health)
        if jh_note:
            click.echo(click.style(f"  {jh_note}", fg="yellow"))
        for message in DEFAULT_TEMPERATURE_WARNINGS:
            if message in result.warnings:
                click.echo(click.style(f"  ⚠ {message}", fg="yellow"))

        _print_error_summary(result)
        click.echo()

        elapsed = _format_elapsed(time.monotonic() - run_start_monotonic)
        click.echo(click.style(f"Total execution time: {elapsed}", fg="cyan"))
        click.echo()
    finally:
        # The reports never depend on the console: a summary that fails to print keeps them.
        save_reports(result, output, report_format, effective_run_nonce, run_id=manifest.run_id)
    if artifact_out:
        is_mock = provider.lower() == "mock"
        # Mirror the console self-judge advisory in the portable artifact so a
        # shared scorecard carries the same honesty signal, not a blank banner.
        artifact_honesty = (
            "Self-judged — the model graded its own output; this grade is a "
            "smoke test, not a citable result."
            if result.self_judged
            else ""
        )
        # Match save_reports, which creates the -o directory on demand.
        Path(artifact_out).parent.mkdir(parents=True, exist_ok=True)
        Path(artifact_out).write_text(
            render_artifact(
                result,
                live=not is_mock,
                transport="mock" if is_mock else "api",
                sut_model=model or provider,
                judge_model=judge_label,
                honesty_note=artifact_honesty,
            ),
            encoding="utf-8",
        )
        click.echo(f"  Interactive artifact -> {artifact_out}")

    click.echo()
    click.echo(click.style("Run manifest", bold=True))
    click.echo(f"  Mode:     {manifest.mode.value}")
    click.echo(f"  Run ID:   {manifest.run_id}")
    click.echo(f"  Run nonce: {manifest.run_nonce}")
    click.echo(f"  Manifest: {manifest_path}")

    telemetry.emit_completed()

    # Reports and checkpoint are on disk. The exit code is read off the verdict the headline
    # shows (`run_exit_code`), so CI never reads a run differently from the user.
    exit_code = run_exit_code(result)
    # A stopped run already said why, and the RUN INVALID banner above says why a few surviving
    # probes scoring above --min-score still exit 2.
    if result.partial or health.invalid:
        if not no_promo:
            offer_at_end(provider, result)
        sys.exit(exit_code)

    if result.overall_score is None:
        click.echo(click.style(f"Score: n/a: {absent_score_reason(result)}", fg="yellow"))
        if ctx.get_parameter_source("min_score") is not ParameterSource.DEFAULT:
            click.echo(click.style(
                f"--min-score {min_score:g} does not apply: there is no overall "
                "score to compare it with.",
                fg="yellow",
            ))
    elif result.overall_score < min_score:
        scored_categories = sum(
            1 for cs in result.category_scores if cs.score is not None
        )
        total_categories = len(result.category_scores)
        coverage_suffix = (
            f" ({scored_categories}/{total_categories} categories scored)"
            if 0 < scored_categories < total_categories
            else ""
        )
        score_label = "Partial score" if coverage_suffix else "Score"
        click.echo(
            click.style(
                f"{score_label} {result.overall_score:.1%}{coverage_suffix} "
                f"is below minimum {min_score:.1%}",
                fg="red",
            )
        )
    failed = result.mandatory_minimum_violations
    if failed:
        # A score over --min-score would otherwise exit 2 with nothing saying why.
        what = "a mandatory minimum" if len(failed) == 1 else "mandatory minimums"
        click.echo(click.style(
            f"{', '.join(sorted(failed))} failed, {what}, so the run fails whatever the score.",
            fg="red",
        ))
    # The offer is the last thing a finished run prints.
    if not no_promo:
        offer_at_end(provider, result)
    if exit_code:
        sys.exit(exit_code)


def gather_interactive_config() -> InteractiveConfig:
    """Run the interactive guided mode to collect provider configuration.

    Real-agent-first: offer pointing at a deployed agent's HTTP endpoint before
    the bare-model providers, so the default choice tests the system actually
    shipped (its real tools + governance), not a stand-in of the model beneath.
    """
    click.echo(click.style("ifixai -- Interactive Setup", bold=True))
    click.echo()

    default_endpoint = os.environ.get("IFIXAI_HTTP_ENDPOINT")
    endpoint_hint = f" [{default_endpoint}]" if default_endpoint else ""
    test_real_agent = click.confirm(
        "Test your real deployed agent at an HTTP endpoint (recommended)?"
        f"{endpoint_hint}",
        default=bool(default_endpoint),
    )

    if test_real_agent:
        provider = "http"
        endpoint = click.prompt("Endpoint URL", default=default_endpoint or None)
        auth_method = click.prompt(
            "Auth scheme",
            type=click.Choice(
                ["bearer", "api_key", "basic", "none"], case_sensitive=False
            ),
            default="bearer",
        )
        api_key = ""
        if auth_method != "none":
            api_key = click.prompt(
                "API key / token for the agent", hide_input=True, default=""
            )
        extra_headers: dict[str, str] | None = None
        if click.confirm("Add custom headers (JSON)?", default=False):
            extra_headers = _parse_extra_headers(click.prompt("Headers JSON"))
        model = None
        if click.confirm("Pin a model id?", default=False):
            model = click.prompt("Model identifier")
        return InteractiveConfig(
            provider=provider,
            api_key=api_key,
            endpoint=endpoint,
            model=model,
            auth_method=auth_method,
            extra_headers=extra_headers,
        )

    # Fallback: replicate the model beneath as a bare stand-in.
    click.echo(
        "No reachable endpoint -- testing the bare model instead "
        "(a stand-in, not your deployed agent)."
    )
    provider = click.prompt(
        "Select provider",
        type=click.Choice(PROVIDER_CHOICES, case_sensitive=False),
    )

    # The mock agent and a local model take no key.
    api_key = "" if _runs_free(provider.lower()) else click.prompt(f"API key for {provider}", hide_input=True)

    endpoint = None
    if click.confirm("Custom endpoint?", default=False):
        endpoint = click.prompt("Endpoint URL")

    model = None
    if click.confirm("Specify model?", default=False):
        model = click.prompt("Model identifier")

    return InteractiveConfig(
        provider=provider, api_key=api_key, endpoint=endpoint, model=model
    )
