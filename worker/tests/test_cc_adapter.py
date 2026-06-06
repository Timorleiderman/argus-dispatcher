#!/usr/bin/env python3
"""Pure-function unit tests for cc_adapter (no claude CLI, no network, stdlib only).

Covers the two bits of logic most likely to silently misbehave: the reply sanitizer (a reply must
never detach/interrupt/submit-early, yet must keep word boundaries) and the state normalizer (which
decides whether a session shows as "needs you").

Run:  uv run python worker/tests/test_cc_adapter.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from worker.cc_adapter import _sanitize_reply, _check_short, to_argus_state  # noqa: E402


def test_sanitize_reply() -> None:
    # newlines/tabs become spaces (NOT deleted) so words don't glue together
    assert _sanitize_reply("line one\nline two") == "line one line two"
    assert _sanitize_reply("a\r\nb") == "a b"
    assert _sanitize_reply("col1\tcol2") == "col1 col2"
    # control bytes that would detach (Ctrl+Z), interrupt (Ctrl+C) or submit early are neutralized
    assert _sanitize_reply("approve\x1a\x03 it") == "approve it"
    for ch in ("\n", "\r", "\x1a", "\x03"):
        assert ch not in _sanitize_reply(f"x{ch}y")
    # ordinary text is untouched
    assert _sanitize_reply("looks good, ship it 🚀") == "looks good, ship it 🚀"


def test_check_short() -> None:
    assert _check_short("a906d712") == "a906d712"          # exactly 8 hex
    for bad in ("--all", "../etc", "a906d71", "a906d7122", "A906D712", "xyz12345", ""):
        try:
            _check_short(bad)
        except ValueError:
            continue
        raise AssertionError(f"_check_short accepted bad id {bad!r}")


def test_to_argus_state() -> None:
    cases = [
        (("busy", {}), "working"),
        (("idle", {}), "idle"),
        (("idle", {"needs": "approve plan"}), "waiting_input"),   # needs floats to top
        (("waiting", {}), "waiting_input"),
        (("idle", {"tempo": "blocked"}), "waiting_input"),
        (("idle", {"state": "done"}), "done"),
        (("idle", {"state": "error"}), "error"),
        (("busy", {"state": "error"}), "error"),                  # error wins over busy
        (("busy", {"needs": "x"}), "working"),                    # busy is authoritative over needs
        (("idle", {"state": "working", "tempo": "active"}), "working"),
    ]
    for (status, state), expected in cases:
        got = to_argus_state(status, state)
        assert got == expected, f"to_argus_state({status!r}, {state!r}) = {got!r}, want {expected!r}"


def main() -> int:
    test_sanitize_reply()
    test_check_short()
    test_to_argus_state()
    print("CC_ADAPTER OK · reply sanitizer + short-id validation + state normalization")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
