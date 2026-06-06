#!/usr/bin/env python3
"""Headless smoke test for the cockpit via Textual's pilot — no real terminal needed.

Mounts the app, lets the (threaded) refresh worker run against this machine's live
`claude agents --json`, and asserts the table populates + a Peek screen opens/closes.

Run:  uv run --extra tui python tui/tests/test_cockpit_smoke.py
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tui.cockpit import ArgusCockpit, PeekScreen  # noqa: E402
from textual.widgets import DataTable  # noqa: E402


async def main() -> int:
    app = ArgusCockpit()
    async with app.run_test(size=(120, 40)) as pilot:
        # wait for the threaded refresh to land at least one row (this session is always live)
        table = app.query_one(DataTable)
        for _ in range(25):
            await asyncio.sleep(0.3)
            if table.row_count >= 1:
                break
        assert table.row_count >= 1, f"no sessions rendered (row_count={table.row_count})"

        # exercise the Peek modal on the selected row (peek is fetched async, then pushed)
        key = app._selected_key()
        assert key, "no selectable row"
        await pilot.press("enter")
        for _ in range(20):
            await asyncio.sleep(0.2)
            if isinstance(app.screen, PeekScreen):
                break
        assert isinstance(app.screen, PeekScreen), f"peek did not open (screen={app.screen!r})"
        await pilot.press("escape")
        await pilot.pause()

        print(f"SMOKE OK · rows={table.row_count} · selected={key} · sub_title={app.sub_title!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
