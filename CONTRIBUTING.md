# Contributing to Argus

Thanks for your interest! Argus is a small, personal project, maintained on a best-effort basis.
Issues and PRs are welcome — please keep them focused and read this first.

## Heads-up: unofficial + research-preview coupling

Argus is **not affiliated with Anthropic**. It drives the Claude Code CLI, which is a research
preview that changes without notice. If something breaks after a Claude Code update, it's almost
always CLI drift — see the adapter rule below.

## Dev setup

Everything runs through [`uv`](https://docs.astral.sh/uv/) with phase-specific extras
(`worker`, `tui`, `dispatcher`, `gpu`). No global install needed.

```bash
# run the local cockpit
uv run --extra tui --extra worker python tui/cockpit.py
```

Conventions (enforced by review, see [`CLAUDE.md`](CLAUDE.md) for the full picture):

- **Python ≥ 3.12**, `from __future__ import annotations` at the top of every module.
- Dataclasses for data models; type hints throughout.
- Comments explain **why** (the non-obvious concurrency, teardown, and security choices), not what.
- Flat layout (`worker/`, `dispatcher/`, `tui/`); tests live in `<pkg>/tests/`.
- Add a new dependency to the extra of the layer that imports it — extras list only what's actually
  imported today.

## The one architectural rule: the `cc_adapter` boundary

[`worker/cc_adapter.py`](worker/cc_adapter.py) is the **single quarantine for all Claude-Code-specific
knowledge** — every CLI verb, every `~/.claude` path, every schema, and the `TESTED_CLI_VERSION` pin.
Nothing else in the repo may shell out to `claude` or read `~/.claude`. If you find yourself adding
Claude-Code specifics anywhere else, that's a bug — push it into `cc_adapter`. When the CLI drifts,
this is the one file to update (and bump `TESTED_CLI_VERSION`).

## Tests — no framework, standalone scripts

There is **no pytest**. Each test is a self-cleaning standalone script with a `main()` that ends in
`raise SystemExit(main())` and prints `... OK`. Run one by invoking its file directly; the `--extra`
flags it needs match its imports.

Run the **full offline suite** before opening a PR — it must stay green and must not consume API
quota (the offline tests never spawn real `claude` sessions):

```bash
uv run --extra worker python dispatcher/tests/test_unwrap.py
uv run python dispatcher/tests/test_router.py
uv run python dispatcher/tests/test_store.py
uv run python dispatcher/tests/test_taskq.py
uv run python dispatcher/tests/test_taskq_spawn_failure.py
uv run python dispatcher/tests/test_registry.py
uv run python dispatcher/tests/test_cluster_degrade.py
uv run python worker/tests/test_cc_adapter.py
uv run --extra worker python worker/tests/test_server_guards.py
uv run --extra worker python dispatcher/tests/test_worker_mcp.py
uv run --extra tui python tui/tests/test_cockpit_queue.py
uv run --extra tui python tui/tests/test_cockpit_actions.py
uv run --extra tui --extra worker python tui/tests/test_cockpit_smoke.py
```

A new behavior should come with a test in the matching `<pkg>/tests/` directory, following the same
self-cleaning, `... OK` style. Pure logic (placement, validation, state mapping, outcome decisions)
should be extracted into I/O-free helpers so it can be unit-tested without a network or the CLI.

## Pull requests

- Keep changes scoped; explain the **why** in the description.
- Note any security implications (the [`SECURITY.md`](SECURITY.md) threat model must not regress).
- Don't commit secrets — `workers.json`, `.env`, and `*.local.json` are git-ignored for a reason.
- Deferred hardening ideas go in [`docs/REVIEW-FINDINGS.md`](docs/REVIEW-FINDINGS.md).
