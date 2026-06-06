#!/usr/bin/env python3
"""Unit tests for the hardware-aware router (pure, no I/O).

Run:  uv run --extra worker python dispatcher/tests/test_router.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from dispatcher.router import choose_worker, parse_target  # noqa: E402

HEALTHS = {
    "xeon": {"labels": ["os:linux", "host:xeon", "cpu:48"], "load_avg": [2.0], "gpus": []},
    "rig": {"labels": ["os:linux", "host:rig", "gpu", "gpu:3090"], "load_avg": [1.0],
            "gpus": [{"mem_free_mb": 20000}]},
    "mac": {"labels": ["os:darwin", "host:mac", "cpu:14"], "load_avg": [3.0], "gpus": []},
}
COUNTS = {"xeon": 1, "rig": 0, "mac": 2}


def main() -> int:
    # label routing: only rig has gpu:3090
    assert choose_worker({"labels": ["gpu:3090"]}, HEALTHS, COUNTS) == "rig"
    # specific machine
    assert choose_worker({"machine": "mac"}, HEALTHS, COUNTS) == "mac"
    # any -> least busy (rig has 0 sessions)
    assert choose_worker({}, HEALTHS, COUNTS) == "rig"
    # unmatchable label -> None
    assert choose_worker({"labels": ["gpu:4090"]}, HEALTHS, COUNTS) is None
    # offline machine not in healths -> None
    assert choose_worker({"machine": "ghost"}, HEALTHS, COUNTS) is None
    # tie on session count -> more free VRAM wins
    h2 = {"a": {"labels": ["x"], "gpus": [{"mem_free_mb": 1000}], "load_avg": [1.0]},
          "b": {"labels": ["x"], "gpus": [{"mem_free_mb": 5000}], "load_avg": [1.0]}}
    assert choose_worker({"labels": ["x"]}, h2, {"a": 0, "b": 0}) == "b"

    # capacity: all matching workers full -> None; one with room -> that one
    flat = {"a": {"labels": []}, "b": {"labels": []}}
    assert choose_worker({}, flat, {"a": 2, "b": 2}, capacity=2) is None
    assert choose_worker({}, flat, {"a": 2, "b": 0}, capacity=2) == "b"

    # parse_target
    assert parse_target("") == {}
    assert parse_target("any") == {}
    assert parse_target("gpu:3090") == {"labels": ["gpu:3090"]}
    assert parse_target("gpu:3090, os:linux") == {"labels": ["gpu:3090", "os:linux"]}
    assert parse_target("machine:xeon") == {"machine": "xeon"}
    assert parse_target("@rig") == {"machine": "rig"}

    print("ROUTER OK · routing + tie-break + parse_target")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
