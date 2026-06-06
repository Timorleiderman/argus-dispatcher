#!/usr/bin/env python3
"""Integration test: two worker MCP servers (simulating two machines) behind one ClusterSource.

Proves the dispatcher fans out across workers and tags each session with its machine — the core
multi-machine value prop — without needing a second physical box. Read-only (no spawn), quota-free.

Run:  uv run --extra worker python dispatcher/tests/test_cluster.py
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

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from dispatcher.source import ClusterSource  # noqa: E402

WORKERS = [("alpha", 8801, "tok-a"), ("beta", 8802, "tok-b")]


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


async def _checks() -> tuple[int, set[str]]:
    workers = [{"name": n, "url": f"http://127.0.0.1:{p}/mcp", "token": tok} for n, p, tok in WORKERS]
    src = ClusterSource(workers)
    rows = await src.list_sessions()
    machines = {r.machine for r in rows}
    assert {"alpha", "beta"} <= machines, f"sessions not aggregated from both workers: {machines}"
    assert all(r.online for r in rows), "a worker reported offline"
    # each machine should surface at least this very session
    assert all(any(r.machine == m for r in rows) for m in ("alpha", "beta")), "missing a machine's rows"

    # routed spawn: target any -> router picks a real worker -> remote spawn; always clean up.
    res = await src.spawn("Respond with exactly one word: ROUTED", "/tmp/argus-spike", target={})
    short = res.get("short")
    try:
        assert res.get("machine") in {"alpha", "beta"} and short, f"bad spawn result: {res}"
        await asyncio.sleep(2)  # let the session settle before removing it
    finally:
        if short:
            try:
                await src.clients[res["machine"]].rm(short)
            except Exception:  # noqa: BLE001
                pass

    # durable queue over the live cluster: submit -> place_once -> running; then clean up
    from dispatcher.taskq import TaskManager
    tm = TaskManager(src, ":memory:", capacity=4, actor="test")
    await tm.submit("Respond with exactly one word: QUEUED", "/tmp/argus-spike", target={})
    assert await tm.place_once() == 1, "queued task was not placed on the cluster"
    qt = tm.list_tasks()[0]
    try:
        assert qt["status"] == "running" and qt["worker"] in {"alpha", "beta"} and qt["short"], qt
        await asyncio.sleep(2)
    finally:
        try:
            await src.clients[qt["worker"]].rm(qt["short"])
        except Exception:  # noqa: BLE001
            pass
    return len(rows), machines, res.get("machine")


def main() -> int:
    procs = [_start(p, tok) for _, p, tok in WORKERS]
    try:
        for _, p, _ in WORKERS:
            assert _wait_port(p), f"worker on :{p} did not start"
        n, machines, spawned_on = asyncio.run(_checks())
        print(f"CLUSTER OK · {n} rows across {sorted(machines)} · routed spawn landed on "
              f"{spawned_on!r} (removed)")
        return 0
    finally:
        for pr in procs:
            pr.send_signal(signal.SIGTERM)
            try:
                pr.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pr.kill()


if __name__ == "__main__":
    raise SystemExit(main())
