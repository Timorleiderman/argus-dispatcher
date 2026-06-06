"""SQLite persistence for the dispatcher: the task queue + an append-only audit log (spec v2 §4.2/§8).

Stdlib sqlite3 (WAL) — zero ops, plenty for personal/small-team scale. The connection is created
and used on one thread (the dispatcher's event loop); writes are small and local.

Task lifecycle: queued → placing → running → (done | error | canceled).
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Optional

DEFAULT_DB = Path.home() / ".config" / "argus" / "argus.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
  id              TEXT PRIMARY KEY,
  prompt          TEXT NOT NULL,
  cwd             TEXT NOT NULL,
  target          TEXT NOT NULL DEFAULT '{}',
  agent           TEXT,
  permission_mode TEXT,
  status          TEXT NOT NULL DEFAULT 'queued',
  worker          TEXT,
  short           TEXT,
  result          TEXT,
  error           TEXT,
  created_at      REAL NOT NULL,
  updated_at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status, created_at);

CREATE TABLE IF NOT EXISTS audit (
  id       INTEGER PRIMARY KEY AUTOINCREMENT,
  ts       REAL NOT NULL,
  action   TEXT NOT NULL,
  actor    TEXT,
  machine  TEXT,
  short    TEXT,
  task_id  TEXT,
  detail   TEXT
);
"""


def connect(path: str | Path = DEFAULT_DB) -> sqlite3.Connection:
    p = Path(path)
    if p.parent and not p.parent.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), isolation_level=None)  # autocommit
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.executescript(_SCHEMA)
    return conn


def _now() -> float:
    return time.time()


# ---- tasks ----
def add_task(conn, *, prompt: str, cwd: str, target: Optional[dict] = None,
             agent: Optional[str] = None, permission_mode: Optional[str] = None) -> str:
    tid = uuid.uuid4().hex[:12]
    t = _now()
    conn.execute(
        "INSERT INTO tasks(id,prompt,cwd,target,agent,permission_mode,status,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,'queued',?,?)",
        (tid, prompt, cwd, json.dumps(target or {}), agent, permission_mode, t, t),
    )
    return tid


def set_task(conn, tid: str, **fields) -> None:
    if not fields:
        return
    fields["updated_at"] = _now()
    cols = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE tasks SET {cols} WHERE id=?", (*fields.values(), tid))


def claim_task(conn, tid: str, worker: str) -> bool:
    """Atomically move a task queued → placing; return True iff THIS caller won the claim.

    The guard ``WHERE status='queued'`` + SQLite's single-writer (WAL) make placement safe when
    more than one driver runs against the same DB (e.g. the cockpit's loop and a `taskq run`
    daemon) — only one of them flips the row, the other gets rowcount 0 and skips the task.
    """
    cur = conn.execute(
        "UPDATE tasks SET status='placing', worker=?, updated_at=? WHERE id=? AND status='queued'",
        (worker, _now(), tid),
    )
    return cur.rowcount == 1


def requeue_stale_placing(conn, older_than: float = 60.0) -> int:
    """Return tasks stranded in 'placing' back to 'queued'; returns how many were reaped.

    ``claim_task`` flips queued → placing, then the placer spawns and sets running|error. If the
    driver process dies in between, the row is stuck in 'placing' forever (``queued_tasks`` won't
    see it) — a silent dispatch loss. Re-queue only rows whose ``updated_at`` is older than
    *older_than* (well above a live spawn's bound, ≤30s MCP) so a placement still in flight is never
    yanked out from under itself.
    """
    now = _now()
    cur = conn.execute(
        "UPDATE tasks SET status='queued', updated_at=? WHERE status='placing' AND updated_at < ?",
        (now, now - older_than),
    )
    return cur.rowcount


def _task(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["target"] = json.loads(d.get("target") or "{}")
    return d


def get_task(conn, tid: str) -> Optional[dict]:
    r = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    return _task(r) if r else None


def list_tasks(conn, status: Optional[str] = None) -> list[dict]:
    if status:
        rows = conn.execute("SELECT * FROM tasks WHERE status=? ORDER BY created_at", (status,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM tasks ORDER BY created_at").fetchall()
    return [_task(r) for r in rows]


def queued_tasks(conn) -> list[dict]:
    return list_tasks(conn, "queued")


# ---- audit ----
def audit(conn, action: str, *, actor: Optional[str] = None, machine: Optional[str] = None,
          short: Optional[str] = None, task_id: Optional[str] = None, detail: Optional[dict] = None) -> None:
    conn.execute(
        "INSERT INTO audit(ts,action,actor,machine,short,task_id,detail) VALUES(?,?,?,?,?,?,?)",
        (_now(), action, actor, machine, short, task_id, json.dumps(detail) if detail is not None else None),
    )


def list_audit(conn, limit: int = 100) -> list[dict]:
    rows = conn.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        if d.get("detail"):
            d["detail"] = json.loads(d["detail"])
        out.append(d)
    return out
