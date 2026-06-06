# Security Policy

Argus is an unofficial, community tool that orchestrates the Claude Code CLI. It is **not**
affiliated with Anthropic. Vulnerabilities in *Claude Code itself* should be reported to Anthropic,
not here — this policy covers only the Argus code in this repository.

## Reporting a vulnerability

Please report security issues **privately**, not in public issues/PRs:

- Preferred: GitHub's [private vulnerability reporting](https://github.com/Timorleiderman/argus-dispatcher/security/advisories/new)
  (Security → Report a vulnerability).
- Otherwise: open a minimal public issue asking for a private contact channel — without exploit
  details — and we'll follow up.

Please include the affected file/version, a description, and a proof-of-concept if you have one.
This is a personal project maintained on a best-effort basis; expect an acknowledgement within a
couple of weeks.

## Threat model (what Argus assumes)

A **worker runs arbitrary code on its host** — spawning a Claude Code session can read/write files
and run tools on that machine. Treat a worker like an SSH endpoint. Argus is designed for a
**single trusted operator on a trusted LAN**, and the security controls assume that:

- **Bearer token** — every worker tool call requires `Authorization: Bearer $ARGUS_WORKER_TOKEN`
  (compared with `hmac.compare_digest`). A worker **refuses to bind a non-loopback address without a
  token** (an unauthenticated, network-reachable worker is a remote-code-execution surface);
  `ARGUS_INSECURE=1` is required to override, and is intended only for throwaway local testing.
- **Permission-mode gate** — remote spawns are restricted to `default`/`plan`. Elevated,
  auto-approving modes (`bypassPermissions`, `acceptEdits`, `auto`, `dontAsk`) are rejected unless
  the worker operator opts in with `ARGUS_ALLOW_BYPASS=1`. Never enable bypass on an unattended
  worker you don't fully trust the inputs to.
- **Input validation** — session ids must be exactly 8 hex chars (blocks `--all`, path traversal,
  flag injection); agent names and permission modes are allow-listed; spawn prompts are passed after
  `--` so a prompt starting with `-` can't smuggle CLI flags; replies are stripped of control bytes
  before being typed into the attach PTY.

## Known limitations (deferred hardening)

These are **known and intentionally deferred** for the LAN MVP — see
[`docs/REVIEW-FINDINGS.md`](docs/REVIEW-FINDINGS.md) for the full backlog:

- **Transport is plain HTTP.** A bearer token traverses the wire in cleartext, so a passive
  eavesdropper on the same network segment can capture it. **Run workers only on a trusted,
  firewalled network — never expose a worker to the public internet.** mTLS/HTTPS is roadmapped.
- **DNS-rebinding protection is off by default** (the token already blocks the browser-driven
  rebinding path, since a browser can't send the secret `Authorization` header). Enable it as
  defense-in-depth by setting `ARGUS_ALLOWED_HOSTS` (and optionally `ARGUS_ALLOWED_ORIGINS`) to the
  `host:port` value(s) the dispatcher connects to.
- **No per-operator authz / rate limiting** — anyone with the token has full control of the worker.

## Safe-operation checklist

- Always set a strong, unique `ARGUS_WORKER_TOKEN`; never commit it (`workers.json`, `.env`, and
  `*.local.json` are git-ignored).
- Bind to `127.0.0.1` unless you need remote access; when you do, bind to a specific LAN interface
  behind a firewall, not `0.0.0.0` on an untrusted network.
- Leave `ARGUS_ALLOW_BYPASS` unset unless you specifically need elevated permission modes.
- Keep your Claude Code CLI close to the tested version (`TESTED_CLI_VERSION` in
  `worker/cc_adapter.py`); the worker warns at startup on a mismatch.
