#!/usr/bin/env python3
"""Cockpit + durable queue: 's' routes through the TaskManager and the task gets placed.

Run:  uv run --extra tui python tui/tests/test_cockpit_queue.py
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from dispatcher.source import Row, Source  # noqa: E402
from dispatcher.taskq import TaskManager  # noqa: E402
from tui.cockpit import ArgusCockpit, SpawnScreen  # noqa: E402
from textual.widgets import Input  # noqa: E402


class FakeSource(Source):
    title = "fake"

    def __init__(self) -> None:
        self._sessions: dict[str, str] = {}
        self._n = 0

    async def list_sessions(self) -> list[Row]:
        return [Row(machine=m, short=s, session_id="", cwd="", status="busy", name=s, argus_state="working")
                for s, m in self._sessions.items()]

    async def healths(self) -> dict[str, dict]:
        return {"alpha": {"labels": ["os:test"], "gpus": [], "load_avg": [0.0]}}

    async def spawn_on(self, machine, prompt, cwd, *, agent=None, permission_mode=None, worktree=False) -> dict:
        self._n += 1
        short = f"s{self._n}"
        self._sessions[short] = machine
        return {"machine": machine, "short": short}


async def _await(cond, tries=30, delay=0.15):
    for _ in range(tries):
        await asyncio.sleep(delay)
        if cond():
            return True
    return False


async def main() -> int:
    src = FakeSource()
    tm = TaskManager(src, ":memory:", capacity=4, actor="test")
    app = ArgusCockpit(src, tm)
    async with app.run_test(size=(120, 30)) as pilot:
        await asyncio.sleep(0.4)
        await pilot.press("s")
        assert await _await(lambda: isinstance(app.screen, SpawnScreen)), "spawn modal did not open"
        app.screen.query_one("#sp-prompt", Input).value = "queued work"
        app.screen.query_one("#sp-target", Input).value = "any"
        app.screen.submit()

        # 's' must enqueue (NOT call source.spawn) — the task lands in the store
        assert await _await(lambda: len(tm.list_tasks()) == 1), "task was not submitted to the queue"
        # and the placement tick (or the post-submit place) puts it on a worker
        assert await _await(lambda: any(t["status"] == "running" for t in tm.list_tasks())), \
            f"queued task was never placed: {tm.list_tasks()}"
        assert src._sessions, "placement did not create a session"

    print(f"COCKPIT QUEUE OK · s→queue→placed; statuses={[t['status'] for t in tm.list_tasks()]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
