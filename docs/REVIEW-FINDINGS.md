# Code Review — findings & disposition (2026-06-06)

Deep multi-reviewer pass over the Phase 0–1c baseline (cc_adapter, worker MCP server, dispatcher, cockpit, tests). Severity → disposition. **Fixed** items landed in the hardening commit; **Deferred** are tracked for later.

## 🔴 Security — Fixed
| # | Issue | Fix |
|---|---|---|
| S1 | `permission_mode` passed straight through → remote `bypassPermissions` spawn (spec §7) | `spawn_session` allowlists `{default, plan}`; elevated modes gated behind `ARGUS_ALLOW_BYPASS=1` |
| S2 | `short` ids unvalidated → `--all` mass-ops + path traversal in `read_state`/`transcript_path` | `_check_short` (`^[0-9a-f]{6,}$`) on every verb; readers return empty for bad ids |
| S3 | argv flag-injection via `prompt` | `claude --bg … -- <prompt>`; `agent` validated `^[A-Za-z0-9_-]+$` |
| S4 | open server when `TOKEN=""` + non-constant-time compare + `0.0.0.0` bind | `hmac.compare_digest`; refuse non-loopback bind w/o token unless `ARGUS_INSECURE=1`; loud warning |
| S5 | control-char injection into reply PTY (`\x1a`/`\x03`) | strip all control bytes from reply text before write |

## 🟠 Correctness / robustness — Fixed
| # | Issue | Fix |
|---|---|---|
| C1 | sync MCP tools block the event loop (verified in SDK `func_metadata.py`) | all worker tools `async` + `anyio.to_thread.run_sync`; `CapacityLimiter(4)` around `send_reply` |
| C2 | no per-call response timeout → a hung worker stalls refresh ~300s | `read_timeout_seconds`/`sse_read_timeout` on the client; `asyncio.wait_for` per worker in `ClusterSource` |
| C3 | partial-JSON crash in `read_timeline`/`transcript_rows` | per-line `json.loads` guarded (tolerate live-written tail) |
| C4 | registry crashes on bad JSON / missing fields; dup names silently drop workers | `load_workers` validates + rejects malformed config and duplicate names with clear errors |
| C5 | cockpit selection race (action on wrong session); double-fire; offline rows unguarded | row captured at keypress + passed in; verbs `exclusive` per group; central `_actionable` guard; added missing `action_peek` |
| C6 | `send_reply` `ok` from line-growth; `sent` set on failed write; no SIGCONT for stopped child | `ok = sent and advanced`; `sent` only after clean write; attach-error bail; `SIGCONT` before kill escalation |
| C7 | `to_argus_state` never returned `done` | finished sessions now map to `done` |

## 🟡 Medium / Low — Deferred (tracked)
- Tool errors surface raw `claude` stderr/paths to the client → sanitize + log server-side.
- `health`: `cpu_percent(interval=0.1)` (now off-loop, but still 100ms/thread); GPU `gpu:<model>` label regex is fragile; per-row `nvidia-smi` parse should not drop all GPUs on one bad row.
- `probe.py` reports connection-refused vs 401 by guessing from token presence → unwrap the ExceptionGroup to distinguish.
- `_unwrap` `{"result"}` heuristic + dict tools rely on the text fallback → annotate worker dict tools with concrete output schemas.
- cockpit: refresh error-spam dedupe; cursor-restore clamps to nearest instead of row 0; `WorkerClient.respawn` wrapper for symmetry.
- `_run` should catch `TimeoutExpired`→`RuntimeError` and `start_new_session=True` for clean process-group teardown.
- `pty.fork` from a threadpool thread is a known fork-from-multithreaded hazard (fork+exec mitigates in practice) → consider a pre-created PTY + `posix_spawn` later.

## Tests added
- `dispatcher/tests/test_unwrap.py` — `_unwrap` unit (5 branches).
- `tui/tests/test_cockpit_actions.py` — FakeSource: action **routing** to the right machine, offline-row guarding, selection-at-keypress.
- `dispatcher/tests/test_worker_mcp.py` — added security regressions (bypassPermissions + `--all` rejected).

---

# Code Review — pass 2 (2026-06-06, post Phase-3)

Second deep multi-reviewer pass over the **full** Phase 0–3 codebase (4 parallel reviewers: security, concurrency, architecture, tests), every concrete claim re-verified against source. The earlier "CRITICAL" race claims did **not** survive verification (single-driver `place_once` is serialized by `exclusive` workers / a sequential `run()` loop; the cockpit captures selection at keypress). The real, verified defects below were fixed.

## Fixed
| # | Sev | Issue | Fix |
|---|---|---|---|
| P2-1 | MED | Two placement drivers on one DB (cockpit loop + `taskq run`) both place a task → **double-spawn** | `store.claim_task` does an atomic `UPDATE … WHERE status='queued'`; `place_once` skips a task it didn't win (SQLite single-writer = one winner) |
| P2-2 | MED | Reply sanitizer **deleted** control bytes → multi-line replies glued into one word (`"a\nb"`→`"ab"`) | `_sanitize_reply` turns control runs into a single space, then collapses+trims |
| P2-3 | LOW | `send_reply` transcript reads (`read_text`) sat outside structured handling → raise on file-vanish | `_count_lines` helper tolerant of `OSError`/missing file |
| P2-4 | LOW | GPU label took the last token → `RTX 4090 Ti` became `gpu:ti` | prefer the token containing a digit → `gpu:4090` |
| P2-5 | LOW | `_check_short` accepted `6+` hex; shorts are exactly `sessionId[:8]` | tightened to `^[0-9a-f]{8}$` (pins the documented invariant) |
| P2-6 | LOW | `WorkerClient` had no `respawn()` wrapper (asymmetry; `ClusterSource` called `.call(...)` directly) | added `respawn()`; `ClusterSource.respawn` now uses it |
| P2-7 | LOW | `spawn` didn't check `cwd` exists → cryptic `claude --bg` failure | `cc.spawn` raises a clear error worker-side if `cwd` isn't a dir |

## Still deferred → "3+ hardening" phase
- **Observability:** no `logging` anywhere (only startup prints) → add structured logs at worker+dispatcher.
- **Audit coverage:** only `taskq` writes audit rows; cockpit's direct reply/stop/rm and worker tool calls are unaudited (spec §7 wants every command logged).
- **Transport hardening:** DNS-rebinding protection off (`server.py`, token-mitigated); plain HTTP / no mTLS; add `allowed_hosts`/`allowed_origins`.
- **Spec items not yet built (known):** always-on FastAPI dispatcher + MCP hub, SSE event stream (today the cockpit polls every 1.5s), token/quota tracker, sandbox-runtime. (Carried from pass-1 deferred: `probe.py` error classification, `_unwrap` schema annotations, `_run` `TimeoutExpired` handling, `pty.fork` hazard.)

## Tests added (pass 2)
- `worker/tests/test_cc_adapter.py` — `_sanitize_reply` (multi-line + control bytes), `_check_short` (exact-8 + rejects), `to_argus_state` (10-case table — the "needs you" mapping).
- `dispatcher/tests/test_store.py` — atomic `claim_task` (first wins, second is a no-op).
- `dispatcher/tests/test_taskq.py` — two managers on one DB file → exactly one wins the claim (no cross-driver double-spawn).
