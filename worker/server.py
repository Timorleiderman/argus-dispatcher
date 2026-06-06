#!/usr/bin/env python3
"""Argus worker — an MCP (Streamable HTTP) server wrapping this machine's `claude agents`.

The dispatcher (and Claude itself) drive a machine by calling these tools. All Claude-Code
specifics live in cc_adapter; this file is just the network surface + auth (spec v2 §4.1).

Run:
    ARGUS_WORKER_TOKEN=secret ARGUS_WORKER_HOST=0.0.0.0 ARGUS_WORKER_PORT=8765 \
        uv run --extra worker python worker/server.py

Env: ARGUS_WORKER_HOST (default 127.0.0.1) · ARGUS_WORKER_PORT (8765) · ARGUS_WORKER_TOKEN (bearer; "" = open) ·
     ARGUS_ALLOW_BYPASS=1 (permit elevated permission modes) · ARGUS_INSECURE=1 (allow open + non-loopback bind) ·
     ARGUS_ALLOWED_HOSTS / ARGUS_ALLOWED_ORIGINS (comma-sep; setting either turns ON DNS-rebinding protection).
"""
from __future__ import annotations

import hmac
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import anyio

if TYPE_CHECKING:
    from starlette.applications import Starlette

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
# DNS-rebinding protection validates Host/Origin headers. Off by default (LAN MVP; the bearer token
# already blocks the browser-driven rebinding path — a browser can't send the secret Authorization
# header). Set ARGUS_ALLOWED_HOSTS (and optionally ARGUS_ALLOWED_ORIGINS) to enable it as
# defense-in-depth, e.g. ARGUS_ALLOWED_HOSTS="rig.lan:8765,10.0.0.3:8765". Hosts must match the
# host:port the dispatcher actually connects to; non-browser MCP clients send no Origin header.
ALLOWED_HOSTS = [h.strip() for h in os.environ.get("ARGUS_ALLOWED_HOSTS", "").split(",") if h.strip()]
ALLOWED_ORIGINS = [o.strip() for o in os.environ.get("ARGUS_ALLOWED_ORIGINS", "").split(",") if o.strip()]
DNS_REBIND_PROTECT = bool(ALLOWED_HOSTS or ALLOWED_ORIGINS)

# Permission modes a remote caller may request. Elevated modes (auto-approve tool use) are gated
# behind ARGUS_ALLOW_BYPASS=1 per spec §7 — never let an unattended remote spawn bypass by default.
_SAFE_MODES = {"default", "plan"}
_LOOPBACK = {"127.0.0.1", "::1", "localhost", ""}
# Bound concurrent PTY `send_reply` ops (each holds a thread + a child process for ~10-20s).
_PTY_LIMITER = anyio.CapacityLimiter(4)


def _permission_mode_allowed(mode: str | None, allow_bypass: bool) -> bool:
    """Whether a remote caller may request *mode* (pure → unit-testable, see spec §7).

    Only {default, plan} are safe for an unattended remote spawn; every elevated/auto-approve mode
    (bypassPermissions, acceptEdits, auto, dontAsk) requires the worker opt-in ARGUS_ALLOW_BYPASS=1.
    """
    return not mode or mode in _SAFE_MODES or allow_bypass


def _bind_refusal_reason(host: str, token: str, insecure: bool) -> str | None:
    """Why a bind must be refused, or None if allowed (pure → unit-testable without opening a port).

    An unauthenticated non-loopback bind is an unauthenticated remote-code-execution surface, so it
    is refused unless ARGUS_INSECURE=1 explicitly overrides.
    """
    if not token and host not in _LOOPBACK and not insecure:
        return (f"REFUSING to bind {host} with no ARGUS_WORKER_TOKEN — that is an unauthenticated "
                f"remote-code-execution surface. Set a token, bind 127.0.0.1, or override with ARGUS_INSECURE=1.")
    return None

mcp = FastMCP(
    "argus-worker",
    instructions="Control Claude Code background sessions on this machine.",
    host=HOST,
    port=PORT,
    stateless_http=True,
    json_response=True,
    # Off by default for the LAN MVP (token-mitigated); opt in with ARGUS_ALLOWED_HOSTS/ORIGINS.
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=DNS_REBIND_PROTECT,
        allowed_hosts=ALLOWED_HOSTS,
        allowed_origins=ALLOWED_ORIGINS,
    ),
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
    if not _permission_mode_allowed(permission_mode, ALLOW_BYPASS):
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


def build_app() -> Starlette:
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

    reason = _bind_refusal_reason(HOST, TOKEN, INSECURE)
    if reason:
        sys.exit(f"[argus-worker] {reason}")
    if not TOKEN:
        print("[argus-worker] !!! WARNING: auth is OFF (no ARGUS_WORKER_TOKEN) — anyone who can reach "
              f"{HOST}:{PORT} can run code on this machine.", file=sys.stderr, flush=True)
    drift = cc.check_cli_version()
    if drift:
        print(f"[argus-worker] !!! WARNING: {drift}", file=sys.stderr, flush=True)
    print(f"[argus-worker] MCP on http://{HOST}:{PORT}{mcp.settings.streamable_http_path} "
          f"· cc {cc.claude_version().split()[0]} · auth={'on' if TOKEN else 'OFF'} "
          f"· bypass={'ALLOWED' if ALLOW_BYPASS else 'blocked'} "
          f"· dns-rebind={'on' if DNS_REBIND_PROTECT else 'off'}", file=sys.stderr, flush=True)
    uvicorn.run(build_app(), host=HOST, port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
