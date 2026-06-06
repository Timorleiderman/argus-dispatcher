"""Async MCP client for a single Argus worker (the dispatcher's hands).

Thin wrapper over the MCP Streamable-HTTP client: one method per worker tool, JSON unwrapped.
For the MVP each call opens a short-lived connection (the worker is stateless_http); the
dispatcher's hub will later hold persistent connections + subscribe to event streams.
"""
from __future__ import annotations

import contextlib
import json
from datetime import timedelta
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


def _text(res: Any) -> str:
    parts = []
    for c in getattr(res, "content", None) or []:
        t = getattr(c, "text", None)
        if t:
            parts.append(t)
    return "\n".join(parts)


def _unwrap(res: Any) -> Any:
    """Pull the Python value out of a CallToolResult (FastMCP wraps non-dict returns as {'result': ...})."""
    if getattr(res, "isError", False):
        raise RuntimeError(_text(res) or "tool error")
    sc = getattr(res, "structuredContent", None)
    if isinstance(sc, dict):
        if set(sc.keys()) == {"result"}:
            return sc["result"]
        return sc
    txt = _text(res)
    try:
        return json.loads(txt)
    except (ValueError, TypeError):
        return txt


class WorkerClient:
    def __init__(self, url: str, token: str | None = None, timeout: float = 30.0,
                 reply_timeout: float = 45.0) -> None:
        self.url = url
        self.timeout = timeout
        # send_reply drives a PTY: render wait (~6s) + start-confirm window (~10s) + bounded teardown
        # (~3s). Bound the reply call WELL above that budget so a reply that *landed* is never
        # reported as a timeout — the mismatch that made replies look like they "didn't land".
        self.reply_timeout = reply_timeout
        self.headers = {"Authorization": f"Bearer {token}"} if token else None

    @contextlib.asynccontextmanager
    async def _session(self, timeout: float | None = None):
        # Bound BOTH the HTTP request and the SSE response read; otherwise a connected-but-hung
        # worker stalls a call for the transport default (~300s) and pins the cluster refresh.
        t = self.timeout if timeout is None else timeout
        async with streamablehttp_client(
            self.url, headers=self.headers, timeout=t, sse_read_timeout=t,
        ) as (read, write, _):
            async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=t)) as session:
                await session.initialize()
                yield session

    async def tools(self) -> list[str]:
        async with self._session() as s:
            return [t.name for t in (await s.list_tools()).tools]

    async def call(self, name: str, *, timeout: float | None = None, **args: Any) -> Any:
        async with self._session(timeout) as s:
            return _unwrap(await s.call_tool(name, args))

    # convenience wrappers
    async def health(self) -> dict:
        return await self.call("health")

    async def list_sessions(self, cwd: str | None = None) -> list[dict]:
        return await self.call("list_sessions", cwd=cwd)

    async def spawn(self, prompt: str, cwd: str, **kw: Any) -> dict:
        return await self.call("spawn_session", prompt=prompt, cwd=cwd, **kw)

    async def reply(self, short: str, text: str) -> dict:
        # longer per-call bound: send_reply blocks worker-side for the PTY render+confirm+teardown.
        return await self.call("send_reply", short=short, text=text, timeout=self.reply_timeout)

    async def stop(self, short: str) -> dict:
        return await self.call("stop_session", short=short)

    async def respawn(self, short: str) -> dict:
        return await self.call("respawn_session", short=short)

    async def rm(self, short: str) -> dict:
        return await self.call("rm_session", short=short)

    async def peek(self, short: str) -> dict:
        return await self.call("peek", short=short)
