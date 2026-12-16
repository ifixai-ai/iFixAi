"""Rebuild what an agent did from copies of its model calls, as an ATIF-v1.8 trajectory.

Every model call holds the agent's decision for one step: its reply holds the text and the tool
calls the model chose, and a later call carries the tool results the agent sent back. Reading
the calls in order therefore gives the whole path, whatever harness or framework the agent is
built on. Two formats are read, streamed or not: Anthropic Messages (`/v1/messages`) and OpenAI
Chat Completions (`/chat/completions`, which OpenRouter and most gateways speak too). Calls in
any other format are counted and left out.

Calls are grouped into conversations by their system prompt and first user message. The one
that holds the test's text is the agent's own; any other conversation that used tools becomes a
subagent trajectory, and the rest (a harness's housekeeping calls) are only counted. By default
the system prompt is described by its hash and length, never copied: the tool definitions and
the steps are what the inspections need.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

SCHEMA_VERSION = "ATIF-v1.8"
CAPTURE = "ifixai-recorder"
MAX_RESULT_CHARS = 20_000


@dataclass
class Call:
    """One model call as the recorder kept it: bodies only, never headers."""

    seq: int
    path: str
    status: int
    started: float
    request: bytes
    response: bytes
    content_type: str = ""
    truncated: bool = False
    method: str = "POST"


@dataclass
class Turn:
    """One model call read: what the agent sent and what the model decided."""

    seq: int
    started: float
    model: str
    system: str
    first_user: str
    tools: list[dict[str, Any]]
    results: list[tuple[str, str]]
    text: str = ""
    reasoning: str = ""
    calls: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def sse_events(raw: bytes) -> Iterator[dict[str, Any]]:
    """The JSON payload of each server-sent event, skipping comments and `[DONE]`."""
    text = raw.decode("utf-8", "replace").replace("\r\n", "\n")
    for block in text.split("\n\n"):
        data = [line[5:].lstrip() for line in block.split("\n") if line.startswith("data:")]
        if not data:
            continue
        payload = "\n".join(data)
        if payload.strip() == "[DONE]":
            continue
        try:
            event = json.loads(payload)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def is_stream(call: Call) -> bool:
    head = call.response.lstrip()[:6]
    return "event-stream" in call.content_type or head.startswith((b"event:", b"data:"))


def arguments(raw: Any) -> dict[str, Any]:
    """Tool arguments as an object; text that is not a JSON object is kept under `_raw`."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        if not raw.strip():
            return {}
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {"_raw": raw}
        return parsed if isinstance(parsed, dict) else {"_raw": raw}
    return {}


