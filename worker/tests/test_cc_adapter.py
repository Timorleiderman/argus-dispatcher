#!/usr/bin/env python3
"""Pure-function unit tests for cc_adapter (no claude CLI, no network, stdlib only).

Covers the bits of logic most likely to silently misbehave: the reply sanitizer (a reply must
never detach/interrupt/submit-early, yet must keep word boundaries), the state normalizer (which
decides whether a session shows as "needs you"), the reply-outcome decision (which decides whether
a delivered reply is reported as landed — the bug that made replies look like they "didn't land"),
and the short-id parser.

Run:  uv run python worker/tests/test_cc_adapter.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from worker.cc_adapter import (  # noqa: E402
    _sanitize_reply, _check_short, to_argus_state, _reply_outcome, _BACKGROUNDED,
)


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


def test_reply_outcome() -> None:
    # updatedAt advanced → delivered + started → ok
    r = _reply_outcome(sent=True, attach_error=None, before_updated="t1", now_updated="t2",
                       before_lines=5, after_lines=5, state={"updatedAt": "t2"})
    assert r["ok"] and r["delivered"] and r["started"] and r["advanced"], r

    # transcript grew but updatedAt unchanged → still counts as started (multi-signal, not just one)
    r = _reply_outcome(sent=True, attach_error=None, before_updated="t1", now_updated="t1",
                       before_lines=5, after_lines=7, state={})
    assert r["ok"] and r["started"], r

    # state went working/busy → started
    r = _reply_outcome(sent=True, attach_error=None, before_updated="t1", now_updated="t1",
                       before_lines=0, after_lines=0, state={"state": "busy"})
    assert r["ok"] and r["started"], r

    # mid-write/missing state (both None, no growth, no state) → NO false positive, ok=False
    r = _reply_outcome(sent=True, attach_error=None, before_updated=None, now_updated=None,
                       before_lines=5, after_lines=5, state={})
    assert r["delivered"] and not r["started"] and not r["ok"], r

    # a start seen mid-poll but lost from the final snapshot (mid-write) still counts via the hint
    r = _reply_outcome(sent=True, attach_error=None, before_updated="t1", now_updated=None,
                       before_lines=0, after_lines=0, state={}, started_hint=True)
    assert r["ok"] and r["started"], r

    # attach failed → NOT delivered, ok=False even if signals look advanced; error surfaced
    r = _reply_outcome(sent=False, attach_error="No job matching", before_updated=None,
                       now_updated="t9", before_lines=0, after_lines=9, state={"state": "working"})
    assert not r["delivered"] and not r["ok"] and r["error"] == "No job matching", r

    # output_result is pulled from state.output.result
    r = _reply_outcome(sent=True, attach_error=None, before_updated="t1", now_updated="t2",
                       before_lines=0, after_lines=0, state={"updatedAt": "t2", "output": {"result": "done"}})
    assert r["output_result"] == "done", r


def test_backgrounded() -> None:
    # exactly-8-hex short id is captured, with or without the middot
    assert _BACKGROUNDED.search("backgrounded · a906d712").group(1) == "a906d712"
    assert _BACKGROUNDED.search("backgrounded a906d712").group(1) == "a906d712"
    assert _BACKGROUNDED.search("session backgrounded · deadbeef\nrunning…").group(1) == "deadbeef"
    # too-short (6/7 hex) must NOT match — a truncated id can't slip through
    assert _BACKGROUNDED.search("backgrounded · a906d7") is None
    assert _BACKGROUNDED.search("backgrounded · a906d71") is None
    # a longer hex run must NOT be silently truncated to 8 — fail loudly instead of guessing
    assert _BACKGROUNDED.search("backgrounded · a906d712ff") is None


def main() -> int:
    test_sanitize_reply()
    test_check_short()
    test_to_argus_state()
    test_reply_outcome()
    test_backgrounded()
    print("CC_ADAPTER OK · reply sanitizer + short-id validation + state normalization "
          "+ reply outcome + backgrounded parse")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
