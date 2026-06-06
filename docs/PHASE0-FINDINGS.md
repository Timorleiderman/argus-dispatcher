# Phase 0 — Findings (verified on this machine)

**Date:** 2026-06-05 · **Claude Code CLI:** v2.1.165 (macOS) · **Method:** live inspection of `~/.claude/` + controlled spawn/attach experiments.

These pin the parsers/verbs in [`worker/cc_adapter.py`](../worker/cc_adapter.py). Re-verify on CLI drift (agent view is a research preview).

## The headline result — reply injection (spec §5)

The #1 open question was *"how do you send a follow-up to a running background session?"* Answer, proven by experiment:

| Mechanism | Result | Evidence |
|---|---|---|
| `claude -p --resume <uuid> "<reply>"` | ❌ **Refused** while the session is a live bg agent | `Error: Session … is currently running as a background agent (bg). Use 'claude agents' to find and attach to it, or add --fork-session to branch off a copy.` |
| `--fork-session` | ⚠️ Wrong tool — branches a **copy**, doesn't continue the original | (per the error message) |
| **PTY-driven `claude attach <short>`** | ✅ **Works** — delivers a 2nd turn, session stays under the daemon | transcript 12→18 lines; new `user:"…BADGER"` → `assistant:"BADGER"`; `state.json.output.result` `ACORN`→`BADGER` |

**→ Argus's `send_reply` = PTY automation of `claude attach`.** Implementation requirements discovered the hard way:
1. Use the **short id** (`sessionId[:8]` = `roster.json` key = `daemonShort`). The full UUID gives `No job matching …`.
2. The PTY **must have a valid window size** — set `TIOCSWINSZ` (e.g. 120×40) before `exec`, or attach dies with `Too small: expected number to be >=1`.
3. Type the reply text + `\r`, wait for the turn (poll `state.json.updatedAt`), then **detach with Ctrl+Z (`\x1a`)** to keep the session alive.
4. **Teardown must be bounded/non-blocking** (found the hard way — a 160 s `SIGALRM` cap fired before a blocking `os.waitpid` returned). Headless, the `claude attach` child never becomes reapable via blocking `waitpid(pid, 0)` → it hangs forever. Fix: **`SIGCONT` first** (the child was just `SIGTSTP`'d by the Ctrl+Z detach and won't reap while stopped), then escalate `SIGHUP→SIGTERM→SIGKILL`, then `waitpid(pid, WNOHANG)` with a ~3 s cap (`reaped=False` is fine; the detached client exits on its own — verified no orphans accumulate). This matters because the worker runs `send_reply` headless, exactly this context.

Validated end-to-end through the real adapter (`spike.py demo`): `spawn ACORN → inject BADGER → verify → rm`, `ok:true`, transcript 10→18 lines, `output.result:BADGER`, session self-removed, exit 0.

Future optimization: connect to the session's `ptySock` directly (what `attach` does internally) instead of spawning an `attach` child — avoids a process per reply. Deferred past MVP.

## Verified surfaces (corrections to spec v1 §2)

- **`claude agents --json`** (TTY-free, primary read API): `[{pid, cwd, kind:"background", startedAt, sessionId, name, status}]`. `status` observed `idle|busy`; docs add `waiting`(+`waitingFor`). Note `name` is the auto-`ai-title` (or short id), **not** the short id — map ids via `roster.json`.
- **Lifecycle verbs are real hidden top-level commands**, all taking the **short id**: `claude --bg "<p>"` (prints `backgrounded · <short>`, **runs the prompt**), `attach`, `logs`, `stop` (keeps conversation), `respawn <short>|--all`, `rm`. There is **no** `send`/`dispatch`/`respond` verb.
- **`~/.claude/jobs/<short>/state.json`** — richest per-session state: `state` (`working|done`), `detail`, `tempo` (`active|idle`), `output.result` (final answer!), `intent` (seed prompt), `sessionId`, `resumeSessionId`, `daemonShort`, `cwd`, `updatedAt`, **`linkScanPath`** (→ transcript). `timeline.jsonl` = append-only `{at,state,detail,text}`.
- **Transcript** `~/.claude/projects/<enc-cwd>/<sessionId>.jsonl`; `enc-cwd` = every non-alphanumeric char → `-`. Assistant rows carry `message.usage` (per-turn tokens → free quota surfacing) + `ai-title` (human title).
- **`daemon/roster.json`** = `{proto, supervisorPid, updatedAt, workers:{<short>:{pid, sessionId, cliVersion, cwd, rendezvousSock, ptySock, dispatch{…}}}}` — the short→sessionId map and the IPC sockets.

## Still to verify in Phase 0 (open)

- [ ] Capture a real `status:"waiting"` + `waitingFor` by spawning a session that asks a question / hits a permission prompt (confirms the "needs you" signal end-to-end).
- [ ] Confirm `--permission-mode bypassPermissions|auto` requires the one-time interactive acceptance before scripted dispatch can use it (security guardrail, spec §7).
- [ ] Cross-OS schema check (Linux Xeon / i7 boxes) before Phase 1.

## How to reproduce

```bash
uv run python spike.py resume-experiment   # A) --resume refused  B) attach injection works  (self-cleaning)
uv run python spike.py top --watch         # live cross-session table
uv run python spike.py demo                # spawn → reply → verify → rm
```
