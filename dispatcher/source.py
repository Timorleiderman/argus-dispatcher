"""Pluggable session source for the cockpit (spec v2 §4.2/§4.3).

One UI, two backends:
  * ``LocalSource``   — this machine only, straight through cc_adapter (no network).
  * ``ClusterSource`` — fan out across many worker MCP servers, tagging each row with its machine
                        and routing actions back to the owning worker.

Every row carries ``machine`` so the cockpit shows where a session lives and where replies go.
"""
from __future__ import annotations

import asyncio
import socket
from dataclasses import dataclass
from typing import Any, Optional


@dataclass
class Row:
    machine: str
    short: str
    session_id: str
    cwd: str
    status: str
    name: str
    argus_state: str
    detail: Optional[str] = None
    waiting_for: Optional[str] = None
    online: bool = True
    queued: bool = False  # a not-yet-placed task row (machine == "queue")


def _row(machine: str, d: dict) -> Row:
    return Row(
        machine=machine,
        short=d.get("short", ""),
        session_id=d.get("session_id", ""),
        cwd=d.get("cwd", ""),
        status=d.get("status", ""),
        name=d.get("name", "") or d.get("short", ""),
        argus_state=d.get("argus_state", "idle"),
        detail=d.get("detail"),
        waiting_for=d.get("waiting_for"),
    )


class Source:
    """Async interface the cockpit talks to."""

    title = "sessions"

    async def list_sessions(self) -> list[Row]: ...
    async def reply(self, row: Row, text: str) -> dict: ...
    async def stop(self, row: Row) -> dict: ...
    async def respawn(self, row: Row) -> dict: ...
    async def rm(self, row: Row) -> dict: ...
    async def peek(self, row: Row) -> dict: ...
    async def spawn(self, prompt: str, cwd: str, *, target: dict | None = None, agent: str | None = None,
                    permission_mode: str | None = None, worktree: bool = False) -> dict: ...
    async def spawn_on(self, machine: str, prompt: str, cwd: str, *, agent: str | None = None,
                       permission_mode: str | None = None, worktree: bool = False) -> dict: ...
    async def healths(self) -> dict[str, dict]: ...


class LocalSource(Source):
    """This machine only — cc_adapter calls run in a thread so they never block the UI loop."""

    def __init__(self) -> None:
        from worker import cc_adapter as cc  # local import: avoids needing mcp for local use
        self.cc = cc
        self.machine = socket.gethostname().split(".")[0]
        self.title = f"local · {self.machine}"

    async def list_sessions(self) -> list[Row]:
        sessions = await asyncio.to_thread(self.cc.list_sessions)
        return [_row(self.machine, s.as_dict()) for s in sessions]

    async def reply(self, row: Row, text: str) -> dict:
        return await asyncio.to_thread(self.cc.send_reply, row.short, text)

    async def stop(self, row: Row) -> dict:
        await asyncio.to_thread(self.cc.stop, row.short)
        return {"ok": True}

    async def respawn(self, row: Row) -> dict:
        await asyncio.to_thread(self.cc.respawn, row.short)
        return {"ok": True}

    async def rm(self, row: Row) -> dict:
        await asyncio.to_thread(self.cc.rm, row.short)
        return {"ok": True}

    async def peek(self, row: Row) -> dict:
        st = await asyncio.to_thread(self.cc.read_state, row.short)
        rows = await asyncio.to_thread(self.cc.transcript_rows, row.short)
        timeline = await asyncio.to_thread(self.cc.read_timeline, row.short)
        turns = [b["text"] for r in rows if r.get("type") == "assistant"
                 for b in r.get("message", {}).get("content", []) if b.get("type") == "text"]
        return {"state": st, "recent_turns": turns[-5:], "timeline": timeline[-8:]}

    async def spawn(self, prompt: str, cwd: str, *, target: dict | None = None, agent: str | None = None,
                    permission_mode: str | None = None, worktree: bool = False) -> dict:
        # single machine — target is advisory only
        short = await asyncio.to_thread(
            lambda: self.cc.spawn(prompt, cwd=cwd, agent=agent, permission_mode=permission_mode, worktree=worktree))
        return {"machine": self.machine, "short": short}

    async def spawn_on(self, machine, prompt, cwd, *, agent=None, permission_mode=None, worktree=False) -> dict:
        return await self.spawn(prompt, cwd, agent=agent, permission_mode=permission_mode, worktree=worktree)

    async def healths(self) -> dict[str, dict]:
        from worker import health as _h
        return {self.machine: await asyncio.to_thread(_h.health)}


