"""cc_adapter — the ONLY module that knows Claude Code internals.

Verified against Claude Code CLI **v2.1.165** (macOS), 2026-06-05. `agent view` is a research
preview: pin ``TESTED_CLI_VERSION`` and re-verify on drift. Keeping every Claude-Code specific
(verbs, paths, schemas) here means the rest of Argus depends on one stable, swappable surface.

Verified facts baked in below
-----------------------------
* ``claude agents --json`` -> ``[{pid,cwd,kind,startedAt,sessionId,name,status}]`` (TTY-free).
  ``status`` observed: ``idle`` | ``busy``; docs add ``waiting`` (+``waitingFor``).
* Lifecycle verbs take the **short id** (= ``sessionId[:8]`` = ``roster.json`` key = ``daemonShort``):
    - ``claude --bg "<prompt>"``  -> prints ``backgrounded · <short>`` and runs the prompt.
    - ``claude attach <short>`` | ``logs <short>`` | ``stop <short>`` | ``respawn <short>|--all`` | ``rm <short>``
* Per-job state: ``~/.claude/jobs/<short>/state.json`` (``state,detail,tempo,output,sessionId,cwd,
  updatedAt,linkScanPath``) + ``timeline.jsonl`` (append-only ``{at,state,detail,text}``).
* Transcript: ``~/.claude/projects/<enc-cwd>/<sessionId>.jsonl``; ``state.json.linkScanPath`` points at it.
* **Reply injection:** ``claude -p --resume <id>`` is *refused* while a session runs as a bg agent
  (``"... is currently running as a background agent (bg)"``). The working path is PTY-driving
  ``claude attach <short>`` — see :func:`send_reply`.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Optional

TESTED_CLI_VERSION = "2.1.165"

CLAUDE_HOME = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
DAEMON_ROSTER = CLAUDE_HOME / "daemon" / "roster.json"
JOBS_DIR = CLAUDE_HOME / "jobs"
PROJECTS_DIR = CLAUDE_HOME / "projects"

# Argus's normalized session-state enum (spec v2 §6).
ARGUS_STATES = ("starting", "working", "waiting_input", "idle", "done", "error", "killed")


def _dbg(msg: str) -> None:
    """Stderr trace, enabled with ARGUS_DEBUG=1 (used to pinpoint PTY teardown stalls)."""
    if os.environ.get("ARGUS_DEBUG"):
        sys.stderr.write(f"[cc_adapter] {msg}\n")
        sys.stderr.flush()


# --------------------------------------------------------------------------- #
# data model
# --------------------------------------------------------------------------- #
@dataclass
class Session:
    short: str
    session_id: str
    cwd: str
    status: str                      # raw agents --json status: idle|busy|waiting
    name: str = ""
    pid: Optional[int] = None
    started_at: Optional[int] = None
    # enriched from jobs/<short>/state.json:
    state: Optional[str] = None      # raw state.json.state, e.g. working|done
    detail: Optional[str] = None
    tempo: Optional[str] = None      # active|idle|blocked
    needs: Optional[str] = None      # what a blocked session wants, e.g. "approve plan"
    output_result: Optional[str] = None
    waiting_for: Optional[str] = None
    argus_state: str = "idle"        # normalized (ARGUS_STATES)

    def as_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------- #
# low-level claude invocation
# --------------------------------------------------------------------------- #
def claude_version() -> str:
    return _run(["--version"]).strip()


def _run(args: list[str], cwd: Optional[str] = None, timeout: int = 30) -> str:
    """Run ``claude <args>`` and return stdout (stderr merged). Raises on non-zero."""
    proc = subprocess.run(
        ["claude", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"`claude {' '.join(args)}` failed ({proc.returncode}): "
                           f"{(proc.stderr or proc.stdout).strip()}")
    return proc.stdout


_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _strip_ansi(s: str) -> str:
    return _ANSI.sub("", s)


# --------------------------------------------------------------------------- #
# validation (short ids reach `claude <verb> <short>` and path joins — must be safe)
# --------------------------------------------------------------------------- #
# A short id is exactly sessionId[:8] (8 hex) — match that exactly, not "6+", so a malformed id
# can't slip through (hex-only already blocks `--all`/traversal/flags; this also pins the invariant).
_SHORT_RE = re.compile(r"^[0-9a-f]{8}$")
_AGENT_RE = re.compile(r"^[A-Za-z0-9_-]+$")
VALID_PERMISSION_MODES = ("acceptEdits", "auto", "bypassPermissions", "default", "dontAsk", "plan")


def _check_short(short: str) -> str:
    """Reject anything that isn't a hex short id — blocks `--all`, path traversal, flag injection."""
    if not isinstance(short, str) or not _SHORT_RE.match(short):
        raise ValueError("invalid session id")
    return short


