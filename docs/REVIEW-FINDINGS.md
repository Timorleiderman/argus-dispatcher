# Hardening backlog — deferred from the Phase 0–3 review

Two deep multi-reviewer passes (2026-06-06) over the Phase 0–3 codebase fixed every surfaced
security + correctness defect (S1–S5, C1–C7, P2-1–P2-7); those shipped in the hardening commit and
the detail lives in git history. What remains below is the **deferred work**, carried into the
**"3+" hardening phase** (see the [README roadmap](../README.md#roadmap)).

## Transport & security hardening
- **mTLS / HTTPS:** transport is still plain HTTP, so a bearer token crosses the wire in cleartext
  (LAN-only mitigation). Add an HTTPS/mTLS option. *(DNS-rebinding protection is now opt-in via
  `ARGUS_ALLOWED_HOSTS`/`ARGUS_ALLOWED_ORIGINS` — `worker/server.py`; was previously hard-off.)*
- **`sandbox-runtime`:** run unattended dispatched sessions under filesystem + network-egress
  isolation (spec §7) — not yet integrated.
- **`bypassPermissions` guardrail:** confirm CC's one-time interactive acceptance is required before
  scripted dispatch can use `bypassPermissions`/`auto` (spec §7).

## Observability & audit
- **Logging:** no structured `logging` anywhere (only startup prints) → add at worker + dispatcher.
- **Audit coverage:** only `taskq` writes audit rows; the cockpit's direct reply/stop/rm and the
  worker tool calls are unaudited (spec §7 wants every command logged).

## Not-yet-built spec items
- Always-on **FastAPI dispatcher + MCP hub** (today the cockpit hosts the placement loop; a headless
  `python -m dispatcher.taskq run` daemon also places).
- **SSE event stream** + `watchdog` file-watching (today the cockpit polls `list_sessions` every ~1.5s).
- **Token/quota tracker** (sum `message.usage` from transcripts).

## Robustness nits (low priority)
- Tool errors surface raw `claude` stderr/paths to the client → sanitize + log server-side.
- `health`: `cpu_percent(interval=0.1)` is still 100ms/thread; the `gpu:<model>` label regex is
  fragile; a single bad `nvidia-smi` row shouldn't drop all GPUs.
- `probe.py`: distinguish connection-refused vs 401 by unwrapping the ExceptionGroup (instead of
  guessing from token presence).
- `_unwrap`: annotate worker dict tools with concrete output schemas instead of the text fallback.
- cockpit: refresh error-spam dedupe; cursor-restore clamps to nearest row.
- `_run`: catch `TimeoutExpired`→`RuntimeError`; `start_new_session=True` for clean process-group
  teardown.
- `pty.fork` from a threadpool thread is a fork-from-multithreaded hazard (fork+exec mitigates in
  practice) → consider a pre-created PTY + `posix_spawn`.