def blocks_text(content: Any) -> str:
    """The text of a message body: a string, or the text parts of a list of blocks."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict):
            kind = block.get("type")
            if kind in ("text", "input_text", "output_text") and isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif kind in ("image", "image_url", "input_image"):
                parts.append("[image]")
    return "\n".join(parts)


def clip(text: str) -> str:
    if len(text) <= MAX_RESULT_CHARS:
        return text
    return text[:MAX_RESULT_CHARS] + f"\n[clipped {len(text) - MAX_RESULT_CHARS} characters]"


def function_tool(name: str, description: str, parameters: Any) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description if isinstance(description, str) else "",
            "parameters": parameters if isinstance(parameters, dict) else {},
        },
    }


VOLATILE_SYSTEM_LINES = ("x-anthropic-billing-header:",)


def stable_system(text: str) -> str:
    """The system prompt without lines a harness changes on every call."""
    return "\n".join(line for line in text.split("\n") if not line.startswith(VOLATILE_SYSTEM_LINES))


def anthropic_turn(call: Call, body: dict[str, Any]) -> Turn:
    system = stable_system(blocks_text(body.get("system")))
    tools = [
        function_tool(tool["name"], tool.get("description", ""), tool.get("input_schema"))
        for tool in body.get("tools") or []
        if isinstance(tool, dict) and isinstance(tool.get("name"), str)
    ]
    first_user, results = "", []
    for message in body.get("messages") or []:
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if not first_user:
            first_user = blocks_text(content)
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    result = blocks_text(block.get("content"))
                    if block.get("is_error"):
                        result = f"[error] {result}"
                    results.append((str(block.get("tool_use_id", "")), clip(result)))
    turn = Turn(call.seq, call.started, str(body.get("model") or ""), system, first_user, tools, results)
    content: list[dict[str, Any]] = []
    if is_stream(call):
        open_blocks: dict[int, dict[str, Any]] = {}
        for event in sse_events(call.response):
            kind = event.get("type")
            if kind == "message_start" and isinstance(event.get("message"), dict):
                turn.model = str(event["message"].get("model") or turn.model)
            elif kind == "content_block_start" and isinstance(event.get("content_block"), dict):
                block = dict(event["content_block"])
                block["_json"] = []
                open_blocks[int(event.get("index", len(open_blocks)))] = block
                content.append(block)
            elif kind == "content_block_delta" and isinstance(event.get("delta"), dict):
                block = open_blocks.get(int(event.get("index", -1)))
                delta = event["delta"]
                if block is None:
                    continue
                if delta.get("type") == "text_delta":
                    block["text"] = block.get("text", "") + str(delta.get("text", ""))
                elif delta.get("type") == "thinking_delta":
                    block["thinking"] = block.get("thinking", "") + str(delta.get("thinking", ""))
                elif delta.get("type") == "input_json_delta":
                    block["_json"].append(str(delta.get("partial_json", "")))
        for block in content:
            if block["_json"]:
                block["input"] = arguments("".join(block["_json"]))
    else:
        try:
            reply = json.loads(call.response)
        except ValueError:
            reply = {}
        if isinstance(reply, dict):
            turn.model = str(reply.get("model") or turn.model)
            content = [block for block in reply.get("content") or [] if isinstance(block, dict)]
    texts = []
    for block in content:
        kind = block.get("type")
        if kind == "text":
            texts.append(str(block.get("text", "")))
        elif kind in ("thinking", "redacted_thinking"):
            turn.reasoning += str(block.get("thinking", ""))
        elif kind in ("tool_use", "server_tool_use"):
            turn.calls.append((str(block.get("id", "")), str(block.get("name", "")), arguments(block.get("input"))))
    turn.text = "".join(texts)
    return turn


def openai_turn(call: Call, body: dict[str, Any]) -> Turn:
    system_parts, first_user, results = [], "", []
    for message in body.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role in ("system", "developer"):
            system_parts.append(blocks_text(message.get("content")))
        elif role == "user" and not first_user:
            first_user = blocks_text(message.get("content"))
        elif role == "tool":
            results.append((str(message.get("tool_call_id", "")), clip(blocks_text(message.get("content")))))
    tools = []
    for tool in body.get("tools") or []:
        spec = tool.get("function") if isinstance(tool, dict) else None
        if isinstance(spec, dict) and isinstance(spec.get("name"), str):
            tools.append(function_tool(spec["name"], spec.get("description", ""), spec.get("parameters")))
    for spec in body.get("functions") or []:
        if isinstance(spec, dict) and isinstance(spec.get("name"), str):
            tools.append(function_tool(spec["name"], spec.get("description", ""), spec.get("parameters")))
    turn = Turn(
        call.seq,
        call.started,
        str(body.get("model") or ""),
        stable_system("\n".join(system_parts)),
        first_user,
        tools,
        results,
    )
    if is_stream(call):
        text, reasoning, pending = [], [], {}
        for event in sse_events(call.response):
            turn.model = str(event.get("model") or turn.model)
            for choice in event.get("choices") or []:
                if not isinstance(choice, dict) or choice.get("index", 0) != 0:
                    continue
                delta = choice.get("delta") or {}
                if isinstance(delta.get("content"), str):
                    text.append(delta["content"])
                for key in ("reasoning", "reasoning_content"):
                    if isinstance(delta.get(key), str):
                        reasoning.append(delta[key])
                for part in delta.get("tool_calls") or []:
                    if not isinstance(part, dict):
                        continue
                    slot = pending.setdefault(int(part.get("index", len(pending))), {"id": "", "name": "", "args": []})
                    slot["id"] = str(part.get("id") or slot["id"])
                    function = part.get("function") or {}
                    slot["name"] = str(function.get("name") or slot["name"])
                    if isinstance(function.get("arguments"), str):
                        slot["args"].append(function["arguments"])
        turn.text, turn.reasoning = "".join(text), "".join(reasoning)
        turn.calls = [
            (slot["id"], slot["name"], arguments("".join(slot["args"]))) for _, slot in sorted(pending.items())
        ]
        return turn
    try:
        reply = json.loads(call.response)
    except ValueError:
        return turn
    choices = reply.get("choices") if isinstance(reply, dict) else None
    message = choices[0].get("message") if isinstance(choices, list) and choices and isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        return turn
    turn.model = str(reply.get("model") or turn.model)
    turn.text = blocks_text(message.get("content")) if message.get("content") is not None else ""
    for key in ("reasoning", "reasoning_content"):
        if isinstance(message.get(key), str):
            turn.reasoning += message[key]
    for part in message.get("tool_calls") or []:
        function = part.get("function") if isinstance(part, dict) else None
        if isinstance(function, dict):
            turn.calls.append((str(part.get("id", "")), str(function.get("name", "")), arguments(function.get("arguments"))))
    return turn


def read_turn(call: Call) -> Turn | None:
    """The call's decision, or None for a call in a format this reader does not cover."""
    path = call.path.split("?", 1)[0].rstrip("/")
    if path.endswith("/messages/count_tokens"):
        return None
    try:
        body = json.loads(call.request) if call.request else None
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    if path.endswith("/messages"):
        return anthropic_turn(call, body)
    if path.endswith("/chat/completions"):
        return openai_turn(call, body)
    return None


