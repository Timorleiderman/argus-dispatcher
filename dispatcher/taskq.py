#!/usr/bin/env python3
"""Durable, capacity-aware task queue (spec v2 §4.2/§7.1).

A dispatch is recorded in SQLite and placed on a worker by the router. When every matching worker
is at capacity, the task stays `queued` and a later placement tick puts it on the first freed slot —
so dispatching never silently fails. Every step is written to the audit log.

CLI:
    uv run --extra worker python -m dispatcher.taskq submit "profile the kernel" --cwd /repo --target gpu:3090
    uv run --extra worker python -m dispatcher.taskq list
    uv run --extra worker python -m dispatcher.taskq audit
    uv run --extra worker python -m dispatcher.taskq run        # placement daemon (uses the worker registry)
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dispatcher import store  # noqa: E402
from dispatcher.router import choose_worker, parse_target  # noqa: E402


class TaskManager:
    """Owns the task store + places queued tasks onto a Source, capacity-bounded per worker."""

    def __init__(self, source, db_path=store.DEFAULT_DB, capacity: int = 4, actor: str = "dispatcher") -> None:
        self.source = source
        self.conn = store.connect(db_path)
        self.capacity = capacity
        self.actor = actor

    async def submit(self, prompt: str, cwd: str, *, target: dict | None = None,
                     agent: str | None = None, permission_mode: str | None = None) -> str:
        tid = store.add_task(self.conn, prompt=prompt, cwd=cwd, target=target,
                             agent=agent, permission_mode=permission_mode)
        store.audit(self.conn, "submit", actor=self.actor, task_id=tid,
                    detail={"cwd": cwd, "target": target or {}})
        return tid

    async def place_once(self) -> int:
        """Try to place every queued task; return how many were placed this tick."""
        reaped = store.requeue_stale_placing(self.conn)  # recover placements abandoned by a crash
        if reaped:
            store.audit(self.conn, "requeue_stale", actor=self.actor, detail={"count": reaped})
        queued = store.queued_tasks(self.conn)
        if not queued:
            return 0
        counts = await self._counts()
        healths = await self.source.healths()
        placed = 0
        for task in queued:
            name = choose_worker(task["target"], healths, counts, capacity=self.capacity)
            if not name:
                continue  # all matching workers full / none match — leave queued
            if not store.claim_task(self.conn, task["id"], name):
                continue  # another driver grabbed this task first — don't double-spawn
            try:
                res = await self.source.spawn_on(name, task["prompt"], task["cwd"],
                                                 agent=task.get("agent"), permission_mode=task.get("permission_mode"))
                machine, short = res.get("machine", name), res.get("short")
                store.set_task(self.conn, task["id"], status="running", worker=machine, short=short)
                store.audit(self.conn, "spawn", actor=self.actor, machine=machine, short=short, task_id=task["id"])
                counts[name] = counts.get(name, 0) + 1  # reserve the slot within this tick
                placed += 1
            except Exception as e:  # noqa: BLE001
                store.set_task(self.conn, task["id"], status="error", error=str(e))
                store.audit(self.conn, "spawn_error", actor=self.actor, machine=name, task_id=task["id"],
                            detail={"error": str(e)})
        return placed

    async def run(self, interval: float = 2.0) -> None:
        while True:
            try:
                await self.place_once()
            except Exception as e:  # noqa: BLE001
                store.audit(self.conn, "place_error", actor=self.actor, detail={"error": str(e)})
            await asyncio.sleep(interval)

    async def _counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for r in await self.source.list_sessions():
            if getattr(r, "online", True):
                counts[r.machine] = counts.get(r.machine, 0) + 1
        return counts

    def list_tasks(self, status: str | None = None) -> list[dict]:
        return store.list_tasks(self.conn, status)

    def list_audit(self, limit: int = 100) -> list[dict]:
        return store.list_audit(self.conn, limit)


def _cli() -> int:
    ap = argparse.ArgumentParser(description="Argus durable task queue")
    ap.add_argument("--db", default=str(store.DEFAULT_DB))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("submit")
    sp.add_argument("prompt")
    sp.add_argument("--cwd", required=True)
    sp.add_argument("--target", default="")
    sp.add_argument("--agent")
    sp.add_argument("--permission-mode")
    sub.add_parser("list")
    ap_audit = sub.add_parser("audit")
    ap_audit.add_argument("--limit", type=int, default=50)
    ap_run = sub.add_parser("run")
    ap_run.add_argument("--interval", type=float, default=2.0)
    ap_run.add_argument("--capacity", type=int, default=4)
    args = ap.parse_args()

    if args.cmd == "submit":
        conn = store.connect(args.db)
        target = parse_target(args.target)
        tid = store.add_task(conn, prompt=args.prompt, cwd=args.cwd, target=target,
                             agent=args.agent, permission_mode=args.permission_mode)
        store.audit(conn, "submit", actor="cli", task_id=tid, detail={"cwd": args.cwd, "target": target})
        print(f"queued {tid} → {args.target or 'any'}")
    elif args.cmd == "list":
        conn = store.connect(args.db)
        for t in store.list_tasks(conn):
            print(f"{t['id']}  {t['status']:<8} {t.get('worker') or '-':<10} {t.get('short') or '-':<10} "
                  f"{t['prompt'][:48]}")
    elif args.cmd == "audit":
        conn = store.connect(args.db)
        for a in reversed(store.list_audit(conn, args.limit)):
            print(f"{a['ts']:.0f}  {a['action']:<12} {a.get('machine') or '-':<10} "
                  f"{a.get('short') or '-':<10} {a.get('task_id') or '-'}")
    elif args.cmd == "run":
        from dispatcher.source import make_source
        tm = TaskManager(make_source(), args.db, capacity=args.capacity, actor="daemon")
        print(f"[taskq] placement loop every {args.interval}s · capacity {args.capacity}/worker · db {args.db}",
              file=sys.stderr, flush=True)
        asyncio.run(tm.run(args.interval))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
