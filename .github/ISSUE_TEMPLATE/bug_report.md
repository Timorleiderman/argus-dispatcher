---
name: Bug report
about: Something in Argus isn't working
title: ""
labels: bug
assignees: ""
---

<!-- Argus drives the Claude Code CLI, a research preview. Many breakages are CLI drift —
     please include your CLI version below; the worker prints a warning at startup on a mismatch. -->

**What happened**
A clear description of the bug.

**Steps to reproduce**
1.
2.
3.

**Expected vs actual**

**Environment**
- Argus commit / version:
- Claude Code CLI version (`claude --version`):
- OS:
- Mode: local cockpit / cluster (N workers) / taskq daemon

**Which test fails (if any)**
e.g. `uv run --extra worker python dispatcher/tests/test_worker_mcp.py`

**Logs**
<!-- Run with ARGUS_DEBUG=1 for PTY/teardown traces. REDACT any ARGUS_WORKER_TOKEN before pasting. -->