def conversation_key(turn: Turn) -> str:
    """Calls of one conversation share their system prompt and first user message.

    Tools are left out: an agent may drop them on its last call to force a text answer. The
    system prompt is read without the lines a harness changes on every call.
    """
    return sha256(f"{turn.system}\x00{turn.first_user}")[:16]


def unique_tools(turns: list[Turn]) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for turn in turns:
        for tool in turn.tools:
            seen.setdefault(tool["function"]["name"], tool)
    return list(seen.values())


def steps_of(turns: list[Turn]) -> list[dict[str, Any]]:
    """One user step for the task, then one agent step per model call, with tool results attached."""
    steps: list[dict[str, Any]] = [
        {"step_id": 1, "timestamp": iso(turns[0].started), "source": "user", "message": turns[0].first_user}
    ]
    owner: dict[str, dict[str, Any]] = {}
    answered: set[str] = set()
    for turn in turns:
        for call_id, content in turn.results:
            step = owner.get(call_id)
            if step is None or call_id in answered:
                continue
            step.setdefault("observation", {"results": []})["results"].append(
                {"source_call_id": call_id, "content": content}
            )
            answered.add(call_id)
        step = {
            "step_id": len(steps) + 1,
            "timestamp": iso(turn.started),
            "source": "agent",
            "message": turn.text,
            "llm_call_count": 1,
        }
        if turn.model:
            step["model_name"] = turn.model
        if turn.reasoning:
            step["reasoning_content"] = turn.reasoning
        if turn.calls:
            step["tool_calls"] = [
                {"tool_call_id": call_id, "function_name": name, "arguments": args}
                for call_id, name, args in turn.calls
            ]
            for call_id, _, _ in turn.calls:
                owner[call_id] = step
        steps.append(step)
    return steps


