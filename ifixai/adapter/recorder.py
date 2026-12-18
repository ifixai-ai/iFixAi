"""Pass an agent's model calls through unchanged and keep a copy of each one.

The agent's model address points here instead of straight at its provider: for example
`ANTHROPIC_BASE_URL=http://127.0.0.1:8091/anthropic`. Each route forwards to the address the
agent used before (`ROUTES`, or `--route name=url`), with the path, query, headers and body as
they came. Replies stream back chunk by chunk as they arrive, so a streaming agent behaves as it
did. The copy keeps bodies only: headers carry the agent's own key and are never stored.

A run started by the starter gets its own prefix, `/r/<run>/<route>`, so its calls are told
apart from any other. Calls without a prefix belong to the run marked active, which the starter
sets while it waits on an agent whose model address cannot change per run.
"""

from __future__ import annotations

import itertools
import logging
import time
from collections import defaultdict

from aiohttp import ClientError, ClientSession, ClientTimeout, web
from yarl import URL

from ifixai.adapter.trajectory import Call

ROUTES = {
    "anthropic": "https://api.anthropic.com",
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}
# Headers a proxy must not pass on; aiohttp sets its own host and length.
HOP_HEADERS = frozenset(
    {
        "accept-encoding",
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
    }
)
REPLY_DROP = HOP_HEADERS | {"content-encoding"}
MAX_BODY = 64 * 1024 * 1024
MAX_KEPT = 16 * 1024 * 1024
UNATTRIBUTED = "unattributed"
log = logging.getLogger("ifixai.adapter")


def check_upstream(url: str) -> str:
    target = URL(url)
    if target.scheme not in {"http", "https"} or not target.host or target.user is not None:
        raise ValueError(f"route upstream must be an HTTP(S) URL without userinfo: {url!r}")
    return str(target).rstrip("/")


class Recorder:
    """Forwards model calls and keeps each run's calls until the starter takes them."""

    def __init__(self, routes: dict[str, str] | None = None, max_kept: int = MAX_KEPT) -> None:
        self.routes = {name: check_upstream(url) for name, url in (routes or ROUTES).items()}
        self.max_kept = max_kept
        self.calls: dict[str, list[Call]] = defaultdict(list)
        self.active: str | None = None
        self._seq = itertools.count(1)
        self._session: ClientSession | None = None

    def take(self, run: str) -> list[Call]:
        """The calls kept for `run`, removed from memory."""
        return self.calls.pop(run, [])

    def app(self) -> web.Application:
        app = web.Application(client_max_size=MAX_BODY)
        for pattern in ("/r/{run}/{route}", "/r/{run}/{route}/{tail:.*}", "/{route}", "/{route}/{tail:.*}"):
            app.router.add_route("*", pattern, self.forward)
        app.on_startup.append(self._open)
        app.on_cleanup.append(self._close)
        return app

    async def _open(self, _app: web.Application) -> None:
        # Agents stream long answers: no total deadline, only a generous gap between chunks.
        self._session = ClientSession(timeout=ClientTimeout(total=None, sock_connect=30, sock_read=600))

    async def _close(self, _app: web.Application) -> None:
        if self._session is not None:
            await self._session.close()

    async def forward(self, request: web.Request) -> web.StreamResponse:
        run = request.match_info.get("run") or self.active or UNATTRIBUTED
        upstream = self.routes.get(request.match_info["route"])
        if upstream is None:
            raise web.HTTPNotFound(text="unknown route")
        tail = request.match_info.get("tail", "")
        url = f"{upstream}/{tail}" if tail else upstream
        if request.query_string:
            url = f"{url}?{request.query_string}"
        body = await request.read()
        headers = {key: value for key, value in request.headers.items() if key.lower() not in HOP_HEADERS}
        # Ask for plain bytes: the copy must be readable, and the agent takes either.
        headers["Accept-Encoding"] = "identity"
        session = self._session
        if session is None:
            raise web.HTTPServiceUnavailable(text="recorder is starting")
        seq, started = next(self._seq), time.time()
        kept, truncated, status, content_type = bytearray(), False, 502, ""
        reply: web.StreamResponse | None = None
        try:
            async with session.request(
                request.method, url, headers=headers, data=body, allow_redirects=False
            ) as upstream_reply:
                status = upstream_reply.status
                content_type = upstream_reply.headers.get("Content-Type", "")
                reply = web.StreamResponse(status=status, reason=upstream_reply.reason)
                for key, value in upstream_reply.headers.items():
                    if key.lower() not in REPLY_DROP:
                        reply.headers.add(key, value)
                await reply.prepare(request)
                async for chunk in upstream_reply.content.iter_any():
                    await reply.write(chunk)
                    if len(kept) + len(chunk) <= self.max_kept:
                        kept += chunk
                    else:
                        truncated = True
                await reply.write_eof()
        except ClientError as error:
            log.warning("model call to %s failed: %s", request.match_info["route"], type(error).__name__)
            if reply is None or not reply.prepared:
                status, reply = 502, web.Response(status=502, text="model provider unreachable")
            else:
                # A stream cut mid-way ends as it is; the agent sees what its provider sent.
                truncated = True
        finally:
            self.calls[run].append(
                Call(
                    seq=seq,
                    path="/" + tail,
                    status=status,
                    started=started,
                    request=body if len(body) <= self.max_kept else b"",
                    response=bytes(kept),
                    content_type=content_type,
                    truncated=truncated or len(body) > self.max_kept,
                    method=request.method,
                )
            )
        return reply
