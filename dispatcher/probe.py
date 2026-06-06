#!/usr/bin/env python3
"""Connect to a Argus worker over MCP and print its tools, health, and sessions.

Validation + the seed of the dispatcher's aggregation loop.

    ARGUS_WORKER_TOKEN=secret uv run --extra dispatcher python dispatcher/probe.py \
        --url http://127.0.0.1:8765/mcp
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dispatcher.worker_client import WorkerClient  # noqa: E402


async def run(url: str, token: str | None) -> int:
    wc = WorkerClient(url, token)
    tools = await wc.tools()
    print(f"connected → {url}\ntools: {', '.join(tools)}")

    h = await wc.health()
    print(f"\nhealth: host={h.get('hostname')} os={h.get('os')}")
    print(f"  cpu={h.get('cpu_percent')}% x{h.get('cpu_count')} mem_avail={h.get('mem_available_mb')}MB "
          f"disk_free={h.get('disk_free_gb')}GB")
    print(f"  labels: {h.get('labels')}")
    print(f"  gpus: {h.get('gpus')}")

    sessions = await wc.list_sessions()
    print(f"\nsessions ({len(sessions)}):")
    for s in sorted(sessions, key=lambda s: s.get("argus_state", "")):
        need = f"  needs={s['waiting_for']}" if s.get("waiting_for") else ""
        print(f"  - {s['short']}  {s['argus_state']:<13} {s.get('cwd','')}{need}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=os.environ.get("ARGUS_WORKER_URL", "http://127.0.0.1:8765/mcp"))
    ap.add_argument("--token", default=os.environ.get("ARGUS_WORKER_TOKEN", "") or None)
    args = ap.parse_args()
    try:
        return asyncio.run(run(args.url, args.token))
    except Exception as e:  # noqa: BLE001
        kind = "unauthorized (bad/missing token?)" if not args.token else type(e).__name__
        print(f"could not reach worker at {args.url}: {kind}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
