#!/usr/bin/env python3
"""Worker-registry config-validation tests (stdlib only): the conspicuously-untested dispatcher
module. Covers both config sources (file + ARGUS_WORKERS env override) and every validation branch.

Run:  uv run python dispatcher/tests/test_registry.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from dispatcher import registry  # noqa: E402


def _raises_value(fn) -> bool:
    try:
        fn()
    except ValueError:
        return True
    return False


def main() -> int:
    os.environ.pop("ARGUS_WORKERS", None)  # start from a clean env
    tmp = tempfile.mkdtemp()
    cfg = Path(tmp) / "workers.json"
    registry.CONFIG_PATH = cfg  # redirect the on-disk source at a throwaway path

    try:
        # no env + no file → empty (not an error)
        assert registry.load_workers() == [], "missing config should be empty, not raise"

        # valid bare-list config
        cfg.write_text(json.dumps([{"name": "a", "url": "http://a/mcp"}]))
        ws = registry.load_workers()
        assert len(ws) == 1 and ws[0]["name"] == "a", ws

        # valid {"workers": [...]} wrapper form
        cfg.write_text(json.dumps({"workers": [{"name": "a", "url": "u"}, {"name": "b", "url": "u2"}]}))
        assert len(registry.load_workers()) == 2

        # malformed JSON → ValueError
        cfg.write_text("{not json")
        assert _raises_value(registry.load_workers), "malformed JSON must raise"

        # missing 'url' → ValueError naming the offending entry index
        cfg.write_text(json.dumps([{"name": "a", "url": "u"}, {"name": "b"}]))
        try:
            registry.load_workers()
            raise AssertionError("missing url must raise")
        except ValueError as e:
            assert "1" in str(e), f"error should point at entry index 1: {e}"

        # duplicate names → ValueError naming the dupe (names key the rows + action routing)
        cfg.write_text(json.dumps([{"name": "dup", "url": "u"}, {"name": "dup", "url": "u2"}]))
        try:
            registry.load_workers()
            raise AssertionError("duplicate name must raise")
        except ValueError as e:
            assert "dup" in str(e), f"error should name the duplicate: {e}"

        # wrong top-level type (a bare JSON number) → ValueError
        cfg.write_text("42")
        assert _raises_value(registry.load_workers), "non-list/dict top level must raise"

        # ARGUS_WORKERS env overrides the on-disk file
        cfg.write_text(json.dumps([{"name": "fromfile", "url": "u"}]))
        os.environ["ARGUS_WORKERS"] = json.dumps([{"name": "fromenv", "url": "u"}])
        ws = registry.load_workers()
        assert len(ws) == 1 and ws[0]["name"] == "fromenv", f"env must override file: {ws}"
    finally:
        os.environ.pop("ARGUS_WORKERS", None)
        if cfg.exists():
            cfg.unlink()
        os.rmdir(tmp)

    print("REGISTRY OK · file + env sources · bad JSON / missing fields / dupes / wrong type rejected · env override")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
