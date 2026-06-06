#!/usr/bin/env python3
"""ClusterSource graceful-degradation test (no network, no mcp): one hung worker must degrade to a
single offline row and never stall the whole fan-out — the documented core value-prop.

Drives ClusterSource with fake clients (bypassing __init__ so no WorkerClient/mcp import is needed).

Run:  uv run python dispatcher/tests/test_cluster_degrade.py
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from dispatcher.source import ClusterSource  # noqa: E402


class HangingClient:
    """A worker that never answers — simulates a crashed/wedged box."""

    async def list_sessions(self):
        await asyncio.sleep(30)
        return []

    async def health(self):
        await asyncio.sleep(30)
        return {}


class FastClient:
    """A healthy worker with one live session."""

    async def list_sessions(self):
        return [{"short": "abcd1234", "session_id": "sid", "cwd": "/r", "status": "busy",
                 "name": "job", "argus_state": "working"}]

    async def health(self):
        return {"labels": ["os:test"], "gpus": [], "load_avg": [0.0]}


def _cluster(timeout: float) -> ClusterSource:
    src = ClusterSource.__new__(ClusterSource)  # skip __init__ → no WorkerClient/mcp dependency
    src.timeout = timeout
    src.clients = {"slow": HangingClient(), "fast": FastClient()}
    src.title = "test"
    return src


async def main() -> int:
    src = _cluster(timeout=0.2)

    t0 = time.monotonic()
    rows = await src.list_sessions()
    elapsed = time.monotonic() - t0
    assert elapsed < 2.0, f"a hung worker stalled the fan-out for {elapsed:.1f}s (should be ~timeout)"

    by_machine = {r.machine: r for r in rows}
    slow = by_machine["slow"]
    assert slow.online is False and slow.argus_state == "error", f"hung worker not degraded: {slow}"
    assert slow.name == "(unreachable)", slow
    fast = by_machine["fast"]
    assert fast.online is True and fast.argus_state == "working", f"healthy worker not returned: {fast}"

    # healths() bounds each worker the same way: the hung one is dropped, not awaited forever
    t0 = time.monotonic()
    healths = await src.healths()
    assert time.monotonic() - t0 < 2.0, "healths() stalled on a hung worker"
    assert "fast" in healths and "slow" not in healths, healths

    print("CLUSTER DEGRADE OK · hung worker → 1 offline row, fan-out bounded, healthy worker unaffected")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
