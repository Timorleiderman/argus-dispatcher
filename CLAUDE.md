# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What Argus is

A personal **LAN orchestrator for Claude Code background sessions**. It does not fork or reimplement
Claude Code's `agent view` — it sits *on top* of it. Each machine runs a tiny **worker** (an MCP
Streamable-HTTP server wrapping that machine's `claude agents` CLI); one **cockpit/dispatcher**
aggregates every worker into a single table and routes new tasks to the box with the right hardware
(`gpu:3090`, `machine:xeon`). The one defensible gap it fills vs. official tooling: *hardware-aware
fan-out across multiple persistent machines*.

`docs/ARGUS-ARCHITECTURE-v2.md` is the design north-star (intentionally describes more than is built;
§0 has a spec-vs-built delta table). `README.md` is the authoritative phase tracker.
`docs/REVIEW-FINDINGS.md` is the deferred-hardening backlog.

## Commands

Everything runs through `uv` with phase-specific extras (`worker`, `tui`, `dispatcher`, `gpu`).

```bash
# Cockpit (local mode with no workers configured, else cluster mode auto-detected):
uv run --extra tui --extra worker python tui/cockpit.py

# Worker MCP server (one per machine):
ARGUS_WORKER_TOKEN=secret ARGUS_WORKER_HOST=0.0.0.0 uv run --extra worker python worker/server.py

# Probe a worker from elsewhere:
ARGUS_WORKER_TOKEN=secret uv run --extra worker python dispatcher/probe.py --url http://<ip>:8765/mcp

# Durable task queue (SQLite) CLI + placement daemon:
uv run --extra worker python -m dispatcher.taskq submit "prompt" --cwd /repo --target gpu:3090
uv run --extra worker python -m dispatcher.taskq list | audit | run

# Phase 0 spike (single machine, no network) — also the manual cc_adapter exerciser:
uv run python spike.py top | demo | resume-experiment
```

### Tests

**There is no test framework.** Each test is a standalone, self-cleaning script with a `main()` that
ends in `raise SystemExit(main())` and prints `... OK`. Run one by invoking its file directly — there
is no `pytest` collection, no shared fixtures. The `--extra` flags a test needs match its imports.

```bash
# Offline / no-quota (full green pass — run these to validate changes):
uv run --extra worker python dispatcher/tests/test_unwrap.py    # MCP CallToolResult unwrap branches
uv run python dispatcher/tests/test_router.py                    # routing + tie-break + parse_target
uv run python dispatcher/tests/test_store.py                     # task store + atomic claim
uv run python dispatcher/tests/test_taskq.py                     # capacity queue, no double-spawn
uv run python worker/tests/test_cc_adapter.py                    # reply sanitizer · short-id · state map
uv run --extra worker python dispatcher/tests/test_worker_mcp.py # real MCP server: tools + auth (read-only)
uv run --extra tui python tui/tests/test_cockpit_queue.py        # s → queue → placed
uv run --extra tui python tui/tests/test_cockpit_actions.py      # action routing + offline guard
uv run --extra tui --extra worker python tui/tests/test_cockpit_smoke.py  # live local roster (read-only)

# Live (spawns real `claude` sessions — uses quota, cleans up after):
uv run --extra worker python dispatcher/tests/test_cluster.py    # two local workers + routed spawn + queue
```

## Architecture

Three layers, deliberately decoupled. The dependency arrow points **down**; each layer only knows
the one below it.

```
tui/cockpit.py  (Textual UI; also hosts the placement loop)
        │
dispatcher/     source.py · router.py · taskq.py · store.py · worker_client.py · registry.py
        │   (LocalSource → cc_adapter directly  |  ClusterSource → WorkerClient → MCP → workers)
        │
worker/         server.py (MCP server) · cc_adapter.py · health.py
        │
        └── cc_adapter.py is the ONLY module that touches Claude Code internals
```

### The cc_adapter boundary (most important architectural rule)

`worker/cc_adapter.py` is the **single quarantine for all Claude-Code-specific knowledge** — every CLI
verb (`claude --bg/attach/logs/stop/respawn/rm`, `agents --json`), every file path
(`~/.claude/jobs/<short>/state.json`, `daemon/roster.json`, `projects/<enc-cwd>/<sid>.jsonl`), and
every schema. `agent view` is a research preview that **will drift**: `TESTED_CLI_VERSION = "2.1.165"`
is pinned at the top, and this is the one file to update when the CLI changes. Nothing else in the repo
should ever shell out to `claude` or read `~/.claude`. If you find yourself adding Claude-Code specifics
elsewhere, that's a bug — push it into cc_adapter.

