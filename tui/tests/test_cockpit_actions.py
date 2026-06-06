#!/usr/bin/env python3
"""Cockpit action-logic tests with a FakeSource — no claude / no servers, fast and deterministic.

Verifies the core contracts the integration tests can't: actions route to the right machine,
offline rows are guarded, and the selection used is the one under the cursor at keypress.

Run:  uv run --extra tui python tui/tests/test_cockpit_actions.py
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from dispatcher.source import Row, Source  # noqa: E402
from tui.cockpit import ArgusCockpit, SpawnScreen  # noqa: E402
from textual.widgets import DataTable, Input  # noqa: E402


class FakeSource(Source):
    title = "fake"

    def __init__(self, rows: list[Row]) -> None:
        self._rows = rows
        self.calls: list[tuple] = []

    async def list_sessions(self) -> list[Row]:
        return list(self._rows)

    async def reply(self, row, text):
        self.calls.append(("reply", row.machine, row.short, text))
        return {"ok": True, "advanced": True}

    async def stop(self, row):
        self.calls.append(("stop", row.machine, row.short))
        return {"ok": True}

    async def respawn(self, row):
        self.calls.append(("respawn", row.machine, row.short))
        return {"ok": True}

    async def rm(self, row):
        self.calls.append(("rm", row.machine, row.short))
        return {"ok": True}

    async def peek(self, row):
        self.calls.append(("peek", row.machine, row.short))
        return {"state": {}, "recent_turns": [], "timeline": []}

    async def spawn(self, prompt, cwd, *, target=None, agent=None, permission_mode=None, worktree=False):
        self.calls.append(("spawn", target, prompt, cwd))
        return {"machine": "alpha", "short": "newshort1"}


async def _await(cond, tries=25, delay=0.15):
    for _ in range(tries):
        await asyncio.sleep(delay)
        if cond():
            return True
    return False


async def main() -> int:
    rows = [
        Row(machine="alpha", short="aaaa1111", session_id="", cwd="/a", status="busy", name="A", argus_state="working"),
        Row(machine="beta", short="—", session_id="", cwd="", status="offline", name="(unreachable)",
            argus_state="error", online=False),
    ]
    src = FakeSource(rows)
    app = ArgusCockpit(src)
    async with app.run_test(size=(120, 30)) as pilot:
        table = app.query_one(DataTable)
        assert await _await(lambda: table.row_count >= 2), "rows did not render"

        # beta (offline, error-bucket) sorts to row 0; stopping it must be BLOCKED.
        assert app._selected_row().machine == "beta", app._selected_row()
        await pilot.press("k")
        await asyncio.sleep(0.4)
        assert not any(c[0] == "stop" for c in src.calls), f"offline stop not blocked: {src.calls}"

        # move to alpha (online) and stop -> must route to alpha/aaaa1111
        table.move_cursor(row=1)
        assert app._selected_row().machine == "alpha", app._selected_row()
        await pilot.press("k")
        assert await _await(lambda: any(c[0] == "stop" for c in src.calls)), f"stop not routed: {src.calls}"
        assert ("stop", "alpha", "aaaa1111") in src.calls, src.calls

        # spawn via the 's' modal -> target string parses and routes to source.spawn
        await pilot.press("s")
        assert await _await(lambda: isinstance(app.screen, SpawnScreen)), "spawn modal did not open"
        app.screen.query_one("#sp-prompt", Input).value = "do the thing"
        app.screen.query_one("#sp-target", Input).value = "gpu:3090"
        app.screen.submit()
        assert await _await(lambda: any(c[0] == "spawn" for c in src.calls)), f"spawn not dispatched: {src.calls}"
        spawn_call = next(c for c in src.calls if c[0] == "spawn")
        assert spawn_call[1] == {"labels": ["gpu:3090"]}, f"target not parsed/routed: {spawn_call}"

        # enter -> peek must route to alpha too
        await pilot.press("enter")
        assert await _await(lambda: any(c[0] == "peek" for c in src.calls)), f"peek not routed: {src.calls}"
        assert ("peek", "alpha", "aaaa1111") in src.calls, src.calls

    print(f"COCKPIT ACTIONS OK · routed stop+spawn+peek; blocked offline beta · calls={src.calls}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
