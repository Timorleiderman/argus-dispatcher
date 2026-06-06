"""Worker registry — where the dispatcher learns which machines exist (spec v2 §4.2).

Source order: ``ARGUS_WORKERS`` env (a JSON array) overrides the on-disk config at
``~/.config/argus/workers.json``. Each worker entry: ``{name, url, token?, labels?}``.

Example workers.json:
    {"workers": [
      {"name": "xeon",  "url": "http://10.0.0.2:8765/mcp", "token": "…", "labels": ["os:linux"]},
      {"name": "rig",   "url": "http://10.0.0.3:8765/mcp", "token": "…", "labels": ["gpu:3090"]}
    ]}
"""
from __future__ import annotations

import json
import os
from pathlib import Path

CONFIG_PATH = Path(os.environ.get("ARGUS_CONFIG_DIR", Path.home() / ".config" / "argus")) / "workers.json"


def load_workers() -> list[dict]:
    """Return the validated workers (possibly empty). Malformed config raises ValueError with context."""
    env = os.environ.get("ARGUS_WORKERS")
    src = "ARGUS_WORKERS env" if env else str(CONFIG_PATH)
    try:
        if env:
            data = json.loads(env)
        elif CONFIG_PATH.exists():
            data = json.loads(CONFIG_PATH.read_text())
        else:
            return []
    except json.JSONDecodeError as e:
        raise ValueError(f"invalid worker config ({src}): {e}") from e

    if isinstance(data, dict):
        data = data.get("workers", [])
    if not isinstance(data, list):
        raise ValueError(f"worker config ({src}) must be a JSON list or {{'workers': [...]}}")

    workers: list[dict] = []
    seen: set[str] = set()
    for i, w in enumerate(data):
        if not isinstance(w, dict) or not w.get("name") or not w.get("url"):
            raise ValueError(f"worker config ({src}) entry {i} needs at least 'name' and 'url': {w!r}")
        if w["name"] in seen:
            raise ValueError(f"duplicate worker name {w['name']!r} in {src} — names must be unique "
                             "(they key the cockpit rows and action routing)")
        seen.add(w["name"])
        workers.append(w)
    return workers