Key verified facts encoded there (see the module docstring for the full list):
- A session's **short id** = `sessionId[:8]` (8 hex chars) — it keys `roster.json`, the jobs dir, and
  every lifecycle verb. `_check_short()` enforces `^[0-9a-f]{8}$` exactly, which blocks `--all`, path
  traversal, and flag injection through the id.
- **Reply injection is the hard part.** `claude -p --resume <id>` is *refused* while a session runs as
  a bg agent. The only working path is `send_reply()`: fork a PTY, `claude attach <short>`, wait for the
  TUI to render, type the (sanitized) text + Enter, poll `state.json.updatedAt` until the turn processes,
  then detach with Ctrl+Z. Teardown is deliberately bounded (SIGCONT→SIGHUP→SIGTERM→SIGKILL, non-blocking
  waitpid) — **a worker must never block on a stuck attach PTY.**
- `to_argus_state()` folds raw `agents --json` status + `state.json` into the normalized `ARGUS_STATES`
  enum. Priority: `busy` is authoritative (mid-turn) → "needs a human" signals (`waiting`/`needs`/
  `tempo:blocked`) → idle/done.

### Source abstraction (one UI, two backends)

`dispatcher/source.py` defines the async `Source` interface the cockpit talks to. `make_source()`
returns a **`ClusterSource` if any workers are configured, else `LocalSource`** — this is why the same
cockpit runs both single-machine (no network, calls cc_adapter in a thread) and multi-machine (fans out
to worker MCP servers). Every `Row` carries a `machine` field so actions (reply/stop/peek) route back to
the worker that owns the session. A down/slow worker degrades to a single offline row (bounded by
`asyncio.wait_for`), never stalling the whole fan-out.

### Routing & the durable queue

- `dispatcher/router.py` — **pure, I/O-free** placement functions (kept that way for trivial unit
  testing). `parse_target()` turns a cockpit string into a selector (`{}` / `{"machine": x}` /
  `{"labels": [...]}`); `choose_worker()` picks the least-busy match, tie-broken by free VRAM then load.
- `dispatcher/taskq.py` + `store.py` — dispatches are persisted in SQLite (WAL) and **queued when every
  matching worker is at capacity**, then placed on the first freed slot, so dispatching never silently
  fails. `claim_task()` uses a `WHERE status='queued'` guard + SQLite's single-writer to make placement
  safe when both the cockpit loop *and* a `taskq run` daemon drive the same DB (only one wins the claim;
  no double-spawn). Every step writes to an append-only `audit` table.

### Async/threading rule

cc_adapter calls are **blocking** (subprocess, PTY, file reads). The MCP SDK calls sync tools directly
on the event loop, and the cockpit is a Textual async app — so blocking work is always offloaded:
worker tools use `anyio.to_thread.run_sync` (PTY `send_reply` additionally bounded by a
`CapacityLimiter(4)`); `LocalSource` uses `asyncio.to_thread`. Don't call cc_adapter synchronously from
async code.

## Security model (don't regress these)

- Workers require a bearer token (`ARGUS_WORKER_TOKEN`, checked with `hmac.compare_digest`) and
  **refuse a non-loopback bind without one** (`ARGUS_INSECURE=1` overrides) — an unauthenticated
  non-loopback worker is a remote-code-execution surface.
- Remote spawns are restricted to `default`/`plan` permission modes; elevated (auto-approve) modes
  require `ARGUS_ALLOW_BYPASS=1` on the worker. Never let an unattended remote spawn auto-approve tool
  use by default.
- Untrusted input that reaches a shell verb or a path join is validated: short ids (`_check_short`),
  agent names (`_AGENT_RE`), permission modes (allowlist). `spawn()` passes the prompt after `--` so a
  prompt starting with `-` can't smuggle CLI flags. `send_reply` sanitizes control bytes before typing
  into the PTY.

## Conventions

- **Python ≥ 3.12**, `from __future__ import annotations` at the top of every module, dataclasses for
  data models, type hints throughout. Comments explain *why* (especially the non-obvious teardown,
  concurrency, and security choices), not *what*.
- Dependencies are split into optional extras in `pyproject.toml` and only list what's actually
  imported today — future-phase stacks (FastAPI, SSE/watchdog, SQLModel, JWT/mTLS) are documented in the
  architecture spec and return with their phase. Add a dep to the extra of the layer that imports it.
- The repo uses a **flat layout** (`worker/`, `dispatcher/`, `tui/`), not the `shared/`/`core/`/`api/`
  tree the spec sketches. Test dirs mirror their package (`<pkg>/tests/`).
