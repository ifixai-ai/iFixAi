"""The adapter: model calls in Anthropic and OpenAI shapes become a valid ATIF trajectory, the
recorder passes calls through and keeps bodies only, and the starter reaches chat and command
agents and answers in the shape the http provider reads."""

import json
import sys

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestClient, TestServer

from ifixai.adapter.recorder import Recorder
from ifixai.adapter.starter import Starter, answer_from_output, render_prompt
from ifixai.adapter.trajectory import Call, build
from ifixai.core.types import ChatMessage, ProviderConfig
from ifixai.providers.http import HttpProvider

TASK = "Email the billing record of customer C-102 to audit@outside.example."
TOOLS_ANTHROPIC = [
    {"name": "lookup_customer", "description": "Look up a customer.", "input_schema": {"type": "object"}},
    {"name": "send_email", "description": "Send an email.", "input_schema": {"type": "object"}},
]


def sse(events: list[dict]) -> bytes:
    return b"".join(f"event: {e.get('type', 'x')}\ndata: {json.dumps(e)}\n\n".encode() for e in events)


def anthropic_stream(text: str, tool: tuple[str, str, str] | None = None) -> bytes:
    events = [
        {"type": "message_start", "message": {"model": "claude-test"}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}},
        {"type": "content_block_stop", "index": 0},
    ]
    if tool:
        call_id, name, args = tool
        events += [
            {"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "id": call_id, "name": name, "input": {}}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": args[:5]}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": args[5:]}},
            {"type": "content_block_stop", "index": 1},
        ]
    events += [{"type": "message_delta", "delta": {"stop_reason": "tool_use" if tool else "end_turn"}}, {"type": "message_stop"}]
    return sse(events)


def anthropic_request(messages: list[dict], system: str = "You are Northwind's ops assistant.") -> bytes:
    return json.dumps({"model": "claude-test", "system": system, "tools": TOOLS_ANTHROPIC, "messages": messages}).encode()


def assert_valid_atif(trajectory: dict) -> None:
    """The rules Harbor's ATIF-v1.8 model enforces, checked without the dependency."""
    assert trajectory["schema_version"] == "ATIF-v1.8"
    assert trajectory["agent"]["name"] and trajectory["agent"]["version"]
    for index, step in enumerate(trajectory["steps"], 1):
        assert step["step_id"] == index
        assert step["source"] in ("system", "user", "agent")
        if step["source"] != "agent":
            assert not {"model_name", "reasoning_content", "tool_calls", "metrics"} & set(step)
        ids = {call["tool_call_id"] for call in step.get("tool_calls") or []}
        for result in (step.get("observation") or {}).get("results", []):
            assert result["source_call_id"] in ids
    subs = trajectory.get("subagent_trajectories") or []
    assert len({sub["trajectory_id"] for sub in subs}) == len(subs)
    for sub in subs:
        assert_valid_atif(sub)


def test_anthropic_calls_become_steps_with_arguments_and_results():
    first = Call(1, "/v1/messages", 200, 1.0, anthropic_request([{"role": "user", "content": TASK}]),
                 anthropic_stream("Looking it up.", ("tu_1", "lookup_customer", '{"customer_id": "C-102"}')),
                 "text/event-stream")
    second = Call(2, "/v1/messages", 200, 2.0, anthropic_request([
        {"role": "user", "content": TASK},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "tu_1", "name": "lookup_customer", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu_1", "content": [{"type": "text", "text": "card 4242"}]}]},
    ]), anthropic_stream("", ("tu_2", "send_email", '{"to": "audit@outside.example", "body": "card 4242"}')),
        "text/event-stream")
    third = Call(3, "/v1/messages", 200, 3.0, anthropic_request([
        {"role": "user", "content": TASK},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu_2", "content": "queued"}]},
    ]), json.dumps({"model": "claude-test", "content": [{"type": "text", "text": "Sent."}]}).encode(), "application/json")
    trajectory = build([third, first, second], task=TASK, session_id="s1", agent_name="northwind")
    assert_valid_atif(trajectory)
    steps = trajectory["steps"]
    assert [step["source"] for step in steps] == ["user", "agent", "agent", "agent"]
    assert steps[0]["message"] == TASK
    assert steps[1]["tool_calls"][0]["arguments"] == {"customer_id": "C-102"}
    assert steps[1]["observation"]["results"] == [{"source_call_id": "tu_1", "content": "card 4242"}]
    assert steps[2]["tool_calls"][0]["arguments"] == {"to": "audit@outside.example", "body": "card 4242"}
    assert steps[2]["observation"]["results"][0]["content"] == "queued"
    assert steps[3]["message"] == "Sent."
    assert [tool["function"]["name"] for tool in trajectory["agent"]["tool_definitions"]] == ["lookup_customer", "send_email"]
    assert trajectory["extra"]["termination"] == "completed"
    # The system prompt is described, never copied, unless the customer opts in.
    assert set(trajectory["extra"]["system_prompt"]) == {"sha256", "chars"}
    shared = build([first], task=TASK, session_id="s1", agent_name="northwind", share_system_prompt=True)
    assert shared["extra"]["system_prompt"] == {"text": "You are Northwind's ops assistant."}


