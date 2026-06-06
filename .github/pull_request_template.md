<!-- Thanks for contributing! Keep PRs focused; explain the WHY. See CONTRIBUTING.md. -->

## What & why

<!-- What does this change, and what problem does it solve? -->

## Checklist

- [ ] The **full offline test suite passes** (`... OK`, no API quota used) — see CONTRIBUTING.md.
- [ ] New behavior has a test in the matching `<pkg>/tests/` (self-cleaning, `... OK` style).
- [ ] Any Claude-Code-specific code stays inside `worker/cc_adapter.py` (the quarantine rule);
      `TESTED_CLI_VERSION` bumped if the CLI behavior changed.
- [ ] No security regression (the `SECURITY.md` threat model still holds).
- [ ] No secrets committed (tokens, `workers.json`, `.env`).

## Notes for reviewers

<!-- Security implications, trade-offs, follow-ups, or anything non-obvious. -->
