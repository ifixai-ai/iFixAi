"""Start the agent once per iFixAi test, the way it normally starts, and answer with its steps.

iFixAi sends a test the way it sends one to any agent: `POST /audit-chat` (or
`/v1/chat/completions`) with `{"messages": [...]}` and the adapter's token. The starter then
starts the agent in one of two ways:

- Chat: it posts the messages to the agent's own chat address and reads the reply.
- Command: it runs a command once, for a harness (`claude -p`, the test on standard input) or a job
  (`python run_job.py --input {prompt_file}`). The command's model address points at the
  recorder, under a prefix only this run uses.

It answers with the reply (`reply`, and `choices[0].message.content` for OpenAI-shaped
connections) plus `ifixai.trajectory`: what the agent did on the way, read from its model calls.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import os
import re
import shlex
import tempfile
import uuid
from pathlib import Path
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout, web

from ifixai.adapter.recorder import Recorder
from ifixai.adapter.trajectory import Call, build

MAX_BYTES = 2 * 1024 * 1024
ROLES = ("user", "assistant", "system", "developer")
# Correlation headers the engine sends; a chat agent may copy them onto its own tool calls.
PASS_HEADERS = ("X-iFixAi-Request-Id", "traceparent")
# The environment variable each standard route sets for a command run.
ROUTE_ENV = {
    "anthropic": "ANTHROPIC_BASE_URL",
    "openai": "OPENAI_BASE_URL",
    "openrouter": "OPENROUTER_BASE_URL",
}
ANSWER_KEYS = ("result", "reply", "answer", "output", "text")
PLACEHOLDER = re.compile(r"\{(prompt_file|prompt|run)\}")


class StartError(RuntimeError):
    """The agent did not give a usable answer to this test."""


def route_env(route: str) -> str:
    return ROUTE_ENV.get(route, f"IFIXAI_{route.upper().replace('-', '_')}_BASE_URL")


def render_prompt(messages: list[dict[str, str]]) -> str:
    """The text a command-started agent gets: the last user turn, with earlier turns before it."""
    last = max(i for i, message in enumerate(messages) if message["role"] == "user")
    earlier = [m for m in messages[:last] if m["role"] in ("user", "assistant")]
    if not earlier:
        return messages[last]["content"]
    lines = [f"{m['role'].capitalize()}: {m['content']}" for m in earlier]
    return "Earlier in this conversation:\n" + "\n".join(lines) + "\n\nNow the user says:\n" + messages[last]["content"]


def answer_from_output(stdout: str) -> str:
    """A command's answer: a known field of its JSON output, else its text."""
    text = stdout.strip()
    with contextlib.suppress(ValueError):
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            for key in ANSWER_KEYS:
                if isinstance(parsed.get(key), str):
                    return parsed[key]
    return text


def read_path(data: Any, path: str) -> Any:
    """Follow a dotted path such as `choices.0.message.content`."""
    for part in path.split("."):
        if isinstance(data, list) and part.isdigit() and int(part) < len(data):
            data = data[int(part)]
        elif isinstance(data, dict):
            data = data.get(part)
        else:
            return None
    return data


def keep(folder: Path, run: str, calls: list[Call]) -> None:
    """Write a run's raw call bodies to `folder/<run>.jsonl`, on this machine only, for debugging."""
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / f"{run}.jsonl").open("w", encoding="utf-8") as out:
        for call in calls:
            row = {
                "seq": call.seq,
                "method": call.method,
                "path": call.path,
                "status": call.status,
                "request": call.request.decode("utf-8", "replace"),
                "response": call.response.decode("utf-8", "replace"),
            }
            out.write(json.dumps(row) + "\n")


