#!/usr/bin/env python3
"""Pure-function tests for the worker's two central security guards (no network, no spawn).

Covers the controls CLAUDE.md calls the worker's reason-to-be-careful: the non-loopback bind
refusal (an unauthenticated non-loopback bind is an RCE surface) and the permission-mode gate
(elevated/auto-approve modes need ARGUS_ALLOW_BYPASS). Both the reject AND the accept/override
paths are asserted so a future change can't silently open either hole.

Run:  uv run --extra worker python worker/tests/test_server_guards.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from worker.server import _bind_refusal_reason, _permission_mode_allowed, _LOOPBACK, _SAFE_MODES  # noqa: E402


def test_bind_refusal() -> None:
    # the dangerous combo — non-loopback bind, no token, no override — MUST be refused
    r = _bind_refusal_reason("0.0.0.0", "", False)
    assert r and "REFUSING" in r and "ARGUS_WORKER_TOKEN" in r, r
    assert _bind_refusal_reason("192.168.1.5", "", False) is not None

    # a token makes a non-loopback bind fine (auth present)
    assert _bind_refusal_reason("0.0.0.0", "secret", False) is None
    # ARGUS_INSECURE=1 is the documented override (no token, non-loopback) — must be allowed
    assert _bind_refusal_reason("0.0.0.0", "", True) is None
    # every loopback form is always allowed without a token
    for lo in _LOOPBACK:
        assert _bind_refusal_reason(lo, "", False) is None, f"loopback {lo!r} should not be refused"


def test_permission_mode_gate() -> None:
    # safe modes (and no mode) are always allowed, with or without bypass
    assert _SAFE_MODES == {"default", "plan"}, _SAFE_MODES
    for mode in (None, "", "default", "plan"):
        assert _permission_mode_allowed(mode, False) is True, mode
        assert _permission_mode_allowed(mode, True) is True, mode

    # elevated modes are REJECTED without bypass (the fail-closed default)…
    for mode in ("bypassPermissions", "acceptEdits", "auto", "dontAsk"):
        assert _permission_mode_allowed(mode, False) is False, f"{mode} must be rejected without bypass"
    # …and ACCEPTED only when the operator opted in with ARGUS_ALLOW_BYPASS=1 (the path nothing
    # else exercises — the integration test only covers the reject side)
    for mode in ("bypassPermissions", "acceptEdits", "auto", "dontAsk"):
        assert _permission_mode_allowed(mode, True) is True, f"{mode} must be accepted with bypass"


def main() -> int:
    test_bind_refusal()
    test_permission_mode_gate()
    print("SERVER GUARDS OK · non-loopback bind refusal (+token/insecure overrides) "
          "+ permission-mode gate (reject AND bypass-accept)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