def _output_result(st: dict):
    out = st.get("output")
    return out.get("result") if isinstance(out, dict) else None


# --------------------------------------------------------------------------- #
# roster / id mapping
# --------------------------------------------------------------------------- #
def roster() -> dict:
    """Parsed ``daemon/roster.json`` (``{proto,supervisorPid,updatedAt,workers:{<short>:{...}}}``)."""
    try:
        return json.loads(DAEMON_ROSTER.read_text())
    except (OSError, json.JSONDecodeError):
        return {"workers": {}}


def short_for(session_id: str) -> str:
    """Map a full sessionId UUID to its short id. Authoritative via roster; falls back to prefix."""
    for short, w in roster().get("workers", {}).items():
        if w.get("sessionId") == session_id:
            return short
    return session_id[:8]


# --------------------------------------------------------------------------- #
# state / transcript files
# --------------------------------------------------------------------------- #
def read_state(short: str) -> dict:
    """``jobs/<short>/state.json`` or ``{}`` if absent/invalid id."""
    if not _SHORT_RE.match(short or ""):
        return {}
    try:
        return json.loads((JOBS_DIR / short / "state.json").read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def read_timeline(short: str) -> list[dict]:
    """All append-only ``jobs/<short>/timeline.jsonl`` rows (``{at,state,detail,text}``)."""
    if not _SHORT_RE.match(short or ""):
        return []
    p = JOBS_DIR / short / "timeline.jsonl"
    if not p.exists():
        return []
    rows: list[dict] = []
    for ln in p.read_text().splitlines():
        if not ln.strip():
            continue
        try:
            rows.append(json.loads(ln))
        except json.JSONDecodeError:  # daemon appends live — tolerate a partial tail line
            continue
    return rows


def encode_cwd(cwd: str) -> str:
    """Claude Code's project-dir encoding: every non-alphanumeric char -> '-'."""
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


def transcript_path(short: str) -> Optional[Path]:
    """Resolve the JSONL transcript for a session (prefers state.json.linkScanPath)."""
    st = read_state(short)
    link = st.get("linkScanPath")
    if link and Path(link).exists():
        return Path(link)
    sid, cwd = st.get("sessionId"), st.get("cwd")
    if sid and cwd:
        p = PROJECTS_DIR / encode_cwd(cwd) / f"{sid}.jsonl"
        if p.exists():
            return p
    return None


def transcript_rows(short: str) -> list[dict]:
    p = transcript_path(short)
    if not p:
        return []
    rows: list[dict] = []
    for ln in p.read_text().splitlines():
        if not ln.strip():
            continue
        try:
            rows.append(json.loads(ln))
        except json.JSONDecodeError:  # transcript is written live mid-turn — skip a partial line
            continue
    return rows


def _count_lines(p: Optional[Path]) -> int:
    """Line count of a live transcript, tolerant of the file vanishing mid-read (daemon rewrites)."""
    try:
        return len(p.read_text().splitlines()) if p and p.exists() else 0
    except OSError:
        return 0


# --------------------------------------------------------------------------- #
# state normalization (spec v2 §6)
# --------------------------------------------------------------------------- #
def to_argus_state(status: str, state: dict) -> str:
    """Fold agents --json ``status`` + ``state.json`` into Argus's normalized enum.

    Signals (priority order): live ``status`` (busy is authoritative — the session is mid-turn),
    then the "needs a human" signals (``status:waiting`` / ``state.json.needs`` / ``tempo:blocked``),
    then idle/done. ``needs`` (e.g. "approve plan", "permission: Bash") is what the cockpit shows.
    """
    s = (status or "").lower()
    raw = (state.get("state") or "").lower()
    tempo = (state.get("tempo") or "").lower()
    needs = state.get("needs")
    if raw in ("error", "crashed"):
        return "error"
    if s == "busy":
        return "working"
    if s == "waiting" or needs or tempo == "blocked" or raw in ("waiting", "blocked"):
        return "waiting_input"
    if raw == "done":
        return "done"
    if raw == "working" and tempo == "active":
        return "working"
    return "idle"


# --------------------------------------------------------------------------- #
# read API
# --------------------------------------------------------------------------- #
def list_sessions(cwd: Optional[str] = None) -> list[Session]:
    """Live sessions via ``claude agents --json``, enriched from per-job ``state.json``."""
    out = _run(["agents", "--json"])
    raw = json.loads(out) if out.strip() else []
    sessions: list[Session] = []
    for e in raw:
        sid = e.get("sessionId", "")
        short = short_for(sid)
        st = read_state(short)
        sess = Session(
            short=short,
            session_id=sid,
            cwd=e.get("cwd", ""),
            status=e.get("status", ""),
            name=e.get("name", "") or short,
            pid=e.get("pid"),
            started_at=e.get("startedAt"),
            state=st.get("state"),
            detail=st.get("detail"),
            tempo=st.get("tempo"),
            needs=st.get("needs"),
            output_result=(st.get("output") or {}).get("result") if isinstance(st.get("output"), dict) else None,
            waiting_for=e.get("waitingFor") or st.get("needs"),
        )
        sess.argus_state = to_argus_state(sess.status, st)
        if cwd is None or sess.cwd == cwd:
            sessions.append(sess)
    return sessions


# --------------------------------------------------------------------------- #
# control verbs
# --------------------------------------------------------------------------- #
_BACKGROUNDED = re.compile(r"backgrounded\s*[·•]?\s*([0-9a-f]{6,})")


def spawn(prompt: str, cwd: str, *, agent: Optional[str] = None,
          permission_mode: Optional[str] = None, worktree: bool = False) -> str:
    """Start a background session via ``claude --bg`` in *cwd*; returns its short id."""
    if not Path(cwd).is_dir():  # checked worker-side (the path lives here) for a clear error
        raise ValueError(f"cwd does not exist on this machine: {cwd!r}")
    args = ["--bg"]
    if agent:
        if not _AGENT_RE.match(agent):
            raise ValueError("invalid agent name")
        args += ["--agent", agent]
    if permission_mode:
        if permission_mode not in VALID_PERMISSION_MODES:
            raise ValueError(f"invalid permission mode: {permission_mode!r}")
        args += ["--permission-mode", permission_mode]
    if worktree:
        args += ["--worktree"]
    args += ["--", prompt]  # `--` ends options: a prompt starting with `-` can't smuggle CLI flags
    out = _strip_ansi(_run(args, cwd=cwd))
    m = _BACKGROUNDED.search(out)
    if not m:
        raise RuntimeError(f"could not parse short id from --bg output: {out!r}")
    return m.group(1)


def stop(short: str) -> str:
    return _run(["stop", _check_short(short)])


def respawn(short: str) -> str:
    return _run(["respawn", _check_short(short)])


def respawn_all() -> str:
    return _run(["respawn", "--all"])


def rm(short: str) -> str:
    return _run(["rm", _check_short(short)])


def logs(short: str) -> str:
    return _run(["logs", _check_short(short)])


# --------------------------------------------------------------------------- #
# reply injection — PTY-drive `claude attach <short>` (the only working path)
# --------------------------------------------------------------------------- #
def _sanitize_reply(text: str) -> str:
    """Make a reply safe to type into the PTY, preserving word boundaries.

    Neutralizes detach (Ctrl+Z), interrupt (Ctrl+C), and early-submit (CR/LF) bytes by turning
    every run of control bytes into a single space — *deleting* them would glue a multi-line reply
    into one word ("line one\\nline two" → "line oneline two"). Resulting whitespace runs are
    collapsed and trimmed so the agent sees a clean single-line reply.
    """
    return re.sub(r"  +", " ", re.sub(r"[\x00-\x1f]+", " ", text)).strip()


def send_reply(short: str, text: str, *, settle_timeout: float = 30.0,
               render_wait: float = 6.0, capture: bool = False) -> dict:
    """Inject a follow-up turn into a LIVE background session by driving ``claude attach``.

    Verified mechanism (``--resume`` is refused for running bg sessions): open a PTY with a
    valid window size, ``claude attach <short>``, wait for the TUI to render, type *text* + Enter,
    poll ``state.json.updatedAt`` until the turn is processed, then detach with Ctrl+Z (keeps the
    session alive). Returns ``{ok, advanced, before_lines, after_lines, output_result, raw?}``.
    """
    import pty, select, struct, fcntl, termios, signal

    _check_short(short)
    text = _sanitize_reply(text)
    st = read_state(short)
    cwd = st.get("cwd") or os.getcwd()
    tp = transcript_path(short)
    before_lines = _count_lines(tp)
    before_updated = st.get("updatedAt")

    pid, fd = pty.fork()
    if pid == 0:  # child
        try:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
        except Exception:
            pass
        try:
            os.chdir(cwd)
        except Exception:
            pass
        os.execvp("claude", ["claude", "attach", short])
        os._exit(127)

    buf = bytearray()
    start = time.time()
    last_data = start
    sent = False
    advanced = False

    def _drain(timeout: float) -> None:
        nonlocal last_data
        try:
            r, _, _ = select.select([fd], [], [], timeout)
        except (OSError, ValueError):
            return
        if fd in r:
            try:
                data = os.read(fd, 8192)
            except OSError:  # EIO on macOS once the child closes the slave
                return
            if data:
                buf.extend(data)
                last_data = time.time()

    attach_error = None
    try:
        # 1) wait for the TUI to render (quiescent for ~1.2s) or render_wait cap
        _dbg(f"{short}: await TUI render")
        while time.time() - start < render_wait:
            _drain(0.3)
            if time.time() - last_data > 1.2 and buf:
                break
        # bail if attach failed rather than typing a reply into a dead session
        rendered = _strip_ansi(bytes(buf).decode("utf-8", "replace"))
        for marker in ("No job matching", "Couldn't attach", "expected number to be"):
            if marker in rendered:
                attach_error = marker
                break
        # 2) type the reply + Enter (only on success; `sent` flips only after a clean write)
        if not attach_error:
            _dbg(f"{short}: type reply")
            try:
                os.write(fd, (text + "\r").encode())
                sent = True
            except OSError as e:
                _dbg(f"{short}: write failed: {e}")
        # 3) poll state.json until the turn is processed (updatedAt advances)
        if sent:
            _dbg(f"{short}: poll settle")
            deadline = time.time() + settle_timeout
            while time.time() < deadline:
                _drain(0.3)
                now_updated = read_state(short).get("updatedAt")
                if now_updated and now_updated != before_updated:
                    advanced = True
                    _dbg(f"{short}: settled (updatedAt advanced)")
                    time.sleep(0.5)
                    break
        # 4) detach (Ctrl+Z) so the session stays alive under the daemon
        _dbg(f"{short}: detach (Ctrl+Z)")
        try:
            os.write(fd, b"\x1a")
        except OSError:
            pass
        time.sleep(0.3)
    finally:
        # Bounded teardown — a worker must NEVER block on a stuck attach PTY.
        # SIGCONT first: the child was just SIGTSTP'd via Ctrl+Z and won't reap while stopped.
        _dbg(f"{short}: teardown signal child pid={pid}")
        for sig in (signal.SIGCONT, signal.SIGHUP, signal.SIGTERM, signal.SIGKILL):
            try:
                os.kill(pid, sig)
            except (ProcessLookupError, OSError):
                break
            time.sleep(0.05)
        reaped = False
        for _ in range(60):  # <= ~3s, non-blocking
            try:
                w, _ = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                reaped = True
                break
            except OSError:
                break
            if w:
                reaped = True
                break
            time.sleep(0.05)
        try:
            os.close(fd)
        except OSError:
            pass
        _dbg(f"{short}: teardown done (reaped={reaped})")

    st2 = read_state(short)
    tp2 = transcript_path(short)
    after_lines = _count_lines(tp2) or before_lines
    advanced_final = advanced or (st2.get("updatedAt") != before_updated)
    result = {
        "ok": bool(sent and advanced_final),  # delivered AND the turn actually processed
        "advanced": advanced_final,
        "before_lines": before_lines,
        "after_lines": after_lines,
        "output_result": _output_result(st2),
        "error": attach_error,
    }
    if capture:
        result["raw"] = _strip_ansi(bytes(buf).decode("utf-8", "replace"))[-2000:]
    return result