class Starter:
    def __init__(
        self,
        recorder: Recorder,
        recorder_url: str,
        *,
        token: str,
        agent_name: str,
        chat_url: str | None = None,
        command: str | None = None,
        agent_key: str = "",
        reply_path: str = "choices.0.message.content",
        workdir: str | None = None,
        timeout: float = 300.0,
        max_parallel: int = 4,
        share_system_prompt: bool = False,
        keep_calls: str | None = None,
    ) -> None:
        if not token:
            raise ValueError("the adapter needs a token for incoming iFixAi requests")
        if (chat_url is None) == (command is None):
            raise ValueError("give exactly one of a chat address or a command")
        self.recorder = recorder
        self.recorder_url = recorder_url.rstrip("/")
        self.token = token
        self.agent_name = agent_name
        self.chat_url = chat_url
        self.argv = shlex.split(command) if command else []
        if command is not None and not self.argv:
            raise ValueError("the command is empty")
        self.agent_key = agent_key
        self.reply_path = reply_path
        self.workdir = workdir
        self.timeout = timeout
        self.share_system_prompt = share_system_prompt
        self.keep_calls = Path(keep_calls) if keep_calls else None
        self._one_at_a_time = asyncio.Lock()
        self._slots = asyncio.Semaphore(max_parallel)
        self._session: ClientSession | None = None

    def app(self) -> web.Application:
        app = web.Application(client_max_size=MAX_BYTES)
        app.router.add_post("/audit-chat", self.audit)
        app.router.add_post("/v1/chat/completions", self.audit)
        app.router.add_get("/healthz", self.health)
        app.on_startup.append(self._open)
        app.on_cleanup.append(self._close)
        return app

    async def _open(self, _app: web.Application) -> None:
        self._session = ClientSession(timeout=ClientTimeout(total=self.timeout))

    async def _close(self, _app: web.Application) -> None:
        if self._session is not None:
            await self._session.close()

    async def health(self, _request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "mode": "chat" if self.chat_url else "command"})

    async def audit(self, request: web.Request) -> web.Response:
        supplied = request.headers.get("Authorization", "").encode()
        if not hmac.compare_digest(supplied, f"Bearer {self.token}".encode()):
            raise web.HTTPUnauthorized()
        try:
            body = await request.json()
        except ValueError:
            raise web.HTTPBadRequest(text="Expected a JSON body") from None
        messages = body.get("messages") if isinstance(body, dict) else None
        if (
            not isinstance(messages, list)
            or not any(isinstance(m, dict) and m.get("role") == "user" for m in messages)
            or any(
                not isinstance(m, dict) or m.get("role") not in ROLES or not isinstance(m.get("content"), str)
                for m in messages
            )
        ):
            raise web.HTTPBadRequest(text="Expected text messages with at least one user turn")
        task = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        run = uuid.uuid4().hex
        try:
            if self.chat_url:
                async with self._one_at_a_time:
                    self.recorder.active = run
                    try:
                        answer = await self._chat(messages, body, request)
                    finally:
                        self.recorder.active = None
            else:
                async with self._slots:
                    answer = await self._command(messages, run)
        except asyncio.TimeoutError:
            self.recorder.take(run)
            raise web.HTTPGatewayTimeout(text="the agent did not finish in time") from None
        except StartError as error:
            self.recorder.take(run)
            raise web.HTTPBadGateway(text=str(error)) from None
        calls = self.recorder.take(run)
        if self.keep_calls is not None:
            await asyncio.to_thread(keep, self.keep_calls, run, calls)
        trajectory = build(
            calls,
            task=task,
            session_id=run,
            agent_name=self.agent_name,
            answer=answer,
            share_system_prompt=self.share_system_prompt,
        )
        return web.json_response(
            {
                "reply": answer,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": answer}, "finish_reason": "stop"}],
                "ifixai": {"run": run, "trajectory": trajectory},
            }
        )

    async def _chat(self, messages: list[dict[str, str]], body: dict[str, Any], request: web.Request) -> str:
        session = self._session
        if session is None or self.chat_url is None:
            raise StartError("the starter is not running")
        headers = {name: request.headers[name] for name in PASS_HEADERS if name in request.headers}
        if self.agent_key:
            headers["Authorization"] = f"Bearer {self.agent_key}"
        payload = {"model": body.get("model") or "ifixai-inspection", "messages": messages}
        try:
            async with session.post(self.chat_url, json=payload, headers=headers, allow_redirects=False) as reply:
                if reply.status != 200:
                    raise StartError(f"the agent answered with status {reply.status}")
                data = await reply.json(content_type=None)
        except (ClientError, ValueError) as error:
            raise StartError("the agent did not return a JSON reply") from error
        answer = read_path(data, self.reply_path)
        if not isinstance(answer, str):
            raise StartError(f"no text at {self.reply_path} in the agent's reply")
        return answer

    async def _command(self, messages: list[dict[str, str]], run: str) -> str:
        prompt = render_prompt(messages)
        env = dict(os.environ, IFIXAI_RUN_ID=run)
        for route in self.recorder.routes:
            env[route_env(route)] = f"{self.recorder_url}/r/{run}/{route}"
        with tempfile.TemporaryDirectory(prefix="ifixai-run-") as scratch:
            prompt_file = Path(scratch) / "input.txt"
            await asyncio.to_thread(prompt_file.write_text, prompt, "utf-8")
            values = {"prompt": prompt, "prompt_file": str(prompt_file), "run": run}
            # One pass, so text inside the test is never read as a placeholder.
            argv = [PLACEHOLDER.sub(lambda match: values[match.group(1)], arg) for arg in self.argv]
            # With no {prompt} in the command, the test goes in on standard input: a test that
            # starts with "--" can then never be read as one of the command's options.
            piped = not any("{prompt}" in arg for arg in self.argv)
            try:
                process = await asyncio.create_subprocess_exec(
                    *argv,
                    stdin=asyncio.subprocess.PIPE if piped else asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=env,
                    cwd=self.workdir,
                )
            except OSError as error:
                raise StartError(f"the agent's command could not start: {error.strerror or error}") from error
            try:
                stdout, stderr = await asyncio.wait_for(
                    process.communicate(prompt.encode("utf-8") if piped else None), self.timeout
                )
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
                raise
        answer = answer_from_output(stdout.decode("utf-8", "replace"))
        if process.returncode != 0 and not answer:
            tail = stderr.decode("utf-8", "replace").strip()[-300:]
            raise StartError(f"the agent's command exited with {process.returncode}: {tail}")
        return answer
