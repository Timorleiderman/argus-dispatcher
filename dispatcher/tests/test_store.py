#!/usr/bin/env python3
"""Unit tests for the SQLite store (in-memory, no deps beyond stdlib).

Run:  uv run python dispatcher/tests/test_store.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from dispatcher import store  # noqa: E402


def main() -> int:
    conn = store.connect(":memory:")

    tid = store.add_task(conn, prompt="hi", cwd="/r", target={"labels": ["gpu:3090"]})
    t = store.get_task(conn, tid)
    assert t["status"] == "queued" and t["target"] == {"labels": ["gpu:3090"]}, t
    assert len(store.queued_tasks(conn)) == 1

    store.set_task(conn, tid, status="running", worker="rig", short="ab12cd34")
    t = store.get_task(conn, tid)
    assert t["status"] == "running" and t["worker"] == "rig" and t["short"] == "ab12cd34", t
    assert store.queued_tasks(conn) == []
    assert t["updated_at"] >= t["created_at"]

    store.audit(conn, "spawn", actor="x", machine="rig", short="ab12cd34", task_id=tid, detail={"k": 1})
    a = store.list_audit(conn)
    assert a and a[0]["action"] == "spawn" and a[0]["detail"] == {"k": 1} and a[0]["task_id"] == tid, a

    # atomic claim: exactly one driver wins queued → placing; a second attempt is a no-op
    cid = store.add_task(conn, prompt="claim me", cwd="/r")
    assert store.claim_task(conn, cid, "alpha") is True, "first claim must win"
    assert store.claim_task(conn, cid, "beta") is False, "second claim must lose (already placing)"
    claimed = store.get_task(conn, cid)
    assert claimed["status"] == "placing" and claimed["worker"] == "alpha", claimed

    print("STORE OK · task lifecycle + audit + atomic claim")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
