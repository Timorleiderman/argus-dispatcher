#!/usr/bin/env python3
"""Unit tests for WorkerClient._unwrap (no server / no claude needed).

Run:  uv run --extra worker python dispatcher/tests/test_unwrap.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from dispatcher.worker_client import _unwrap  # noqa: E402


class _Block:
    def __init__(self, text: str) -> None:
        self.text = text


class _Result:
    def __init__(self, isError=False, structuredContent=None, content=None) -> None:
        self.isError = isError
        self.structuredContent = structuredContent
        self.content = content or []


def main() -> int:
    # 1) FastMCP wraps non-dict returns as {"result": ...} -> unwrap to the inner value
    assert _unwrap(_Result(structuredContent={"result": [1, 2, 3]})) == [1, 2, 3]
    # 2) a genuine dict result passes through untouched
    assert _unwrap(_Result(structuredContent={"a": 1, "b": 2})) == {"a": 1, "b": 2}
    # 3) no structuredContent -> JSON text fallback
    assert _unwrap(_Result(content=[_Block('{"x": 9}')])) == {"x": 9}
    # 4) non-JSON text -> returned as a string
    assert _unwrap(_Result(content=[_Block("hello")])) == "hello"
    # 5) isError -> raise with the text
    try:
        _unwrap(_Result(isError=True, content=[_Block("boom")]))
    except RuntimeError as e:
        assert "boom" in str(e)
    else:
        raise AssertionError("expected RuntimeError on isError result")
    print("UNWRAP OK · 5 cases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
