#!/usr/bin/env python3
"""Argus worker — an MCP (Streamable HTTP) server wrapping this machine's `claude agents`.

The dispatcher (and Claude itself) drive a machine by calling these tools. All Claude-Code
specifics live in cc_adapter; this file is just the network surface + auth (spec v2 §4.1).

Run:
    ARGUS_WORKER_TOKEN=secret ARGUS_WORKER_HOST=0.0.0.0 ARGUS_WORKER_PORT=8765 \
        uv run --extra worker python worker/server.py

Env: ARGUS_WORKER_HOST (default 127.0.0.1) · ARGUS_WORKER_PORT (8765) · ARGUS_WORKER_TOKEN (bearer; "" = open) ·
     ARGUS_ALLOW_BYPASS=1 (permit elevated permission modes) · ARGUS_INSECURE=1 (allow open + non-loopback bind).
"""
from __future__ import annotations

import hmac
import os
import sys
from pathlib import Path

import anyio

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from worker import cc_adapter as cc  # noqa: E402
from worker import health as _health  # noqa: E402

from mcp.server.fastmcp import FastMCP  # noqa: E402
from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402

HOST = os.environ.get("ARGUS_WORKER_HOST", "127.0.0.1")
PORT = int(os.environ.get("ARGUS_WORKER_PORT", "8765"))
TOKEN = os.environ.get("ARGUS_WORKER_TOKEN", "")
ALLOW_BYPASS = os.environ.get("ARGUS_ALLOW_BYPASS") == "1"
INSECURE = os.environ.get("ARGUS_INSECURE") == "1"

# Permission modes a remote caller may request. Elevated modes (auto-approve tool use) are gated
# behind ARGUS_ALLOW_BYPASS=1 per spec §7 — never let an unattended remote spawn bypass by default.
_SAFE_MODES = {"default", "plan"}
_LOOPBACK = {"127.0.0.1", "::1", "localhost", ""}
# Bound concurrent PTY `send_reply` ops (each holds a thread + a child process for ~10-20s).
_PTY_LIMITER = anyio.CapacityLimiter(4)

mcp = FastMCP(
    "argus-worker",
    instructions="Control Claude Code background sessions on this machine.",
    host=HOST,
    port=PORT,
    stateless_http=True,
    json_response=True,
    # LAN MVP: DNS-rebinding protection off. Harden later with allowed_hosts/allowed_origins.
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


# Tools are async + offload blocking work to a thread: the MCP SDK calls sync tools directly on the
# event loop (func_metadata.py), so a blocking tool (send_reply ~10-20s, health/list via subprocess)
# would freeze every concurrent request and the session manager.

@mcp.tool()
async def list_sessions(cwd: str | None = None) -> list[dict]:
    """List this machine's Claude Code background sessions (normalized Argus state)."""
    sessions = await anyio.to_thread.run_sync(cc.list_sessions, cwd)
    return [s.as_dict() for s in sessions]


@mcp.tool()
async def spawn_session(prompt: str, cwd: str, agent: str | None = None,
                        permission_mode: str | None = None, worktree: bool = False) -> dict:
    """Start a background session (`claude --bg`) in cwd. Returns its short id.

    permission_mode is restricted to {default, plan} unless the worker was started with
    ARGUS_ALLOW_BYPASS=1 — a remote caller must not silently auto-approve tool use (spec §7).
    """
    if permission_mode and permission_mode not in _SAFE_MODES and not ALLOW_BYPASS:
        raise ValueError(f"permission_mode {permission_mode!r} not allowed (set ARGUS_ALLOW_BYPASS=1 to permit)")
    short = await anyio.to_thread.run_sync(
        lambda: cc.spawn(prompt, cwd=cwd, agent=agent, permission_mode=permission_mode, worktree=worktree))
    return {"short": short, "cwd": cwd}


@mcp.tool()
async def send_reply(short: str, text: str) -> dict:
    """Inject a follow-up turn into a running session (PTY-drives `claude attach`)."""
    return await anyio.to_thread.run_sync(cc.send_reply, short, text, limiter=_PTY_LIMITER)


@mcp.tool()
async def stop_session(short: str) -> dict:
    """Stop a session (conversation kept; resume with respawn/attach)."""
    await anyio.to_thread.run_sync(cc.stop, short)
    return {"ok": True, "short": short}


@mcp.tool()
async def respawn_session(short: str) -> dict:
    """Restart a stopped/exited session."""
    await anyio.to_thread.run_sync(cc.respawn, short)
    return {"ok": True, "short": short}


@mcp.tool()
async def rm_session(short: str) -> dict:
    """Delete a session and its worktree (works on exited sessions too)."""
    await anyio.to_thread.run_sync(cc.rm, short)
    return {"ok": True, "short": short}


@mcp.tool()
async def tail_logs(short: str) -> str:
    """Recent terminal output for a session (`claude logs`)."""
    return await anyio.to_thread.run_sync(cc.logs, short)


@mcp.tool()
async def peek(short: str) -> dict:
    """Detail for one session: state + recent assistant turns + timeline tail."""
    def _peek() -> dict:
        turns = [b["text"] for r in cc.transcript_rows(short) if r.get("type") == "assistant"
                 for b in r.get("message", {}).get("content", []) if b.get("type") == "text"]
        return {"state": cc.read_state(short), "recent_turns": turns[-5:], "timeline": cc.read_timeline(short)[-8:]}
    return await anyio.to_thread.run_sync(_peek)


@mcp.tool()
async def health() -> dict:
    """Machine health + capability labels (for the dispatcher's hardware-aware router)."""
    return await anyio.to_thread.run_sync(_health.health)


def build_app():
    """Streamable-HTTP ASGI app + optional bearer-token gate."""
    app = mcp.streamable_http_app()
    if TOKEN:
        from starlette.middleware.base import BaseHTTPMiddleware
        from starlette.responses import JSONResponse

        expected = f"Bearer {TOKEN}"

        class _Bearer(BaseHTTPMiddleware):
            async def dispatch(self, request, call_next):
                if not hmac.compare_digest(request.headers.get("authorization", ""), expected):
                    return JSONResponse({"error": "unauthorized"}, status_code=401)
                return await call_next(request)

        app.add_middleware(_Bearer)
    return app


def main() -> None:
    import uvicorn

    if not TOKEN:
        if HOST not in _LOOPBACK and not INSECURE:
            sys.exit(f"[argus-worker] REFUSING to bind {HOST} with no ARGUS_WORKER_TOKEN — that is an "
                     f"unauthenticated remote-code-execution surface. Set a token, bind 127.0.0.1, "
                     f"or override with ARGUS_INSECURE=1.")
        print("[argus-worker] !!! WARNING: auth is OFF (no ARGUS_WORKER_TOKEN) — anyone who can reach "
              f"{HOST}:{PORT} can run code on this machine.", file=sys.stderr, flush=True)
    print(f"[argus-worker] MCP on http://{HOST}:{PORT}{mcp.settings.streamable_http_path} "
          f"· cc {cc.claude_version().split()[0]} · auth={'on' if TOKEN else 'OFF'} "
          f"· bypass={'ALLOWED' if ALLOW_BYPASS else 'blocked'}", file=sys.stderr, flush=True)
    uvicorn.run(build_app(), host=HOST, port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
