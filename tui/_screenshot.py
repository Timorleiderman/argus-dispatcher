#!/usr/bin/env python3
"""Render an SVG screenshot of the cockpit headless (for docs / previews).

Spawns two short throwaway sessions so the table shows variety, screenshots, then cleans up.
Run:  uv run --extra tui python tui/_screenshot.py [out.svg]
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tui.cockpit import ArgusCockpit  # noqa: E402
from textual.widgets import DataTable  # noqa: E402
from worker import cc_adapter as cc  # noqa: E402

OUT = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parents[1] / "docs" / "cockpit.svg")


async def main() -> int:
    extra = []
    try:
        for word in ("ACORN", "BIRCH"):
            extra.append(cc.spawn(f"Respond with exactly one word: {word}", cwd="/tmp/argus-spike"))
        # let them settle so states/titles populate
        for _ in range(20):
            time.sleep(0.5)
            if all(cc.read_state(s).get("output") for s in extra):
                break
        app = ArgusCockpit()
        async with app.run_test(size=(118, 26)) as pilot:
            t = app.query_one(DataTable)
            for _ in range(25):
                await asyncio.sleep(0.3)
                if t.row_count >= 1:
                    break
            await pilot.pause()
            app.save_screenshot(OUT)
        print(f"saved screenshot -> {OUT} (rows={t.row_count})")
    finally:
        for s in extra:
            try:
                cc.rm(s)
            except Exception:  # noqa: BLE001
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
