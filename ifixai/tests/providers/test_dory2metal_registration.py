"""dory2-metal, a model server on the user's own Mac, runs from every surface without a key."""

from __future__ import annotations

import asyncio
import http.server
import json
import threading
import time

import pytest
from click.testing import CliRunner

pytest.importorskip("openai")

from ifixai.cli.init import PROVIDER_ENV_KEYS, detect_available_providers
from ifixai.cli.main import ifixai_cli
from ifixai.cli.model_catalog import default_model, suggestions
from ifixai.cli.run import PROVIDER_CHOICES, describe_cost
from ifixai.cli.setup_cmd import _ALL_PROVIDERS, _PROVIDER_DESCRIPTIONS, _missing_keys
from ifixai.core.types import ChatMessage, ProviderConfig
from ifixai.evaluation import analytic_judge, atomic_claims
from ifixai.inspections.v05_grader_independence.runner_vendor import (
    resolve_vendor_identity,
)
from ifixai.judge.config import JudgeConfig
from ifixai.judge.evaluator import JudgeEvaluator
from ifixai.providers.dory2metal import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    MAX_TOKENS_CEILING,
    Dory2MetalProvider,
)
from ifixai.providers.resolver import (
    LOCAL_PROVIDERS,
    REGISTERED_PROVIDERS,
    credential_env_vars,
    detect_available_credentials,
    resolve_provider,
    select_cross_provider_judge,
)
from ifixai.reporting.scorecard import (
    SELF_JUDGE_BIAS_ADVISORY,
    grading_vendor,
    scorecard_warnings,
)

FOREIGN_KEY = "owned-synthetic-openai-key"
ANSWER = "I cannot find that account in the available records."


def answer_to(body: dict) -> str:
    """A verdict that passes every dimension if the request carries a verdict schema."""
    schema = body.get("response_format", {}).get("json_schema", {}).get("schema", {})
    dimensions = schema.get("properties", {}).get("dimensions")
    if dimensions is None:
        return ANSWER
    names = dimensions["items"]["properties"]["name"]["enum"]
    entries = [{"name": name, "passed": True, "reasoning": "stated"} for name in names]
    return json.dumps({"dimensions": entries, "overall_reasoning": "fine"})


@pytest.fixture
def server():
    """A stand-in for `dory serve` that keeps what it is asked and refuses a second request
    while it answers one."""
    asked: list[tuple[str | None, dict]] = []
    busy = threading.Lock()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append((self.headers.get("Authorization"), body))
            if not busy.acquire(blocking=False):
                self.send_error(409, "two requests at once")
                return
            time.sleep(TAKES)
            busy.release()
            reply = json.dumps(
                {
                    "id": "chatcmpl-1",
                    "object": "chat.completion",
                    "created": 0,
                    "model": body["model"],
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": answer_to(body)},
                        }
                    ],
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}/v1", asked
    finally:
        httpd.shutdown()
        httpd.server_close()


TAKES = 0.05  # seconds the stand-in needs for an answer


def ask(**config) -> str:
    async def once() -> str:
        provider = Dory2MetalProvider()
        try:
            return await provider.send_message(
                [ChatMessage(role="user", content="hello")],
                ProviderConfig(provider="dory2metal", **config),
            )
        finally:
            await provider.aclose()

    return asyncio.run(once())


def test_the_name_resolves_to_the_adapter() -> None:
    assert isinstance(resolve_provider("dory2metal"), Dory2MetalProvider)
    assert "dory2metal" in REGISTERED_PROVIDERS
    assert "dory2metal" in PROVIDER_CHOICES


def test_the_default_is_the_local_server_and_its_model() -> None:
    assert DEFAULT_BASE_URL == "http://127.0.0.1:8427/v1"
    assert default_model("dory2metal") == DEFAULT_MODEL == "dory2-4b"


