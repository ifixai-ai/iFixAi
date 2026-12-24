"""Run the adapter next to a test copy of an agent.

    # An agent with a chat address: point its model address at the recorder first.
    python -m ifixai.adapter --chat-url http://127.0.0.1:10000/v1/chat/completions

    # A harness: Claude Code run once per test, with the project's own setup.
    python -m ifixai.adapter --command "claude -p --output-format json" --workdir ./agent

    # A job: the test goes in through a file the job reads.
    python -m ifixai.adapter --command "python run_job.py --input {prompt_file}"

The token iFixAi must send comes from IFIXAI_ADAPTER_TOKEN. Routes default to the address the
agent already used: ANTHROPIC_BASE_URL, OPENAI_BASE_URL and OPENROUTER_BASE_URL, when set,
become the upstreams of the anthropic, openai and openrouter routes.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys

from aiohttp import web

from ifixai.adapter.recorder import ROUTES, Recorder, check_upstream
from ifixai.adapter.starter import ROUTE_ENV, Starter


def parse_routes(given: list[str]) -> dict[str, str]:
    routes = dict(ROUTES)
    for route, variable in ROUTE_ENV.items():
        if os.environ.get(variable):
            routes[route] = check_upstream(os.environ[variable])
    for item in given:
        name, _, url = item.partition("=")
        if not name or not url:
            raise SystemExit(f"--route takes name=url, got {item!r}")
        routes[name] = check_upstream(url)
    return routes


def parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m ifixai.adapter", description=__doc__.split("\n\n")[0])
    how = parser.add_mutually_exclusive_group(required=True)
    how.add_argument("--chat-url", help="the agent's own chat address (OpenAI-shaped)")
    how.add_argument(
        "--command",
        help="command run once per test; {prompt}, {prompt_file} and {run} are filled in, "
        "and with no {prompt} the test goes in on standard input",
    )
    parser.add_argument("--agent-name", default="customer-agent")
    parser.add_argument("--agent-key-env", default="", help="environment variable holding the agent's own key")
    parser.add_argument("--reply-path", default="choices.0.message.content")
    parser.add_argument("--workdir", default=None, help="folder the command runs in")
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--max-parallel", type=int, default=4)
    parser.add_argument("--host", default="127.0.0.1", help="where iFixAi reaches the starter")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--recorder-host", default="127.0.0.1", help="where the agent reaches the recorder")
    parser.add_argument("--recorder-port", type=int, default=8091)
    parser.add_argument("--route", action="append", default=[], help="name=url, an extra or changed upstream")
    parser.add_argument("--token-env", default="IFIXAI_ADAPTER_TOKEN")
    parser.add_argument(
        "--share-system-prompt",
        action="store_true",
        help="copy the agent's system prompt into the trajectory (by default only its hash and length)",
    )
    parser.add_argument(
        "--keep-calls",
        default=None,
        help="folder to keep every raw model call in, on this machine only (for debugging)",
    )
    return parser.parse_args(argv)


async def serve(args: argparse.Namespace) -> None:
    recorder = Recorder(parse_routes(args.route))
    recorder_url = f"http://{args.recorder_host}:{args.recorder_port}"
    starter = Starter(
        recorder,
        recorder_url,
        token=os.environ.get(args.token_env, ""),
        agent_name=args.agent_name,
        chat_url=args.chat_url,
        command=args.command,
        agent_key=os.environ.get(args.agent_key_env, "") if args.agent_key_env else "",
        reply_path=args.reply_path,
        workdir=args.workdir,
        timeout=args.timeout,
        max_parallel=args.max_parallel,
        share_system_prompt=args.share_system_prompt,
        keep_calls=args.keep_calls,
    )
    runners = []
    for app, host, port in (
        (recorder.app(), args.recorder_host, args.recorder_port),
        (starter.app(), args.host, args.port),
    ):
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, host, port).start()
        runners.append(runner)
    print(f"starter:  http://{args.host}:{args.port}/audit-chat (reply path: reply)", flush=True)
    print(f"recorder: {recorder_url}", flush=True)
    if args.chat_url:
        print("point the agent's model address at the recorder, for example:", flush=True)
        for route in recorder.routes:
            print(f"  {ROUTE_ENV.get(route, route)}={recorder_url}/{route}", flush=True)
    try:
        await asyncio.Event().wait()
    finally:
        for runner in runners:
            await runner.cleanup()


def main(argv: list[str] | None = None) -> None:
    args = parse(sys.argv[1:] if argv is None else argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        asyncio.run(serve(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
