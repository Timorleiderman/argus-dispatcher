#!/usr/bin/env python3
"""Task-queue failure-handling test: when a spawn raises (worker offline / timeout / bad cwd), the
task must be marked 'error' (not stranded in 'placing'), the failure audited, and the loop must keep
placing the remaining queued tasks.

Run:  uv run python dispatcher/tests/test_taskq_spawn_failure.py
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from dispatcher import store  # noqa: E402
from dispatcher.source import Row, Source  # noqa: E402
from dispatcher.taskq import TaskManager  # noqa: E402


class FailingSource(Source):
    """spawn_on raises for any prompt containing 'boom', succeeds otherwise."""

    def __init__(self, machines: list[str]) -> None:
        self.machines = machines
        self._sessions: dict[str, str] = {}
        self._n = 0

    async def list_sessions(self) -> list[Row]:
        return [Row(machine=m, short=s, session_id="", cwd="", status="busy", name=s, argus_state="working")
                for s, m in self._sessions.items()]

    async def healths(self) -> dict[str, dict]:
        return {m: {"labels": ["os:test", f"host:{m}"], "gpus": [], "load_avg": [0.0]} for m in self.machines}

    async def spawn_on(self, machine, prompt, cwd, *, agent=None, permission_mode=None, worktree=False) -> dict:
        if "boom" in prompt:
            raise RuntimeError("kaboom")
        self._n += 1
        short = f"s{self._n}"
        self._sessions[short] = machine
        return {"machine": machine, "short": short}


async def main() -> int:
    tm = TaskManager(FailingSource(["alpha"]), ":memory:", capacity=4, actor="test")
    boom = await tm.submit("boom please", "/tmp", target={})  # will fail to spawn
    ok = await tm.submit("all good", "/tmp", target={})       # will succeed

    placed = await tm.place_once()
    assert placed == 1, f"only the healthy task should be placed, got {placed}"

    statuses = {t["id"]: t["status"] for t in tm.list_tasks()}
    assert statuses[boom] == "error", f"failed spawn must end 'error', not stuck: {statuses}"
    assert statuses[ok] == "running", f"the loop must keep going after a failure: {statuses}"

    # the failure is recorded, not silently swallowed
    assert store.get_task(tm.conn, boom)["error"] == "kaboom", store.get_task(tm.conn, boom)
    actions = {a["action"] for a in tm.list_audit()}
    assert {"submit", "spawn", "spawn_error"} <= actions, actions

    print("TASKQ SPAWN-FAILURE OK · failed spawn → error + audited, loop keeps placing the rest")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
