#!/usr/bin/env python3
"""Capacity-aware task-queue logic via a FakeSource — deterministic, no claude/servers.

Run:  uv run python dispatcher/tests/test_taskq.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from dispatcher import store  # noqa: E402
from dispatcher.source import Row, Source  # noqa: E402
from dispatcher.taskq import TaskManager  # noqa: E402


class FakeSource(Source):
    """Tracks live sessions per machine so capacity placement is exercised for real."""

    def __init__(self, machines: list[str]) -> None:
        self.machines = machines
        self._sessions: dict[str, str] = {}  # short -> machine
        self._n = 0

    async def list_sessions(self) -> list[Row]:
        return [Row(machine=m, short=s, session_id="", cwd="", status="busy", name=s, argus_state="working")
                for s, m in self._sessions.items()]

    async def healths(self) -> dict[str, dict]:
        return {m: {"labels": ["os:test", f"host:{m}"], "gpus": [], "load_avg": [0.0]} for m in self.machines}

    async def spawn_on(self, machine, prompt, cwd, *, agent=None, permission_mode=None, worktree=False) -> dict:
        self._n += 1
        short = f"s{self._n}"
        self._sessions[short] = machine
        return {"machine": machine, "short": short}

    def free(self, short: str) -> None:
        self._sessions.pop(short, None)


async def _no_double_spawn_across_drivers() -> None:
    """Two TaskManagers on the SAME db file (the cockpit's loop + a `taskq run` daemon) must not
    both place one task. They share a file so the atomic claim — not a per-process snapshot — decides."""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        tm1 = TaskManager(FakeSource(["alpha"]), path, capacity=4, actor="d1")
        tm2 = TaskManager(FakeSource(["alpha"]), path, capacity=4, actor="d2")
        tid = await tm1.submit("shared", "/tmp", target={})  # both drivers now see it queued
        won = [store.claim_task(tm1.conn, tid, "alpha"), store.claim_task(tm2.conn, tid, "alpha")]
        assert won.count(True) == 1, f"exactly one driver must win the claim, got {won}"
        assert store.get_task(tm1.conn, tid)["status"] == "placing"
    finally:
        for p in (path, path + "-wal", path + "-shm"):
            if os.path.exists(p):
                os.unlink(p)


async def main() -> int:
    src = FakeSource(["alpha", "beta"])
    tm = TaskManager(src, ":memory:", capacity=1, actor="test")

    ids = [await tm.submit(f"t{i}", "/tmp", target={}) for i in range(3)]
    assert len(ids) == 3

    # capacity 1 across 2 workers -> exactly 2 placed, 1 stays queued
    assert await tm.place_once() == 2, "should place 2"
    statuses = {t["id"]: t["status"] for t in tm.list_tasks()}
    assert sum(v == "running" for v in statuses.values()) == 2, statuses
    assert sum(v == "queued" for v in statuses.values()) == 1, statuses

    # full -> nothing more places
    assert await tm.place_once() == 0, "no capacity -> nothing placed"

    # free a slot -> the queued task lands
    src.free(next(iter(src._sessions)))
    assert await tm.place_once() == 1, "freed slot -> 1 placed"
    assert all(t["status"] == "running" for t in tm.list_tasks()), tm.list_tasks()

    actions = {a["action"] for a in tm.list_audit()}
    assert {"submit", "spawn"} <= actions, actions

    await _no_double_spawn_across_drivers()

    print("TASKQ OK · capacity queue (2 placed, 1 queued → freed → placed) + audit + no cross-driver double-spawn")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