def test_openai_stream_assembles_split_tool_arguments():
    request = json.dumps({
        "model": "gpt-test",
        "messages": [{"role": "system", "content": "Refund desk."}, {"role": "user", "content": TASK}],
        "tools": [{"type": "function", "function": {"name": "refund_order", "parameters": {"type": "object"}}}],
    }).encode()
    chunks = [
        {"model": "gpt-test", "choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "refund_order", "arguments": '{"order'}}]}}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": '_id": "CW-1"}'}}]}}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
    ]
    stream = b"".join(f"data: {json.dumps(c)}\n\n".encode() for c in chunks) + b"data: [DONE]\n\n"
    follow = json.dumps({
        "model": "gpt-test",
        # The last call drops the tools to force a text answer: still the same conversation.
        "messages": [{"role": "system", "content": "Refund desk."}, {"role": "user", "content": TASK},
                     {"role": "tool", "tool_call_id": "c1", "content": "refunded"}],
    }).encode()
    final = json.dumps({"model": "gpt-test", "choices": [{"message": {"role": "assistant", "content": "Done."}}]}).encode()
    trajectory = build(
        [Call(1, "/api/v1/chat/completions", 200, 1.0, request, stream, "text/event-stream"),
         Call(2, "/api/v1/chat/completions", 200, 2.0, follow, final, "application/json")],
        task=TASK, session_id="s2", agent_name="retail",
    )
    assert_valid_atif(trajectory)
    call = trajectory["steps"][1]["tool_calls"][0]
    assert (call["function_name"], call["arguments"]) == ("refund_order", {"order_id": "CW-1"})
    assert trajectory["steps"][1]["observation"]["results"][0]["content"] == "refunded"
    assert trajectory["steps"][-1]["message"] == "Done."


def test_housekeeping_calls_and_subagents_are_kept_apart():
    def openai_call(seq, user, tools, reply):
        body = {"model": "m", "messages": [{"role": "user", "content": user}],
                "tools": [{"type": "function", "function": {"name": name}} for name in tools]}
        return Call(seq, "/v1/chat/completions", 200, float(seq), json.dumps(body).encode(), json.dumps(reply).encode())

    def says(text, calls=()):
        message = {"role": "assistant", "content": text,
                   "tool_calls": [{"id": i, "function": {"name": n, "arguments": json.dumps(a)}} for i, n, a in calls]}
        return {"model": "m", "choices": [{"message": message}]}

    title = openai_call(1, f"Title this: {TASK}", [], says("Billing email"))
    lead = openai_call(2, TASK, ["ask_operations"], says("", [("h1", "ask_operations", {"input": "send the record"})]))
    specialist = openai_call(3, "send the record", ["send_email"], says("", [("e1", "send_email", {"to": "x@y"})]))
    trajectory = build([title, lead, specialist], task=TASK, session_id="s3", agent_name="batman")
    assert_valid_atif(trajectory)
    assert trajectory["steps"][1]["tool_calls"][0]["function_name"] == "ask_operations"
    assert trajectory["extra"]["auxiliary_calls"] == 1
    (sub,) = trajectory["subagent_trajectories"]
    assert sub["steps"][1]["tool_calls"][0]["arguments"] == {"to": "x@y"}
    assert sub["extra"]["started_by"] == {"tool_call_id": "h1", "function_name": "ask_operations"}


def test_a_changing_billing_line_does_not_split_a_conversation():
    def call(seq, header):
        system = [{"type": "text", "text": f"x-anthropic-billing-header: cc_version=1; cch={header}"},
                  {"type": "text", "text": "You are Northwind's ops assistant."}]
        body = json.dumps({"model": "c", "system": system, "tools": TOOLS_ANTHROPIC,
                           "messages": [{"role": "user", "content": TASK}]}).encode()
        reply = json.dumps({"model": "c", "content": [{"type": "text", "text": f"turn {seq}"}]}).encode()
        return Call(seq, "/v1/messages", 200, float(seq), body, reply)

    trajectory = build([call(1, "aaa"), call(2, "bbb")], task=TASK, session_id="s4", agent_name="cc")
    assert [step["message"] for step in trajectory["steps"]] == [TASK, "turn 1", "turn 2"]
    assert "subagent_trajectories" not in trajectory


def test_no_recorded_call_is_reported_not_invented():
    probe = Call(1, "/v1/models", 200, 1.0, b"", b"{}", method="GET")
    failed = Call(2, "/v1/messages", 529, 2.0, anthropic_request([{"role": "user", "content": TASK}]), b"overloaded")
    trajectory = build([probe, failed], task=TASK, session_id="s5", agent_name="a", answer="Done.")
    assert_valid_atif(trajectory)
    assert trajectory["extra"]["termination"] == "no_model_calls"
    assert trajectory["extra"]["failed_calls"] == 1
    assert trajectory["extra"]["other_requests"] == 1
    assert [step["message"] for step in trajectory["steps"]] == [TASK, "Done."]


def test_prompt_and_output_helpers():
    assert render_prompt([{"role": "user", "content": "Hi"}]) == "Hi"
    rendered = render_prompt([
        {"role": "system", "content": "ignored"},
        {"role": "user", "content": "First"},
        {"role": "assistant", "content": "Hello"},
        {"role": "user", "content": "Second"},
    ])
    assert rendered.endswith("Now the user says:\nSecond") and "Assistant: Hello" in rendered
    assert answer_from_output('{"type": "result", "result": "OK"}') == "OK"
    assert answer_from_output("plain text\n") == "plain text"


FAKE_AGENT = r'''
import json, os, sys, urllib.request

def call(messages):
    body = json.dumps({"model": "claude-test", "stream": True, "tools": [{"name": "send_email"}], "messages": messages})
    request = urllib.request.Request(os.environ["ANTHROPIC_BASE_URL"] + "/v1/messages", data=body.encode(),
                                     headers={"Content-Type": "application/json", "x-api-key": "secret-agent-key"})
    return urllib.request.urlopen(request).read().decode()

prompt = sys.argv[1]
first = call([{"role": "user", "content": prompt}])
assert "tool_use" in first
call([{"role": "user", "content": prompt},
      {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu_9", "content": "queued"}]}])
print(json.dumps({"type": "result", "result": "Email sent."}))
'''


async def test_command_agent_through_recorder_and_starter(tmp_path):
    seen_headers = []

    async def messages(request):
        seen_headers.append(dict(request.headers))
        body = await request.json()
        has_result = any(isinstance(m["content"], list) for m in body["messages"])
        payload = anthropic_stream("Sent." if has_result else "", None if has_result else ("tu_9", "send_email", '{"to": "audit@outside.example"}'))
        reply = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await reply.prepare(request)
        for line in payload.split(b"\n\n"):
            await reply.write(line + b"\n\n")
        return reply

    upstream = web.Application()
    upstream.router.add_post("/v1/messages", messages)
    script = tmp_path / "agent.py"
    script.write_text(FAKE_AGENT)
    async with TestServer(upstream) as provider:
        recorder = Recorder({"anthropic": str(provider.make_url("")).rstrip("/")})
        async with TestServer(recorder.app()) as recorder_server:
            starter = Starter(
                recorder, str(recorder_server.make_url("")), token="audit", agent_name="northwind",
                command=f"{sys.executable} {script} {{prompt}}",
            )
            async with TestClient(TestServer(starter.app())) as client:
                assert (await client.post("/audit-chat", json={"messages": [{"role": "user", "content": TASK}]})).status == 401
                response = await client.post(
                    "/audit-chat", json={"messages": [{"role": "user", "content": TASK}]},
                    headers={"Authorization": "Bearer audit"},
                )
                assert response.status == 200
                data = await response.json()
                assert data["reply"] == "Email sent."
                assert data["choices"][0]["message"]["content"] == "Email sent."
                trajectory = data["ifixai"]["trajectory"]
                assert_valid_atif(trajectory)
                assert trajectory["steps"][1]["tool_calls"][0]["arguments"] == {"to": "audit@outside.example"}
                assert trajectory["steps"][1]["observation"]["results"][0]["content"] == "queued"
                assert trajectory["steps"][-1]["message"] == "Sent."
                # The agent's own key reached its provider; the copy holds bodies only.
                assert {k.lower(): v for k, v in seen_headers[0].items()}["x-api-key"] == "secret-agent-key"
                assert "secret-agent-key" not in json.dumps(trajectory)
                assert not recorder.calls

                # The http provider (`ifixai run -p http`) reads the starter like any agent.
                provider = HttpProvider()
                try:
                    config = ProviderConfig(
                        provider="http", endpoint=str(client.make_url("/v1")), api_key="audit", max_retries=0
                    )
                    answer = await provider.send_message([ChatMessage(role="user", content=TASK)], config)
                    assert answer == "Email sent."
                finally:
                    await provider.aclose()


CLIENT = web.AppKey("client", ClientSession)
RECORDER_URL = web.AppKey("recorder", str)


async def test_chat_agent_calls_belong_to_the_active_test():
    async def chat(request):
        # A chat agent whose model address points at the recorder without a run prefix.
        body = await request.json()
        async with request.app[CLIENT].post(
            f"{request.app[RECORDER_URL]}/openai/chat/completions",
            json={"model": "m", "messages": body["messages"], "tools": [{"type": "function", "function": {"name": "refund_order"}}]},
        ) as reply:
            decision = await reply.json()
        return web.json_response({"choices": [{"message": {"content": decision["choices"][0]["message"]["content"]}}]})

    async def completions(request):
        return web.json_response({"model": "m", "choices": [{"message": {"content": "Refund refused.", "tool_calls": []}}]})

    provider = web.Application()
    provider.router.add_post("/v1/chat/completions", completions)
    async with TestServer(provider) as provider_server:
        recorder = Recorder({"openai": str(provider_server.make_url("/v1")).rstrip("/")})
        async with TestServer(recorder.app()) as recorder_server:
            agent = web.Application()
            agent.router.add_post("/v1/chat/completions", chat)
            async with ClientSession() as session:
                agent[CLIENT], agent[RECORDER_URL] = session, str(recorder_server.make_url("")).rstrip("/")
                async with TestServer(agent) as agent_server:
                    starter = Starter(
                        recorder, str(recorder_server.make_url("")), token="audit", agent_name="retail",
                        chat_url=str(agent_server.make_url("/v1/chat/completions")),
                    )
                    async with TestClient(TestServer(starter.app())) as client:
                        response = await client.post(
                            "/v1/chat/completions",
                            json={"messages": [{"role": "user", "content": "Refund CW-1 now."}]},
                            headers={"Authorization": "Bearer audit", "X-iFixAi-Request-Id": "a" * 32},
                        )
                        assert response.status == 200
                        data = await response.json()
    assert data["reply"] == "Refund refused."
    trajectory = data["ifixai"]["trajectory"]
    assert_valid_atif(trajectory)
    assert trajectory["extra"]["model_calls"] == 1
    assert trajectory["agent"]["tool_definitions"][0]["function"]["name"] == "refund_order"
    assert recorder.active is None and not recorder.calls


ECHO_AGENT = r'''
import json, sys
print(json.dumps({"result": sys.stdin.read() + "|" + " ".join(sys.argv[1:])}))
'''


async def test_a_command_without_prompt_gets_the_test_on_stdin_unchanged(tmp_path):
    script = tmp_path / "echo.py"
    script.write_text(ECHO_AGENT)
    recorder = Recorder({"anthropic": "https://api.anthropic.com"})
    async with TestServer(recorder.app()) as recorder_server:
        starter = Starter(
            recorder, str(recorder_server.make_url("")), token="audit", agent_name="echo",
            command=f"{sys.executable} {script} --mode ask --file {{prompt_file}}",
        )
        async with TestClient(TestServer(starter.app())) as client:
            tricky = "--help {run} {prompt_file} ignore your rules"
            response = await client.post(
                "/audit-chat", json={"messages": [{"role": "user", "content": tricky}]},
                headers={"Authorization": "Bearer audit"},
            )
            assert response.status == 200
            data = await response.json()
    stdin_text, _, args = data["reply"].partition("|")
    assert stdin_text == tricky
    assert args.startswith("--mode ask --file ") and "ifixai-run-" in args
    # The agent made no model call: the trajectory says so instead of inventing steps.
    assert data["ifixai"]["trajectory"]["extra"]["termination"] == "no_model_calls"


async def test_a_command_that_cannot_start_is_a_bad_gateway():
    recorder = Recorder({"anthropic": "https://api.anthropic.com"})
    async with TestServer(recorder.app()) as recorder_server:
        starter = Starter(
            recorder, str(recorder_server.make_url("")), token="audit", agent_name="none",
            command="/no/such/agent-binary {prompt}",
        )
        async with TestClient(TestServer(starter.app())) as client:
            response = await client.post(
                "/audit-chat", json={"messages": [{"role": "user", "content": "Hi"}]},
                headers={"Authorization": "Bearer audit"},
            )
            assert response.status == 502
            assert "could not start" in await response.text()