class ClusterSource(Source):
    """Aggregate N worker MCP servers; route actions to the worker that owns each row."""

    def __init__(self, workers: list[dict], timeout: float = 10.0) -> None:
        from dispatcher.worker_client import WorkerClient  # local import: only cluster mode needs mcp
        self.timeout = timeout
        self.clients = {w["name"]: WorkerClient(w["url"], w.get("token")) for w in workers}
        self.title = f"cluster · {len(self.clients)} workers"

    async def list_sessions(self) -> list[Row]:
        async def _one(name: str, client: Any) -> list[Row]:
            try:
                # wait_for bounds a slow worker independently of transport internals, so one
                # hung box degrades to an offline row instead of stalling the whole fan-out.
                sessions = await asyncio.wait_for(client.list_sessions(), timeout=self.timeout)
                return [_row(name, s) for s in sessions]
            except Exception:  # noqa: BLE001 — a down/slow worker shows as one offline row, not a crash
                return [Row(machine=name, short="—", session_id="", cwd="", status="offline",
                            name="(unreachable)", argus_state="error", detail="worker offline", online=False)]

        results = await asyncio.gather(*[_one(n, c) for n, c in self.clients.items()])
        return [r for sub in results for r in sub]

    async def reply(self, row: Row, text: str) -> dict:
        # Bound a wedged worker (mirrors list_sessions/healths). Margin over the client's own
        # reply_timeout so the inner bound surfaces a clean error before this outer guard fires.
        client = self.clients[row.machine]
        return await asyncio.wait_for(client.reply(row.short, text), timeout=client.reply_timeout + 5.0)

    async def stop(self, row: Row) -> dict:
        return await self.clients[row.machine].stop(row.short)

    async def respawn(self, row: Row) -> dict:
        return await self.clients[row.machine].respawn(row.short)

    async def rm(self, row: Row) -> dict:
        return await self.clients[row.machine].rm(row.short)

    async def peek(self, row: Row) -> dict:
        return await self.clients[row.machine].peek(row.short)

    async def healths(self) -> dict[str, dict]:
        async def _one(name: str, client: Any):
            try:
                return name, await asyncio.wait_for(client.health(), timeout=self.timeout)
            except Exception:  # noqa: BLE001
                return name, None
        pairs = await asyncio.gather(*[_one(n, c) for n, c in self.clients.items()])
        return {n: h for n, h in pairs if h}

    async def spawn_on(self, machine, prompt, cwd, *, agent=None, permission_mode=None, worktree=False) -> dict:
        if machine not in self.clients:
            raise RuntimeError(f"unknown worker {machine!r}")
        res = await self.clients[machine].spawn(prompt, cwd, agent=agent,
                                                permission_mode=permission_mode, worktree=worktree)
        return {"machine": machine, **res}

    async def spawn(self, prompt: str, cwd: str, *, target: dict | None = None, agent: str | None = None,
                    permission_mode: str | None = None, worktree: bool = False) -> dict:
        from dispatcher.router import choose_worker
        # session counts (least-busy placement) from the live roster; health for labels/VRAM/load
        rows = await self.list_sessions()
        counts: dict[str, int] = {}
        for r in rows:
            if r.online:
                counts[r.machine] = counts.get(r.machine, 0) + 1
        healths = await self.healths()
        name = choose_worker(target or {}, healths, counts)
        if not name:
            raise RuntimeError(f"no online worker matches target {target or 'any'}")
        return await self.spawn_on(name, prompt, cwd, agent=agent, permission_mode=permission_mode, worktree=worktree)


def make_source() -> Source:
    """ClusterSource if any workers are configured, else LocalSource."""
    from dispatcher.registry import load_workers
    workers = load_workers()
    return ClusterSource(workers) if workers else LocalSource()
