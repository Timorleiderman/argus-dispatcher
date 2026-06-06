#!/usr/bin/env python3
"""Argus Phase 0 spike (single machine, no network).

Proves the integration surface end-to-end and pins the reply-injection verdict:

    python spike.py schema [<short>]      # dump the raw schemas once (pin the parser)
    python spike.py top [--watch]         # live Rich table of all bg sessions ("waiting" on top)
    python spike.py spawn <cwd> <prompt>  # claude --bg in <cwd>; prints the short id
    python spike.py tail <short>          # state/timeline + assistant turns for a session
    python spike.py reply <short> <text>  # inject a follow-up turn via PTY attach
    python spike.py demo [<cwd>]          # spawn -> wait -> reply -> verify -> rm  (self-cleaning)
    python spike.py resume-experiment     # reproduce: --resume is refused; attach injection works

All Claude-Code specifics live in worker/cc_adapter.py — this file is pure orchestration/UI.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from worker import cc_adapter as cc  # noqa: E402

from rich.console import Console
from rich.table import Table
from rich.live import Live

console = Console()

_STATE_STYLE = {
    "waiting_input": "bold yellow",
    "working": "cyan",
    "idle": "green",
    "done": "dim green",
    "error": "bold red",
    "killed": "red",
    "starting": "magenta",
}
# float the rows that need a human to the top
_ORDER = {"waiting_input": 0, "working": 1, "starting": 1, "idle": 2, "done": 3, "error": 0, "killed": 4}


def _table() -> Table:
    t = Table(title="Argus — background sessions (this machine)", expand=True)
    t.add_column("short", style="bold")
    t.add_column("argus_state")
    t.add_column("status")
    t.add_column("detail/title", overflow="fold")
    t.add_column("cwd", overflow="fold", style="dim")
    for s in sorted(cc.list_sessions(), key=lambda s: (_ORDER.get(s.argus_state, 9), s.short)):
        style = _STATE_STYLE.get(s.argus_state, "")
        detail = s.detail or s.name
        if s.waiting_for:
            detail = f"⏳ {s.waiting_for}"
        t.add_row(s.short, f"[{style}]{s.argus_state}[/]", s.status, detail, s.cwd)
    return t


def cmd_top(args) -> None:
    if not args.watch:
        console.print(_table())
        return
    with Live(_table(), console=console, refresh_per_second=2, screen=False) as live:
        try:
            while True:
                time.sleep(1.0)
                live.update(_table())
        except KeyboardInterrupt:
            pass


def cmd_schema(args) -> None:
    console.rule(f"claude {cc.claude_version()}  (tested against {cc.TESTED_CLI_VERSION})")
    sessions = cc.list_sessions()
    console.print("[bold]agents --json[/] (one entry):")
    console.print_json(json.dumps(sessions[0].as_dict() if sessions else {}))
    short = args.short or (sessions[0].short if sessions else None)
    if short:
        console.print(f"\n[bold]jobs/{short}/state.json[/]:")
        console.print_json(json.dumps(cc.read_state(short)))
        tl = cc.read_timeline(short)
        console.print(f"\n[bold]jobs/{short}/timeline.jsonl[/] (last 3 of {len(tl)}):")
        for row in tl[-3:]:
            console.print_json(json.dumps(row))


def cmd_spawn(args) -> None:
    short = cc.spawn(args.prompt, cwd=args.cwd)
    console.print(f"spawned [bold]{short}[/] in {args.cwd}")


def cmd_tail(args) -> None:
    st = cc.read_state(args.short)
    console.print(f"[bold]{args.short}[/]  state={st.get('state')} tempo={st.get('tempo')} "
                  f"detail={st.get('detail')!r} output={st.get('output')}")
    console.print("\n[bold]timeline[/]:")
    for row in cc.read_timeline(args.short):
        console.print(f"  {row.get('at')}  {row.get('state'):<8}  {row.get('detail','')}")
    console.print("\n[bold]assistant turns[/]:")
    for r in cc.transcript_rows(args.short):
        if r.get("type") == "assistant":
            for b in r.get("message", {}).get("content", []):
                if b.get("type") == "text":
                    console.print(f"  ⏺ {b['text'][:100]}")


def cmd_reply(args) -> None:
    console.print(f"injecting reply into [bold]{args.short}[/] …")
    res = cc.send_reply(args.short, args.text, capture=args.verbose)
    console.print_json(json.dumps({k: v for k, v in res.items() if k != "raw"}))
    if args.verbose and res.get("raw"):
        console.rule("attach PTY tail")
        console.print(res["raw"])


def cmd_demo(args) -> None:
    cwd = args.cwd
    Path(cwd).mkdir(parents=True, exist_ok=True)
    short, res = None, {}
    try:
        console.rule("1) spawn")
        short = cc.spawn("Respond with exactly one word: ACORN", cwd=cwd)
        console.print(f"spawned {short}; waiting for first turn to settle…")
        _wait_settled(short)
        cmd_tail(argparse.Namespace(short=short))
        console.rule("2) inject a follow-up via PTY attach")
        res = cc.send_reply(short, "Respond with exactly one word: BADGER", capture=True)
        console.print_json(json.dumps({k: v for k, v in res.items() if k != "raw"}))
        cmd_tail(argparse.Namespace(short=short))
    finally:
        if short:
            console.rule("3) cleanup")
            try:
                cc.rm(short)
                console.print(f"removed {short}")
            except Exception as e:  # noqa: BLE001
                console.print(f"[red]cleanup failed[/] for {short}: {e} — run `claude rm {short}`")
    console.print(f"\n[bold]{'PASS' if res.get('ok') else 'FAIL'}[/]: reply injection "
                  f"{'delivered a 2nd turn' if res.get('ok') else 'did NOT land'} "
                  f"(lines {res.get('before_lines')}→{res.get('after_lines')}, "
                  f"result={res.get('output_result')!r})")


def cmd_resume_experiment(args) -> None:
    """Reproduce the spec §5 verdict on this machine (timeout-guarded, self-cleaning)."""
    cwd = args.cwd
    Path(cwd).mkdir(parents=True, exist_ok=True)
    short, sid, refused, res = None, None, None, {}
    try:
        console.rule("spawn a throwaway session")
        short = cc.spawn("Respond with exactly one word: ACORN", cwd=cwd)
        _wait_settled(short)
        sid = cc.read_state(short).get("sessionId")
        console.print(f"short={short} sessionId={sid} cwd={cwd}")

        console.rule("A) claude -p --resume <uuid>  (expected: REFUSED for a live bg session)")
        try:
            proc = subprocess.run(["claude", "-p", "--resume", sid, "--output-format", "json",
                                   "Respond with exactly one word: CEDAR"],
                                  cwd=cwd, capture_output=True, text=True, timeout=25)
            blob = proc.stdout + proc.stderr
            refused = "running as a background agent" in blob
            console.print(f"  exit={proc.returncode} refused={refused}")
            console.print(f"  message: {(proc.stderr or proc.stdout).strip()[:160]}")
        except subprocess.TimeoutExpired:
            console.print("  [yellow]TIMEOUT[/] — `-p --resume` did not return in 25s (inconclusive)")

        console.rule("B) PTY attach injection  (expected: WORKS, stays under daemon)")
        res = cc.send_reply(short, "Respond with exactly one word: BADGER")
        console.print_json(json.dumps(res))
    finally:
        if short:
            console.rule("cleanup")
            try:
                cc.rm(short)
                console.print(f"removed {short}")
            except Exception as e:  # noqa: BLE001
                console.print(f"[red]cleanup failed[/] for {short}: {e} — run `claude rm {short}`")

    verdict = "CONFIRMED" if (refused and res.get("ok")) else "INCONCLUSIVE — see above"
    console.print(f"\n[bold]VERDICT ({verdict}):[/] `--resume` is refused for live bg sessions; "
                  f"`send_reply` via PTY `claude attach` is the working mechanism.")


def _wait_settled(short: str, timeout: float = 40.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = cc.read_state(short)
        if st.get("state") in ("done", "idle") or st.get("tempo") == "idle":
            if st.get("output"):
                return
        time.sleep(0.6)


def main() -> None:
    p = argparse.ArgumentParser(description="Argus Phase 0 spike")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("top"); sp.add_argument("--watch", action="store_true"); sp.set_defaults(func=cmd_top)
    sp = sub.add_parser("schema"); sp.add_argument("short", nargs="?"); sp.set_defaults(func=cmd_schema)
    sp = sub.add_parser("spawn"); sp.add_argument("cwd"); sp.add_argument("prompt"); sp.set_defaults(func=cmd_spawn)
    sp = sub.add_parser("tail"); sp.add_argument("short"); sp.set_defaults(func=cmd_tail)
    sp = sub.add_parser("reply"); sp.add_argument("short"); sp.add_argument("text")
    sp.add_argument("-v", "--verbose", action="store_true"); sp.set_defaults(func=cmd_reply)
    sp = sub.add_parser("demo"); sp.add_argument("cwd", nargs="?", default="/tmp/argus-spike"); sp.set_defaults(func=cmd_demo)
    sp = sub.add_parser("resume-experiment"); sp.add_argument("cwd", nargs="?", default="/tmp/argus-spike")
    sp.set_defaults(func=cmd_resume_experiment)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
