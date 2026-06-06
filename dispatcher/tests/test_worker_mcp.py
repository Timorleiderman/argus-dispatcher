#!/usr/bin/env python3
"""Integration test: boot worker/server.py, drive it over MCP, assert tools/health/auth.

Self-managing (starts + tears down its own server on a private port). Read-only tools only
(no session spawn), so it's safe + quota-free.

Run:  uv run --extra worker python dispatcher/tests/test_worker_mcp.py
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
from dispatcher.worker_client import WorkerClient  # noqa: E402

PORT = 8791
TOKEN = "smoke-token"
URL = f"http://127.0.0.1:{PORT}/mcp"


def _wait_port(port: int, timeout: float = 30.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            socket.create_connection(("127.0.0.1", port), 0.3).close()
            return True
        except OSError:
            time.sleep(0.4)
    return False


async def _rejects(coro) -> bool:
    try:
        await coro
        return False
    except Exception:  # noqa: BLE001
        return True


async def _checks() -> tuple[list[str], int]:
    wc = WorkerClient(URL, TOKEN)
    tools = await wc.tools()
    for expected in ("list_sessions", "spawn_session", "send_reply", "health"):
        assert expected in tools, f"missing tool {expected!r} in {tools}"
    h = await wc.health()
    assert h.get("hostname") and isinstance(h.get("labels"), list), f"bad health: {h}"
    sessions = await wc.list_sessions()
    assert isinstance(sessions, list), f"sessions not a list: {sessions!r}"

    # auth must be enforced: a no-token client is rejected
    rejected = False
    try:
        await WorkerClient(URL, None).tools()
    except Exception:  # noqa: BLE001
        rejected = True
    assert rejected, "no-token request was NOT rejected — auth not enforced"

    # security guardrails (server started without ARGUS_ALLOW_BYPASS):
    assert await _rejects(wc.call("spawn_session", prompt="x", cwd="/tmp", permission_mode="bypassPermissions")), \
        "bypassPermissions spawn was NOT rejected (spec §7 guardrail missing)"
    assert await _rejects(wc.call("stop_session", short="--all")), \
        "invalid session id '--all' was NOT rejected (mass-op / traversal guard missing)"
    return tools, len(sessions)


def main() -> int:
    env = dict(os.environ, ARGUS_WORKER_TOKEN=TOKEN, ARGUS_WORKER_PORT=str(PORT), ARGUS_WORKER_HOST="127.0.0.1")
    proc = subprocess.Popen([sys.executable, str(ROOT / "worker" / "server.py")], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert _wait_port(PORT), "worker server did not open its port in time"
        tools, n = asyncio.run(_checks())
        print(f"WORKER MCP OK · {len(tools)} tools · {n} session(s) · auth enforced")
        return 0
    finally:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
