"""Hardware-aware task router (spec v2 §4.2/§7.1) — pure functions, no I/O.

Pick the worker a task should land on, given a target selector and a snapshot of each online
worker's health + current session count. Kept pure so it's trivially unit-testable.

Selector (from `parse_target`):
  {}                          -> any online worker
  {"machine": "xeon"}         -> that specific worker
  {"labels": ["gpu:3090"]}    -> any worker whose labels ⊇ the required set

Placement among matches: least busy (fewest sessions) → most free VRAM → lowest load.
"""
from __future__ import annotations

import re
from typing import Optional


def parse_target(s: str) -> dict:
    """Turn a cockpit target string into a selector dict.

    "" / "any" -> {} · "@xeon" / "machine:xeon" -> {"machine": "xeon"} ·
    "gpu:3090" or "gpu:3090, os:linux" -> {"labels": [...]}.
    """
    s = (s or "").strip()
    if not s or s.lower() == "any":
        return {}
    if s.startswith("@"):
        return {"machine": s[1:].strip()}
    if s.lower().startswith("machine:"):
        return {"machine": s.split(":", 1)[1].strip()}
    labels = [t for t in re.split(r"[,\s]+", s) if t]
    return {"labels": labels}


def _labels(health: dict) -> set[str]:
    return set(health.get("labels") or [])


def _free_vram(health: dict) -> int:
    return max((g.get("mem_free_mb", 0) for g in health.get("gpus") or []), default=0)


def _load(health: dict) -> float:
    la = health.get("load_avg") or [0.0]
    return la[0] if la else 0.0


def matches(selector: dict, name: str, health: dict) -> bool:
    if selector.get("machine"):
        return name == selector["machine"]
    required = set(selector.get("labels") or [])
    return required.issubset(_labels(health))


def choose_worker(selector: dict, healths: dict[str, dict], counts: dict[str, int],
                  capacity: Optional[int] = None) -> Optional[str]:
    """Best online worker for *selector*, or None if nothing matches / all at capacity.

    `healths` is {name: health_dict} for ONLINE workers only; `counts` is {name: active_sessions}.
    With `capacity` set, workers already running >= capacity sessions are excluded (the task queue
    then leaves the task queued until a slot frees).
    """
    candidates = [n for n, h in healths.items() if matches(selector or {}, n, h)]
    if capacity is not None:
        candidates = [n for n in candidates if counts.get(n, 0) < capacity]
    if not candidates:
        return None
    candidates.sort(key=lambda n: (counts.get(n, 0), -_free_vram(healths[n]), _load(healths[n]), n))
    return candidates[0]
