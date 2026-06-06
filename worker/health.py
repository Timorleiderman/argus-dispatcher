"""Machine health + capability labels for routing (spec v2 §4.1).

Degrades gracefully: psutil / pynvml / nvidia-smi are all optional. Labels feed the dispatcher's
hardware-aware router (e.g. send a CUDA job to a `gpu:3090` box).
"""
from __future__ import annotations

import os
import platform
import shutil
import socket
import subprocess
import time
from typing import Any


def _gpus() -> list[dict]:
    """Detect NVIDIA GPUs via pynvml, falling back to nvidia-smi. [] if none/unavailable."""
    try:
        import pynvml  # type: ignore

        pynvml.nvmlInit()
        out = []
        for i in range(pynvml.nvmlDeviceGetCount()):
            h = pynvml.nvmlDeviceGetHandleByIndex(i)
            name = pynvml.nvmlDeviceGetName(h)
            name = name.decode() if isinstance(name, bytes) else name
            mem = pynvml.nvmlDeviceGetMemoryInfo(h)
            out.append({"name": name, "mem_total_mb": mem.total // 1048576, "mem_free_mb": mem.free // 1048576})
        pynvml.nvmlShutdown()
        return out
    except Exception:  # noqa: BLE001
        pass
    if shutil.which("nvidia-smi"):
        try:
            res = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=5,
            )
            gpus = []
            for line in res.stdout.strip().splitlines():
                p = [x.strip() for x in line.split(",")]
                if len(p) >= 3:
                    gpus.append({"name": p[0], "mem_total_mb": int(float(p[1])), "mem_free_mb": int(float(p[2]))})
            return gpus
        except Exception:  # noqa: BLE001
            pass
    return []


def labels(gpus: list[dict]) -> list[str]:
    """Capability labels, e.g. ['os:darwin', 'host:xeon', 'cpu:24', 'gpu', 'gpu:3090']."""
    labs = [f"os:{platform.system().lower()}", f"host:{socket.gethostname().split('.')[0]}"]
    try:
        import psutil  # type: ignore
        labs.append(f"cpu:{psutil.cpu_count(logical=True)}")
    except Exception:  # noqa: BLE001
        pass
    if gpus:
        labs.append("gpu")
    for g in gpus:
        name = g.get("name", "").lower()
        for noise in ("nvidia", "geforce", "rtx", "gpu"):
            name = name.replace(noise, "")
        toks = name.split()
        if toks:
            # Prefer the token with a digit (the model number) so "RTX 4090 Ti" → gpu:4090, not gpu:ti.
            model = next((t for t in toks if any(c.isdigit() for c in t)), toks[-1])
            labs.append(f"gpu:{model}")
    return labs


def health() -> dict[str, Any]:
    """A JSON-serializable snapshot of this machine for the dispatcher registry/router."""
    info: dict[str, Any] = {"hostname": socket.gethostname().split(".")[0], "os": platform.platform(), "ts": time.time()}
    try:
        import psutil  # type: ignore
        vm = psutil.virtual_memory()
        du = psutil.disk_usage(os.path.expanduser("~"))
        info.update(
            cpu_percent=psutil.cpu_percent(interval=0.1),
            cpu_count=psutil.cpu_count(logical=True),
            load_avg=list(os.getloadavg()) if hasattr(os, "getloadavg") else None,
            mem_total_mb=vm.total // 1048576,
            mem_available_mb=vm.available // 1048576,
            disk_free_gb=round(du.free / 1073741824, 1),
        )
    except Exception as e:  # noqa: BLE001
        info["psutil_error"] = str(e)
    gpus = _gpus()
    info["gpus"] = gpus
    info["labels"] = labels(gpus)
    return info