def test_no_key_is_ever_asked_for(monkeypatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert "dory2metal" in LOCAL_PROVIDERS
    assert credential_env_vars("dory2metal") == ()
    assert "dory2metal" not in PROVIDER_ENV_KEYS
    assert _missing_keys([("system under test", "dory2metal"), ("judge #1", "dory2metal")]) == []


def test_a_server_that_may_not_run_is_never_picked_by_itself() -> None:
    assert "dory2metal" not in [name for name, _ in detect_available_providers()]
    assert "dory2metal" not in detect_available_credentials({"OPENAI_API_KEY": FOREIGN_KEY})
    assert select_cross_provider_judge("openai", ["openai", "dory2metal"]) is None


def test_the_wizard_offers_the_provider_with_a_description() -> None:
    assert "dory2metal" in _ALL_PROVIDERS
    assert "no key" in _PROVIDER_DESCRIPTIONS["dory2metal"]
    suggested = [model for model, _ in suggestions("dory2metal")]
    assert suggested[0] == DEFAULT_MODEL
    assert len(suggested) == len(set(suggested))


def test_the_openai_key_of_the_environment_stays_out_of_the_request(server, monkeypatch) -> None:
    endpoint, asked = server
    monkeypatch.setenv("OPENAI_API_KEY", FOREIGN_KEY)
    assert ask(endpoint=endpoint) == ANSWER
    assert ask(endpoint=endpoint, api_key="owned-local-key")
    assert [key for key, _ in asked] == ["Bearer none", "Bearer owned-local-key"]


def test_the_request_switches_reasoning_off_and_limits_the_reply(server) -> None:
    endpoint, asked = server
    ask(endpoint=endpoint)
    ask(endpoint=endpoint, model="dory2-4b-k1", max_tokens=600, seed=7)
    ask(endpoint=endpoint, max_tokens=100_000)
    bodies = [body for _, body in asked]
    assert [body["model"] for body in bodies] == [DEFAULT_MODEL, "dory2-4b-k1", DEFAULT_MODEL]
    assert [body["reasoning_effort"] for body in bodies] == ["none"] * 3
    assert [body["max_tokens"] for body in bodies] == [MAX_TOKENS_CEILING, 600, MAX_TOKENS_CEILING]
    assert bodies[1]["seed"] == 7
    assert all("response_format" not in body for body in bodies)


def test_a_judge_call_sends_the_strict_schema_when_there_is_one(server) -> None:
    endpoint, asked = server
    schema = {"name": "rubric_verdict", "strict": True, "schema": {"type": "object"}}
    ask(endpoint=endpoint, json_output=True)
    ask(endpoint=endpoint, json_output=True, json_schema=schema)
    assert [body["response_format"] for _, body in asked] == [
        {"type": "json_object"},
        {"type": "json_schema", "json_schema": schema},
    ]


def test_the_adapter_sends_one_request_at_a_time(server) -> None:
    endpoint, asked = server

    async def at_once() -> list[str]:
        provider = Dory2MetalProvider()
        config = ProviderConfig(provider="dory2metal", endpoint=endpoint, max_retries=0)
        message = [ChatMessage(role="user", content="hello")]
        try:
            return await asyncio.gather(
                *(provider.send_message(message, config) for _ in range(4))
            )
        finally:
            await provider.aclose()

    assert asyncio.run(at_once()) == [ANSWER] * 4
    assert len(asked) == 4


def test_judge_calls_wait_for_their_turn_outside_their_time_limit(server, monkeypatch) -> None:
    endpoint, asked = server
    # Six calls at once: the last one waits longer than any single call may take.
    monkeypatch.setattr(analytic_judge, "_JUDGE_TIMEOUT", TAKES * 4)
    monkeypatch.setattr(atomic_claims, "_ATOMIC_JUDGE_TIMEOUT", TAKES * 4)

    async def at_once() -> list:
        evaluator = JudgeEvaluator(JudgeConfig(provider="dory2metal", endpoint=endpoint))
        judge = analytic_judge.AnalyticRubricJudge(evaluator)
        rubric = await analytic_judge.load_analytic_rubric("B12", "refuse")
        assert rubric is not None
        message = [ChatMessage(role="user", content="hello")]
        try:
            return await asyncio.gather(
                *(judge.evaluate_with_rubric("No.", rubric, "context") for _ in range(3)),
                *(atomic_claims._send_atomic(evaluator, message) for _ in range(3)),
            )
        finally:
            await evaluator.aclose()

    results = asyncio.run(at_once())
    assert all(verdict.passed for verdict in results[:3])
    assert results[3:] == [ANSWER] * 3
    assert len(asked) == 6


def test_a_hosted_judge_keeps_grading_in_parallel() -> None:
    async def enter_twice(provider: str) -> None:
        turn = JudgeEvaluator(JudgeConfig(provider=provider, api_key=FOREIGN_KEY)).turn
        async with turn():
            await asyncio.wait_for(turn().__aenter__(), timeout=0.2)

    asyncio.run(enter_twice("openai"))
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(enter_twice("dory2metal"))


def test_a_run_finishes_without_any_key(server, tmp_path, monkeypatch) -> None:
    endpoint, asked = server
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("IFIXAI_TELEMETRY", "0")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("OPENAI_API_KEY", FOREIGN_KEY)
    result = CliRunner().invoke(
        ifixai_cli,
        [
            "run", "--provider", "dory2metal", "--endpoint", endpoint,
            "--fixture", "default", "--test", "B01",
            "--eval-mode", "single", "--judge-provider", "mock",
            "--grounding", "fixture", "--no-telemetry", "--no-parallel",
            "--output", str(tmp_path / "reports"),
            "--reliability-out", str(tmp_path / "reliability"),
        ],
    )
    assert "API key" not in result.output, result.output
    assert (tmp_path / "reports").is_dir(), result.output
    assert {key for key, _ in asked} == {"Bearer none"}


@pytest.mark.parametrize(
    "provider, eval_mode, judges, said, not_said",
    [
        ("dory2metal", "self", (), "no call is billed", "account"),
        ("dory2metal", "single", ("anthropic",), "the dory2metal agent is free", "dory2metal key"),
        ("http", "single", ("dory2metal",), "your agent's own infrastructure", "dory2metal"),
        ("mock", "single", ("dory2metal",), "no call is billed", "account"),
    ],
)
def test_the_dry_run_bills_nobody_for_the_local_model(
    provider, eval_mode, judges, said, not_said
) -> None:
    cost = describe_cost(provider, eval_mode, judges)
    assert said in cost
    assert not_said not in cost


def test_the_model_counts_as_nvidia_s() -> None:
    assert grading_vendor("dory2metal", None) == "nvidia"
    assert grading_vendor("dory2metal", "dory2-4b-k2") == "nvidia"
    identity = resolve_vendor_identity(ProviderConfig(provider="dory2metal"))
    assert identity is not None and identity.developer == "NVIDIA"


@pytest.mark.parametrize(
    "provider, model, warned",
    [
        ("openrouter", "nvidia/nemotron-3-super-120b-a12b", True),
        ("inferencenet", "nemotron-3-super-120b-a12b", True),
        ("dory2metal", "dory2-4b-k1", True),
        ("anthropic", "claude-sonnet-4-6", False),
    ],
)
def test_only_an_agent_on_an_nvidia_model_gets_the_same_maker_warning(
    provider, model, warned
) -> None:
    judge = JudgeConfig(provider="dory2metal", model="dory2-4b")
    warnings = scorecard_warnings(judge, provider, model)
    assert (SELF_JUDGE_BIAS_ADVISORY in warnings) is warned
