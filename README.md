# Argus Dispatcher

*Named for the hundred-eyed guardian of myth — because something should be watching all your agents at once.*

One cockpit to launch, watch, and steer Claude Code background sessions across **all your LAN machines** — routing each task to the box with the right hardware (`gpu:3090`) and floating "needs you" sessions to the top.

Argus sits **on top of** Claude Code's `agent view` (it does not fork or reimplement it): each machine runs a tiny **worker** (an MCP server wrapping `claude agents`), and one always-on **dispatcher** aggregates them into a global table + task router. The single defensible gap it fills: *hardware-aware fan-out across multiple persistent machines* — something `agent view` (local-only), Remote Control (one host), and cloud Claude Code (ephemeral VMs) don't do.

- 📐 Architecture, verified Claude Code internals (§2), and the reply-injection verdict (§5): [`docs/ARGUS-ARCHITECTURE-v2.md`](docs/ARGUS-ARCHITECTURE-v2.md)

> ⚠️ **Unofficial — not affiliated with Anthropic.** Argus is an independent, community-built tool. It is **not** endorsed, maintained, or supported by Anthropic. It drives the Claude Code CLI — a research-preview surface that **will** change — so Argus can break with future Claude Code updates. All such coupling is quarantined in [`worker/cc_adapter.py`](worker/cc_adapter.py), and the worker warns at startup when your installed CLI differs from the tested version. For official tooling see [claude.com/claude-code](https://claude.com/claude-code). Licensed under [Apache-2.0](LICENSE).

## Status

**Phase 0 (spike) — done ✅**  ·  **Phase 1a (local cockpit) — done ✅.** Single-machine, no network.

![Argus cockpit](docs/cockpit.svg)

```bash
# live cockpit (this machine):  s spawn · r reply · k stop · R respawn · x rm · enter/p peek · ctrl+r refresh · q quit
uv run --extra tui python tui/cockpit.py

# Phase 0 spike utilities
uv run python spike.py top                 # one-shot table of background sessions
uv run python spike.py resume-experiment   # reproduce: --resume refused; PTY attach injection works
uv run python spike.py demo                # spawn → inject a follow-up → verify → cleanup
```

**Phase 1b (worker MCP server) — done ✅.** Each machine runs an MCP Streamable-HTTP server (9 tools, bearer-token auth); the dispatcher drives it remotely.

```bash
# on each worker machine:
ARGUS_WORKER_TOKEN=secret ARGUS_WORKER_HOST=0.0.0.0 uv run --extra worker python worker/server.py
# from the dispatcher (or any machine):
ARGUS_WORKER_TOKEN=secret uv run --extra worker python dispatcher/probe.py --url http://<worker-ip>:8765/mcp
# self-managing integration test:
uv run --extra worker python dispatcher/tests/test_worker_mcp.py
```

**Phase 1c (multi-machine cockpit) — done ✅.** Point one cockpit at many workers; every row is tagged with its machine and actions (reply/stop/peek) route to the owning worker.

![Argus cluster cockpit](docs/cockpit-cluster.svg)

```bash
# tell the cockpit where the workers are (env or ~/.config/argus/workers.json), then launch:
export ARGUS_WORKERS='[{"name":"xeon","url":"http://10.0.0.2:8765/mcp","token":"secret"},
                       {"name":"rig-3090","url":"http://10.0.0.3:8765/mcp","token":"secret"}]'
uv run --extra tui --extra worker python tui/cockpit.py     # cluster mode auto-detected

# two-machine aggregation test (spins up two local workers, no second box needed):
uv run --extra worker python dispatcher/tests/test_cluster.py
```

With no workers configured, `tui/cockpit.py` runs in **local mode** (this machine only, no network).

**Phase 2 (hardware-aware routing) — done ✅.** Press **`s`** in the cockpit to dispatch a new session to a target — `any`, a label like `gpu:3090`, or `machine:xeon` — and Argus places it on the least-busy matching worker (tie-broken by free VRAM, then load).

![Argus spawn modal](docs/cockpit-spawn.svg)

**Phase 3 (durable queue + audit log) — done ✅.** Dispatches are persisted in SQLite and **queued when every matching worker is at capacity**, then placed on the first freed slot — dispatching never silently fails. Every step is written to an append-only audit log. The cockpit's `s` routes through the queue (not-yet-placed tasks show as `queue` rows) and runs the placement loop itself; a headless daemon is also available.

```bash
uv run --extra worker python -m dispatcher.taskq submit "profile the kernel" --cwd /repo --target gpu:3090
uv run --extra worker python -m dispatcher.taskq list      # task statuses (queued/running/…)
uv run --extra worker python -m dispatcher.taskq audit     # append-only command log
uv run --extra worker python -m dispatcher.taskq run       # placement daemon (uses the worker registry)
```

**Security:** a worker runs code on its machine, so treat it like an SSH endpoint. Workers require a bearer token (`ARGUS_WORKER_TOKEN`) and **refuse a non-loopback bind without one**; remote spawns are restricted to `default`/`plan` permission modes unless `ARGUS_ALLOW_BYPASS=1`; session ids and prompts are validated against injection. Transport is plain HTTP for the LAN MVP — **run workers only on a trusted, firewalled network, never exposed to the public internet**; set `ARGUS_ALLOWED_HOSTS` to turn on DNS-rebinding protection as defense-in-depth. See [`SECURITY.md`](SECURITY.md) for the threat model and how to report issues, and [`docs/REVIEW-FINDINGS.md`](docs/REVIEW-FINDINGS.md) for the deferred hardening backlog.

All Claude-Code specifics are isolated in [`worker/cc_adapter.py`](worker/cc_adapter.py) — the one adapter to update when the (research-preview) CLI changes. Tested against **Claude Code v2.1.165**; the worker prints a warning at startup if your installed CLI differs.

## Roadmap

| Phase | What | |
|---|---|---|
| 0 | Spike + truth-pinning (single machine) | ✅ |
| 1 | worker MCP server + dispatcher aggregator + TUI (multi-machine) | ✅ |
| 2 | hardware-aware routing + spawn-from-cockpit | ✅ |
| 3 | durable task queue + audit log (SQLite) | ✅ |
| 3+ | hardening & deploy: mTLS, sandbox-runtime, systemd/launchd autostart, enroll flow | ← next |
| 4 | Web cockpit | — |

## Tests

No framework — each test is a self-cleaning standalone script with a `main()`. **Offline / no-quota** (the full pass below is green):

```bash
uv run --extra worker python dispatcher/tests/test_unwrap.py      # MCP result unwrap (5 branches)
uv run python dispatcher/tests/test_router.py                      # routing + tie-break + parse_target
uv run python dispatcher/tests/test_store.py                       # task store + atomic claim
uv run python dispatcher/tests/test_taskq.py                       # capacity queue + no cross-driver double-spawn
uv run python worker/tests/test_cc_adapter.py                      # reply sanitizer · short-id · state mapping
uv run --extra worker python dispatcher/tests/test_worker_mcp.py   # real MCP server: tools + auth (read-only)
uv run --extra tui python tui/tests/test_cockpit_queue.py          # s → queue → placed
uv run --extra tui python tui/tests/test_cockpit_actions.py        # action routing + offline guard
uv run --extra tui --extra worker python tui/tests/test_cockpit_smoke.py   # live local roster (read-only)
uv run --extra worker python worker/tests/test_server_guards.py    # bind refusal + permission-mode gate
uv run python dispatcher/tests/test_cluster_degrade.py             # hung worker → offline row, fan-out bounded
uv run python dispatcher/tests/test_taskq_spawn_failure.py         # failed spawn → error, queue keeps placing
uv run python dispatcher/tests/test_registry.py                    # worker-config validation + env override
```

**Live** (spawns real `claude` sessions — uses quota, removes them after):

```bash
uv run --extra worker python dispatcher/tests/test_cluster.py      # two local workers + routed spawn + live queue
```

Deferred hardening items (carried from two deep-review passes) are tracked in [`docs/REVIEW-FINDINGS.md`](docs/REVIEW-FINDINGS.md).
