#!/usr/bin/env python3
"""Render an SVG of the Phase-2 spawn modal (local mode — no servers, no quota).

Run:  uv run --extra tui python tui/_screenshot_spawn.py [out.svg]
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tui.cockpit import ArgusCockpit, SpawnScreen  # noqa: E402
from textual.widgets import DataTable, Input  # noqa: E402

OUT = sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "docs" / "cockpit-spawn.svg")


async def main() -> int:
    app = ArgusCockpit()
    async with app.run_test(size=(118, 24)) as pilot:
        table = app.query_one(DataTable)
        for _ in range(25):
            await asyncio.sleep(0.3)
            if table.row_count >= 1:
                break
        await pilot.press("s")
        for _ in range(20):
            await asyncio.sleep(0.2)
            if isinstance(app.screen, SpawnScreen):
                break
        app.screen.query_one("#sp-prompt", Input).value = "profile the CUDA kernel"
        app.screen.query_one("#sp-target", Input).value = "gpu:3090"
        await pilot.pause()
        app.save_screenshot(OUT)
    print(f"saved spawn-modal screenshot -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
