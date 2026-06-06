#!/usr/bin/env python3
"""Render an SVG of the cockpit in CLUSTER mode (two worker servers = two machines).

Starts two workers (named for the demo), spawns one throwaway session for variety, screenshots
the aggregated cockpit, then tears everything down.

Run:  uv run --extra tui --extra worker python tui/_screenshot_cluster.py [out.svg]
"""
from __future__ import annotations

import asyncio
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from worker import cc_adapter as cc  # noqa: E402
from dispatcher.source import ClusterSource  # noqa: E402
from tui.cockpit import ArgusCockpit  # noqa: E402
from textual.widgets import DataTable  # noqa: E402

WK = [("xeon", 8801, "tok-a"), ("rig-3090", 8802, "tok-b")]
OUT = sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "docs" / "cockpit-cluster.svg")


def _wait_port(port: int, timeout: float = 30.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            socket.create_connection(("127.0.0.1", port), 0.3).close()
            return True
        except OSError:
            time.sleep(0.4)
    return False


def _start(port: int, token: str) -> subprocess.Popen:
    env = dict(os.environ, ARGUS_WORKER_TOKEN=token, ARGUS_WORKER_PORT=str(port), ARGUS_WORKER_HOST="127.0.0.1")
    return subprocess.Popen([sys.executable, str(ROOT / "worker" / "server.py")], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


async def main() -> int:
    procs = [_start(p, tok) for _, p, tok in WK]
    extra = []
    try:
        for _, p, _ in WK:
            if not _wait_port(p):
                raise SystemExit(f"worker on :{p} did not start")
        extra.append(cc.spawn("Respond with exactly one word: MAPLE", cwd="/tmp/argus-spike"))
        for _ in range(20):
            time.sleep(0.5)
            if all(cc.read_state(s).get("output") for s in extra):
                break
        workers = [{"name": n, "url": f"http://127.0.0.1:{p}/mcp", "token": tok} for n, p, tok in WK]
        app = ArgusCockpit(ClusterSource(workers))
        async with app.run_test(size=(122, 22)) as pilot:
            t = app.query_one(DataTable)
            for _ in range(30):
                await asyncio.sleep(0.3)
                if t.row_count >= 2:
                    break
            await pilot.pause()
            app.save_screenshot(OUT)
        print(f"saved cluster screenshot -> {OUT} (rows={t.row_count})")
    finally:
        for s in extra:
            try:
                cc.rm(s)
            except Exception:  # noqa: BLE001
                pass
        for pr in procs:
            pr.send_signal(signal.SIGTERM)
            try:
                pr.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pr.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
