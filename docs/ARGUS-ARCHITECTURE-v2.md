# Argus Dispatcher — Architecture Spec **v2** (research-corrected)

**Author:** Timor · **Status:** Draft v2 — corrected against verified Claude Code internals (v2.1.165, June 2026)
**What this is:** The v1 spec, fact-checked against the *actual* `~/.claude/` surface on this machine + official Agent SDK / agent-view / Remote Control / MCP docs, then re-architected around the three decisions you just made.

---

## 0. Implementation status (updated 2026-06-06)

This document is the **design north-star**; it intentionally describes more than is built. The authoritative phase tracker is the [README roadmap](../README.md#roadmap); the deferred hardening backlog is [`REVIEW-FINDINGS.md`](REVIEW-FINDINGS.md). **Built: Phase 0–3** (local + multi-machine cockpit, worker MCP server, hardware-aware routing, durable SQLite queue + audit). Deltas between this spec and the current code:

| Spec says | Built today | Where |
|---|---|---|
| §5 reply injection: prefer `--resume` | `--resume` is **refused** for live bg sessions → **PTY-drives `claude attach`** (the spec's fallback) | `cc_adapter.send_reply` |
| §4.2 always-on **FastAPI** dispatcher service + MCP hub | No separate service yet — the **cockpit hosts** the placement loop; a headless `python -m dispatcher.taskq run` daemon also places. No REST/web surface. | `tui/cockpit.py`, `dispatcher/taskq.py` |
| §4.1/§4.2 **SSE event stream** + `watchdog` file-watching + token/quota tracker | **Polling** instead — cockpit refreshes `list_sessions` every ~1.5s; no SSE, no watchdog, no quota tracker yet | `dispatcher/source.py` |
| §4.2/§8 **SQLModel** mirror | **stdlib `sqlite3`** (WAL), tasks + audit only; session state is fetched live, not mirrored | `dispatcher/store.py` |
| §7/§8 **mTLS + JWT** | **bearer token** (`hmac.compare_digest`) + non-loopback-bind refusal; mTLS/Origin checks deferred to "3+" | `worker/server.py` |
| §9 repo layout (`shared/`, `dispatcher/main.py`, `mcp_hub.py`, `api/`, `core/`, `deploy/`) | **flat layout** — see the actual tree annotated in §9 below | repo root |

Everything else in §§1–8 reflects the current design and verified ground truth.

---

## 1. Context — why v2 exists

v1 was directionally right but built on several **unverified** assumptions about Claude Code's CLI verbs, file schemas, and the right control mechanism. We launched a research team (SDK deep-dive + control-surface verification + competitive landscape) **and** inspected the live `~/.claude/` tree on this box. Result: some v1 "facts" are wrong, and Anthropic has shipped most of the *single-machine* pieces Argus assumed it had to build. This v2 keeps Argus's real, defensible value and discards the parts that now duplicate official tooling.

**Your three decisions (locked):**
1. **Scope → Personal LAN orchestrator.** The middleman topology you asked about: you run **(a) one `dispatcher` service** (always-on, on a trusted box) and **(b) one tiny `worker` app per machine** that wraps that machine's `claude agents` and talks to the dispatcher. Your cockpit points at the dispatcher; the dispatcher reaches each worker.
2. **Worker control → build ON agent view.** Each machine's unit of work is an **agent-view background session** (`claude --bg` + the `claude agents` supervisor). The worker wraps the *official* surface; it does not reimplement supervision.
3. **Transport → MCP Streamable HTTP.** Each worker is an **MCP server**; the dispatcher is the **MCP client/aggregator**. Bonus: Claude itself can then call a worker as a tool (one machine dispatches to another).

**The one defensible gap Argus fills:** *hardware-aware fan-out and routing across multiple of your own persistent LAN machines.* Everything official stops at the machine boundary — agent view is explicitly "sessions are local," Remote Control is one host, cloud Claude Code is ephemeral GitHub-cloned VMs. None route "this job needs the 3090 → land it on the 3090 box" and aggregate every machine into one cockpit.

---

## 2. Verified ground truth (corrects v1 §2)

Inspected live on this machine + cross-checked against `code.claude.com/docs`. **Isolate every Claude-Code-specific path/verb below in one `cc_adapter` module** — these are research-preview surfaces and *will* drift (pin the tested CC version on enroll).

| v1 claim | Reality (verified) | Verdict |
|---|---|---|
| `~/.claude/daemon/roster.json` = "list of running sessions" | EXISTS, but is a **`workers` map** keyed by short id: `{proto, supervisorPid, updatedAt, workers:{<short>:{pid, sessionId, cliVersion, cwd, rendezvousSock, ptySock, dispatch:{...}, decModes}}}`. Sockets live at `/tmp/cc-daemon-<uid>/<hash>/rv/<short>.sock` + `/spare/*.pty.sock`. | ⚠️ schema wrong |
| Control verbs `claude --bg / attach / logs / stop / respawn / rm` | **ALL REAL** (hidden top-level commands). `claude --bg "<p>"` spawns + prints short id; `attach <id>` (PTY, detach Ctrl+Z); `logs <id>`; `stop <id>` (keeps conversation); `respawn <id>\|--all`; `rm <id>` (deletes session+worktree). | ✅ correct |
| (implied) some `respond`/`send` verb to reply to a bg session | **DOES NOT EXIST.** No `claude send/dispatch`. Non-interactive reply must come from `claude -p --resume <id>` or PTY-scripting `attach`. | ⚠️ this is the key risk (see §5) |
| `~/.claude/projects/<proj>/<session-id>.jsonl` transcript | EXISTS. Line `type`s: `mode, permission-mode, file-history-snapshot, user, attachment, last-prompt, ai-title, assistant`. Assistant rows carry `message.usage` (**per-turn tokens → free quota surfacing**) + `stop_reason`; `ai-title` gives a human session title; `isSidechain` flags subagent turns. **Daemon bg sessions write here too** (short id = prefix of the full session UUID). | ✅ correct + richer |
| (missing) per-job state | `~/.claude/jobs/<short>/state.json` = `{state, detail, tempo, output, inFlight:{tasks,queued,kinds}, respawnFlags, sessionId, resumeSessionId, cwd, backend:"daemon", createdAt, updatedAt}` + `timeline.jsonl` (append-only `{at,state,detail,text}`) + `recap.trigger` + `tmp/`. **Cleaner state/event source than parsing transcripts.** | 🌟 new surface |
| (missing) supported scripting interface | **`claude agents --json`** → `[{pid, cwd, kind:"background", startedAt, sessionId, name, status}]`. `status` seen = `idle\|busy`; docs add `waiting` + `waitingFor` (the "needs you" signal). TTY-free. **This is Argus's primary read API.** | 🌟 use this, not raw roster.json |
| Sessions die on sleep/shutdown | Survive **sleep**; die on **shutdown**. Recover with `claude respawn --all`. Daemon keeps a pre-spawned "spare" pool and "claims" spares for new sessions. | ✅ correct (refined) |
| Auth / quota | OAuth/subscription via `claude auth login` (daemon auto-refreshes tokens) or `ANTHROPIC_API_KEY`. **From 2026-06-15, Agent SDK + `claude -p` draw from a separate monthly "Agent SDK credit" pool**; N parallel sessions burn ~N× faster. | ⚠️ plan for it |
| Remote control of a machine doesn't exist | `claude remote-control` EXISTS: Anthropic-hosted relay, **outbound-only**, drives one host from claude.ai/code or the mobile app, capacity 32, spawn `same-dir\|worktree\|session`. **Per-host, not multi-machine.** | 🌟 build AROUND, don't duplicate |

**Still to verify (carried from the Phase-0 spike — open):**
- A real `status:"waiting"` + `waitingFor` captured live (spawn a session that asks a question / hits a permission prompt) → confirms the "needs you" signal end-to-end.
- That `--permission-mode bypassPermissions|auto` requires the one-time interactive acceptance before scripted dispatch can use it (security guardrail, §7).
- Cross-OS schema check on the Linux Xeon / i7 boxes — everything above is pinned on macOS (CC v2.1.165) only.

---

## 3. Build ON vs build AROUND

**Build ON (do not reinvent):**
- **Agent view machinery** — `claude agents --json` (read) + `claude --bg/attach/logs/stop/respawn/rm` (lifecycle). The worker is a thin wrapper; the supervisor handles crash-recovery, the spare pool, persistence.
- **Agent SDK / headless `stream-json`** — for reply injection, interrupts, and permission guardrails (see §5).
- **MCP Streamable HTTP** — worker↔dispatcher transport (built-in session ids + reconnect/redelivery; no bespoke protocol to maintain).
- **`sandbox-runtime` + permission modes** — execution safety (see §7).

**Build AROUND (interoperate, don't compete):** Remote Control / Dispatch / mobile push (device axis — Anthropic owns it); Claude Code on the web / Managed Agents / ultrareview (ephemeral cloud VMs — Argus is the opposite: your persistent hardware); agent teams (single-host multi-agent — Argus composes *machines*, not teammates).

---

## 4. Target architecture v2

```
                 ┌──────────────────────────────────────────┐
   you ─ TUI ───▶│              DISPATCHER                    │
   / Web UI      │  FastAPI + SQLite(WAL) + MCP CLIENT hub    │
                 │  • machine registry (labels: gpu:3090…)    │
                 │  • session mirror (from agents --json)     │
                 │  • task queue + hardware-aware router      │
                 │  • token/quota + audit log                 │
                 └───┬───────────────────────────────┬───────┘
        MCP Streamable HTTP (LAN, token-auth)  │      │
                     ▼                                ▼
        ┌──────────────────────────┐    ┌──────────────────────────┐
        │  WORKER (Xeon)           │    │  WORKER (i7/3090)        │
        │  = MCP SERVER            │    │  = MCP SERVER            │
        │  tools: list/spawn/reply │    │  tools: list/spawn/reply │
        │  /stop/respawn/rm/logs   │    │  /stop/respawn/rm/logs   │
        │  + SSE event stream      │    │  + SSE event stream      │
        │  + health (psutil/nvml)  │    │  + health (psutil/nvml)  │
        └───────────┬──────────────┘    └───────────┬──────────────┘
        wraps cc_adapter:                wraps cc_adapter:
        claude agents --json /           claude agents --json /
        --bg / attach / stop …           --bg / attach / stop …
        watch jobs/<id>/{state,timeline} watch jobs/<id>/{state,timeline}
                    ▼                                ▼
        ┌──────────────────────────┐    ┌──────────────────────────┐
        │ Claude Code supervisor   │    │ Claude Code supervisor   │
        │ + agent-view bg sessions │    │ + agent-view bg sessions │
        └──────────────────────────┘    └──────────────────────────┘
```

**Topology note (answers "do we need a middleman?"):** Yes. On a trusted LAN, inbound to workers is fine, so each worker is the **MCP server** and the dispatcher is the **MCP client** — the natural MCP shape, and it makes a worker callable by Claude too. (v1's "worker dials out" was a NAT workaround we don't need on a LAN; revisit only if you later add an off-LAN machine, then put a relay in front of the dispatcher or invert to worker-as-client long-poll.)

### 4.1 Worker (`worker/`) — one per machine, an MCP server
- **`cc_adapter.py`** — the *only* file that knows Claude-Code specifics. Wraps `claude agents --json`, `claude --bg`, `attach/logs/stop/respawn/rm`, and watches `~/.claude/jobs/<id>/{state.json,timeline.jsonl}` (via `watchdog`) for state/events.
- **MCP tools exposed:** `list_sessions`, `spawn_session(prompt, cwd, agent?, permission_mode?, worktree?)`, `send_reply(session_id, text)` (mechanism = §5 spike result), `stop/respawn/rm(session_id)`, `tail_logs(session_id)`, `health()`.
- **Event stream:** SSE channel pushing session state transitions (from `timeline.jsonl` + `agents --json` diffs) and health/heartbeat to the subscribed dispatcher.
- **Health:** `psutil` (load/disk) + optional `pynvml`/`nvidia-smi` (free VRAM) → feeds router placement + label auto-detection (`gpu:3090`, `os:linux`).

### 4.2 Dispatcher (`dispatcher/`) — one, always-on
- **FastAPI** UI/REST + **MCP client hub** (one client per enrolled worker, subscribes to each SSE stream).
- **Registry** (machines + labels + health), **session mirror** (aggregated `agents --json` across all machines), **task queue + hardware-aware router** (label/VRAM/availability), **audit log**, **token/quota tracker** (sum `message.usage` from transcripts).
- **SQLite (WAL) + SQLModel.** Source of truth for *who/what's queued*; session state is a mirror reconciled from workers on (re)connect.

### 4.3 Clients
- **TUI cockpit (`argus top`)** — Textual: one row per session across all machines, "needs you" (`status:waiting`) floats to top, color state dot. Keys (as built): `s` spawn · `r` reply · `k` stop · `R` respawn · `x` rm · `enter`/`p` peek · `ctrl+r` refresh · `q` quit.
- **Web UI (phase 4)** — same view + worktree diff viewer.

---

## 5. The reply-injection problem (the #1 risk) + Phase-0 spikes

There is **no supported non-interactive "send a follow-up to a running bg session" verb.** Three candidate mechanisms, ranked; **Phase 0 must decide empirically:**

1. **`claude -p --resume <full-session-uuid> --output-format stream-json "<reply>"`** (preferred). Ground-truth insight: daemon bg sessions *do* write their transcript to `~/.claude/projects/<slug>/<uuid>.jsonl` — the same store `--resume` reads — so this has a real chance of working. **Unknown to spike:** does resume deliver the turn to the *live daemon process*, or fork a *second* process off the transcript (conflicting with the supervisor)? Test against `idle` vs `busy` vs `stopped` sessions.
2. **Agent SDK `ClaudeSDKClient`** (Python) — clean multi-turn streaming, `interrupt()`, `set_permission_mode()`, `can_use_tool` callback. Great control, **but** likely owns its *own* subprocess and may not attach to a daemon session (same open question as #1). If the worker drives sessions purely via SDK it gains control but *loses* agent-view supervision — conflicts with decision #2. Keep as fallback/alt.
3. **PTY-script `claude attach <id>`** (last resort) — feed stdin to the PTY, detach. Always works, but lossy/fragile.

**Decision rule:** if spike #1 works cleanly → worker `send_reply` = `--resume` (best of both: agent-view supervision *and* non-interactive replies). Else → PTY-attach fallback, and evaluate going SDK-native for *new* sessions.

**Other Phase-0 spikes:** pin the exact `agents --json` + `state.json` schemas on each OS; confirm the `waiting`/`waitingFor` signal actually appears when a session asks a question; confirm `bypassPermissions`/`auto` requires the one-time interactive acceptance (per agent-view docs) before scripted dispatch can use it.

---

## 6. Corrected session-state model

Map the **real** states (from `agents --json`.status, `jobs/<id>/state.json`.{state,tempo,detail}, `timeline.jsonl`, and daemon.log settle reasons) into Argus's enum:

| Argus state | Detected from | Notes |
|---|---|---|
| `queued` | dispatcher task queue (pre-spawn) | Argus-side only |
| `starting` | spawned, not yet in `agents --json` | transient |
| `working` | `status:busy` / `state:working` + `tempo:active` | |
| `waiting_input` | `status:waiting` (+`waitingFor`) | **floats to top of cockpit** |
| `idle` | `status:idle` / `detail:"(idle — send a prompt)"` | done-with-turn, alive |
| `done` | daemon.log `bg settled <id> (done)` | |
| `error` | daemon.log `(crashed)` / SDK error result | |
| `killed` | `bg settled <id> (killed)` / after `stop` | conversation kept; `respawn` to revive |

---

## 7. Security model (updated)

- **LAN-only + token-auth + Origin check** on every MCP call (MCP spec mandates Origin validation against DNS-rebinding; bind to LAN/VPN, firewall off the internet). Per-worker bearer token; short-TTL single-use bootstrap token for enroll; mTLS as a hardening phase.
- **Never run workers as root** (Claude Code refuses root with `--dangerously-skip-permissions` anyway).
- **`bypassPermissions` guardrails:** never default it for remote/unwatched sessions; require explicit per-task opt-in *and* honor CC's rule that the mode be interactively accepted once on that machine first. Prefer `auto` (classifier) or `default`. If/when worker drives via SDK, gate with the **`can_use_tool` callback** (fires even under bypass) + deny-rules.
- **Sandboxing:** for unattended dispatch, run sessions under Anthropic's open-source **`sandbox-runtime`** (filesystem isolation **and** network-egress allowlist — both are required; without egress control a prompt-injected agent can exfiltrate SSH keys).
- **Audit log:** every command (who/what/when/which session/which machine) appended immutably on the dispatcher.
- **Blast radius:** dispatcher compromise is worst-case → keep it on your most trusted box.

---

## 8. Tech stack

*Planned vs as-built (Phase 0–3) — see §0. The right column is what `pyproject.toml` installs today.*

- **Worker:** Python ≥3.12 · official **MCP Python SDK** (Streamable HTTP server, via Starlette/Uvicorn) · `psutil` (+ optional `pynvml`) · subprocess wrapper around `claude`. *(Planned `watchdog` for SSE events — not yet used; polling instead.)*
- **Dispatcher:** Python ≥3.12 · MCP **client** + stdlib **`sqlite3`** (WAL) for the queue/audit. *(Planned FastAPI/Uvicorn service, SQLModel, `python-jose` JWT — deferred to "3+"; today the cockpit is the dispatcher.)*
- **TUI:** Textual. **Web (phase 4):** React on a future FastAPI backend.
- **Packaging:** `uv`; worker to ship as a `pipx`-installable CLI + systemd unit / launchd plist (deploy phase).

---

## 9. Repo layout

**Planned (target)** — kept for direction; the FastAPI/SSE/protocol/deploy pieces arrive with their phases:

```
argus/
├── shared/protocol.py        # pydantic models = single source of truth for MCP tool I/O + events
├── worker/{server,cc_adapter,reply,health}.py + tests/
├── dispatcher/{main(FastAPI),mcp_hub(SSE),api/,core/} + tests/
├── tui/cockpit.py
└── deploy/{dispatcher.service, worker.service, worker.plist}
```

**Actual (as built, Phase 0–3)** — flat; `send_reply` lives inside `cc_adapter` (no separate `reply.py`); the dispatcher is a client library + cockpit, not yet a service:

```
ArgusDispatcher/
├── spike.py                  # Phase-0 truth-pinning utilities
├── worker/
│   ├── cc_adapter.py         # ⚠️ ALL Claude-Code specifics: verbs, paths, send_reply (PTY attach)
│   ├── server.py             # MCP Streamable-HTTP server: 9 tools + bearer auth
│   ├── health.py             # psutil + nvml/nvidia-smi, label auto-detect
│   └── tests/test_cc_adapter.py
├── dispatcher/
│   ├── source.py             # Local/Cluster Source (the cockpit's backend)
│   ├── worker_client.py      # async MCP client for one worker
│   ├── registry.py           # worker list (env / ~/.config/argus/workers.json)
│   ├── router.py             # pure hardware-aware placement (label/VRAM/load)
│   ├── store.py · taskq.py   # SQLite durable queue + audit · TaskManager + CLI
│   ├── probe.py              # connectivity probe
│   └── tests/{unwrap,router,store,taskq,worker_mcp,cluster}.py
└── tui/
    ├── cockpit.py            # Textual cockpit (hosts the placement loop)
    └── tests/{cockpit_smoke,cockpit_actions,cockpit_queue}.py
```

---

## 10. Phased roadmap (revised — spike-first)

> **Note:** delivery renumbered since this was written — durable queue + audit shipped as its own **Phase 3**, and the hardening items below (mTLS, sandbox-runtime, autostart, enroll) are now tracked as **"3+"**. The [README roadmap](../README.md#roadmap) is the authoritative status; this list is the original plan.

- **Phase 0 — Spikes & truth-pinning (½–1 day, one machine, no network).**
  `spike.py`: dump + pin schemas of `claude agents --json`, `jobs/<id>/state.json`, `timeline.jsonl`; `claude --bg` a prompt in a repo; print a live Rich table from `agents --json` + `timeline.jsonl`; **resolve §5** by testing `claude -p --resume <uuid>` against idle/busy/stopped sessions (does it continue the *same* session or fork?). Output: the chosen `send_reply` mechanism + pinned parsers in `cc_adapter.py`.
- **Phase 1 — MVP, two machines (2–3 days).** Worker MCP server (`list_sessions`, `spawn_session`, `send_reply`, event SSE); dispatcher MCP hub + `GET /sessions` (aggregated) + in-memory mirror; TUI global read-only table + reply. **Success = from your laptop, see + answer a `waiting` session running on the Xeon.**
- **Phase 2 — Tasks & routing (2–3 days).** SQLite persistence; task queue; **hardware-aware routing (label + free VRAM)**; `stop/respawn/rm`; worktree-aware spawn + "unmerged worktree" warning on `rm`; per-session token/quota surfacing.
- **Phase 3 — Hardening (2–3 days).** mTLS, audit log, reconnect/resync correctness, `bypassPermissions`/sandbox guardrails, `sandbox-runtime` integration, systemd/launchd autostart, `respawn --all`-on-boot policy.
- **Phase 4 — Web cockpit (optional, ~1 wk).** React UI, live log streaming, worktree diff viewer, multi-user tokens.
- **Phase 5 — Product surface (optional).** Multi-tenant (Postgres), org/team tokens, quota dashboards, pluggable agent backends.

---

## 11. Open decisions (resolve before Phase 1 — non-blocking; sensible defaults noted)

1. **Dispatcher host** — Xeon (always-on, default) vs a dedicated mini-box/VM.
2. **Auto-`respawn --all` on worker boot** — manual (default, safer) vs automatic.
3. **Off-LAN access ever?** If yes later, front the dispatcher with a VPN/relay rather than exposing worker MCP ports (default: LAN/VPN only).
4. **Quota policy** — concurrency cap per machine + `--max-budget-usd` per task (recommended given the 2026-06-15 Agent SDK credit change).

---

## 12. Verification

- **Phase 0:** run `spike.py` on this machine; confirm it lists the 3 live sessions via `agents --json`, spawns + tails a new bg session, and prints which `send_reply` mechanism works (with raw evidence). Pin schemas into `cc_adapter.py` tests.
- **Phase 1:** integration test across two machines — spawn a session on machine B from the dispatcher, make it ask a question, confirm it shows as `waiting` in the TUI, reply, confirm it resumes. Assert MCP reconnect/resync after a worker restart.
- **Unit:** `cc_adapter` parsers tested against pinned fixture JSON; router tested for label/VRAM placement; auth/Origin/token middleware tested for reject paths.

---

## 13. First prompt to hand Claude Code (Phase 0)

> Implement **Phase 0** of `ARGUS-ARCHITECTURE-v2.md`: a single-machine Python 3.12 `spike.py` that (a) calls `claude agents --json` and prints a live-updating Rich table of background sessions with their `status`, pinning and printing the raw schema once; (b) launches a session via `claude --bg "<prompt>"` in a given repo and tails its `~/.claude/jobs/<short>/timeline.jsonl` + `state.json`, printing state transitions and any `waiting`/`waitingFor`; and (c) **resolves the reply-injection question**: given the session's full UUID, test whether `claude -p --resume <uuid> --output-format stream-json "<reply>"` delivers a follow-up turn to that same session (vs forking a new process), trying it against an idle, a busy, and a stopped session, and report the result. Use `watchdog` for file events and `rich` for the table. Keep every Claude-Code-specific path/verb in a single `cc_adapter.py`. Clean up (`claude rm`) any sessions the spike creates.

---
*End of spec v2. All Claude-Code specifics verified on CLI v2.1.165, 2026-06-05; treat agent view / Remote Control / `agents --json` schema as research-preview and version-pin them.*