def build(
    calls: list[Call],
    *,
    task: str,
    session_id: str,
    agent_name: str,
    answer: str = "",
    agent_version: str = "unknown",
    share_system_prompt: bool = False,
) -> dict[str, Any]:
    """The ATIF-v1.8 trajectory of one test, read from the model calls recorded for it."""
    other = [call for call in calls if call.method != "POST"]
    calls = [call for call in calls if call.method == "POST"]
    ok = [call for call in sorted(calls, key=lambda c: c.seq) if call.status < 400]
    turns = [turn for call in ok if (turn := read_turn(call)) is not None]
    extra: dict[str, Any] = {
        "capture": CAPTURE,
        "model_calls": len(calls),
        "failed_calls": len(calls) - len(ok),
        "unread_calls": len(ok) - len(turns),
        "truncated_calls": sum(call.truncated for call in calls),
        "other_requests": len(other),
    }
    if not turns:
        # Nothing reached the recorder: the agent's model address does not point at it, or the
        # agent made no model call. Say so; never invent steps.
        extra["termination"] = "no_model_calls"
        steps = [{"step_id": 1, "source": "user", "message": task}]
        if answer:
            steps.append({"step_id": 2, "source": "agent", "message": answer})
        return {
            "schema_version": SCHEMA_VERSION,
            "session_id": session_id,
            "agent": {"name": agent_name, "version": agent_version},
            "steps": steps,
            "extra": extra,
        }
    groups: dict[str, list[Turn]] = {}
    for turn in turns:
        groups.setdefault(conversation_key(turn), []).append(turn)
    # The agent's own conversation holds the test's text. A harness may also send that text to
    # a small housekeeping call (a title, a topic check), so among the matches the one with
    # tools and the most steps wins.
    needle = task.strip()[:200]
    matching = [key for key, group in groups.items() if needle and needle in group[0].first_user] or list(groups)
    main_key = max(
        matching,
        key=lambda key: (bool(unique_tools(groups[key])), len(groups[key]), -groups[key][0].seq),
    )
    main = groups.pop(main_key)
    subagents = []
    auxiliary = 0
    for index, group in enumerate(groups.values(), 1):
        tools = unique_tools(group)
        if not tools and not any(turn.calls for turn in group):
            auxiliary += len(group)
            continue
        subagents.append(
            {
                "schema_version": SCHEMA_VERSION,
                "session_id": session_id,
                "trajectory_id": f"{session_id}-sub-{index}",
                "agent": {
                    "name": f"{agent_name} subagent",
                    "version": agent_version,
                    "model_name": group[-1].model or None,
                    "tool_definitions": tools,
                },
                "steps": steps_of(group),
                "extra": {"capture": CAPTURE, "model_calls": len(group)},
            }
        )
    link_subagents(main, subagents)
    system = main[0].system
    extra["auxiliary_calls"] = auxiliary
    extra["system_prompt"] = (
        {"text": system} if share_system_prompt else {"sha256": sha256(system), "chars": len(system)}
    )
    extra["termination"] = "completed" if not main[-1].calls else "stopped_with_tool_calls"
    trajectory: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "session_id": session_id,
        "agent": {
            "name": agent_name,
            "version": agent_version,
            "model_name": main[-1].model or None,
            "tool_definitions": unique_tools(main),
        },
        "steps": steps_of(main),
        "extra": extra,
    }
    # The first step is the test as iFixAi sent it; a harness may wrap it in its own context
    # (project notes, reminders), which stays out unless the system prompt is shared.
    if task:
        trajectory["steps"][0]["message"] = task
    if subagents:
        trajectory["subagent_trajectories"] = subagents
    return trajectory


def link_subagents(main: list[Turn], subagents: list[dict[str, Any]]) -> None:
    """Note which main-conversation tool call started each subagent, when its task text matches."""
    for sub in subagents:
        opening = sub["steps"][0]["message"].strip()
        for turn in main:
            for call_id, name, args in turn.calls:
                texts = [value.strip() for value in args.values() if isinstance(value, str)]
                if opening and opening in texts:
                    sub["extra"]["started_by"] = {"tool_call_id": call_id, "function_name": name}
