#!/usr/bin/env python3
"""`argus top` — one cockpit for Claude Code background sessions, local OR across your LAN.

Backend is a pluggable Source (dispatcher.source): LocalSource (this machine, no network) or
ClusterSource (many worker MCP servers). With workers configured (ARGUS_WORKERS env or
~/.config/argus/workers.json) every row is tagged with its machine and actions route to the
owning worker. "Needs you" floats to the top.

Keys:  ↑/↓ select · s spawn · r reply · k stop · R respawn · x rm · enter/p peek · ctrl+r refresh · q quit

Run:   uv run --extra tui --extra worker python tui/cockpit.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.coordinate import Coordinate
from textual.screen import ModalScreen
from textual.widgets import DataTable, Footer, Header, Input, Label, RichLog

from dispatcher.source import LocalSource, Row, Source  # noqa: E402
from dispatcher.router import parse_target  # noqa: E402

_ORDER = {"queued": 0, "waiting_input": 0, "error": 0, "working": 1, "starting": 1,
          "idle": 2, "done": 3, "killed": 4}
_STYLE = {
    "queued": "bold blue", "waiting_input": "bold yellow", "working": "cyan", "starting": "magenta",
    "idle": "green", "done": "dim green", "error": "bold red", "killed": "red",
}


class ReplyScreen(ModalScreen[str | None]):
    BINDINGS = [Binding("escape", "cancel", "cancel")]

    def __init__(self, label: str, name: str) -> None:
        super().__init__()
        self._label, self._name = label, name

    def compose(self) -> ComposeResult:
        yield Vertical(
            Label(Text.assemble("Reply to ", (self._label, "bold"), f" — {self._name}")),
            Input(placeholder="type your reply, Enter to send · Esc to cancel", id="reply"),
            id="reply-box",
        )

    def on_mount(self) -> None:
        self.query_one(Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value or None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class PeekScreen(ModalScreen[None]):
    """Read-only detail; built from a pre-fetched dict so it works for local and remote sources."""

    BINDINGS = [Binding("escape,enter,q", "close", "close")]

    def __init__(self, title: str, data: dict) -> None:
        super().__init__()
        self._title, self._data = title, data

    def compose(self) -> ComposeResult:
        yield Vertical(RichLog(id="peek-body", wrap=True, markup=False, highlight=False), id="peek-box")

    def on_mount(self) -> None:
        self.query_one(RichLog).write(self._body())

    def _body(self) -> Text:  # NB: not `_render` — that's a reserved Textual Widget hook.
        st = self._data.get("state", {}) or {}
        body = Text()
        body.append(self._title + "\n", style="bold")
        body.append(f"state={st.get('state')} tempo={st.get('tempo')} needs={st.get('needs')!r}\n")
        body.append(f"detail: {st.get('detail')}\n")
        body.append(f"output: {(st.get('output') or {}).get('result')}\n\n")
        body.append("timeline\n", style="bold")
        for r in self._data.get("timeline", []):
            body.append(f"  {r.get('at', '')[-12:]}  {r.get('state', ''):<8} {r.get('detail', '')}\n")
        body.append("\nrecent assistant turns\n", style="bold")
        for t in self._data.get("recent_turns", []):
            body.append(f"  ⏺ {t[:200]}\n")
        body.append("\nEsc/Enter to close", style="dim")
        return body

    def action_close(self) -> None:
        self.dismiss(None)


class SpawnScreen(ModalScreen[dict | None]):
    """Collect prompt + cwd + target for a new dispatched session."""

    BINDINGS = [Binding("escape", "cancel", "cancel")]

    def __init__(self, default_cwd: str) -> None:
        super().__init__()
        self._default_cwd = default_cwd

    def compose(self) -> ComposeResult:
        yield Vertical(
            Label("Dispatch a new session"),
            Input(placeholder="prompt", id="sp-prompt"),
            Input(value=self._default_cwd, placeholder="cwd (absolute path)", id="sp-cwd"),
            Input(placeholder="target:  any · gpu:3090 · machine:xeon", id="sp-target"),
            Label("Enter to dispatch · Esc to cancel", id="sp-hint"),
            id="spawn-box",
        )

    def on_mount(self) -> None:
        self.query_one("#sp-prompt", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.submit()

    def submit(self) -> None:
        prompt = self.query_one("#sp-prompt", Input).value.strip()
        cwd = self.query_one("#sp-cwd", Input).value.strip()
        target = self.query_one("#sp-target", Input).value.strip()
        if not prompt or not cwd:
            self.notify("prompt and cwd are required", severity="warning")
            return
        self.dismiss({"prompt": prompt, "cwd": cwd, "target": target})

    def action_cancel(self) -> None:
        self.dismiss(None)


class ArgusCockpit(App):
    TITLE = "Argus"
    CSS = """
    #reply-box, #peek-box, #spawn-box { width: 80%; height: auto; padding: 1 2; border: round $accent; background: $panel; }
    #peek-box { width: 90%; height: 80%; }
    PeekScreen, ReplyScreen, SpawnScreen { align: center middle; }
    """
    BINDINGS = [
        Binding("q", "quit", "quit"),
        Binding("s", "spawn", "spawn"),
        Binding("r", "reply", "reply"),
        Binding("k", "stop", "stop"),
        Binding("R", "respawn", "respawn"),
        Binding("x", "rm", "rm"),
        Binding("p", "peek", "peek"),
        Binding("ctrl+r", "refresh_now", "refresh"),
    ]

    def __init__(self, source: Source | None = None, taskmgr=None) -> None:
        super().__init__()
        self.source = source or LocalSource()
        self.taskmgr = taskmgr  # if set, `s` routes through the durable queue + queued tasks show as rows
        self._rows: dict[str, Row] = {}

    def compose(self) -> ComposeResult:
        yield Header()
        yield DataTable(id="sessions", zebra_stripes=True)
        yield Footer()

    def on_mount(self) -> None:
        t = self.query_one(DataTable)
        t.cursor_type = "row"
        t.add_columns("machine", "short", "state", "status", "needs / detail", "cwd")
        t.focus()
        self.sub_title = self.source.title
        self.refresh_sessions()
        self.set_interval(1.5, self.refresh_sessions)
        if self.taskmgr:
            self.set_interval(2.0, self.place_tick)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        key = event.row_key.value if event.row_key else None
        row = self._rows.get(key) if key else None
        if self._actionable(row):
            self._open_peek(row)

    # ---- refresh ----
    @work(exclusive=True, group="refresh")
    async def refresh_sessions(self) -> None:
        try:
            rows = await self.source.list_sessions()
        except Exception as e:  # noqa: BLE001
            self.notify(f"refresh failed: {e}", severity="error")
            return
        rows = self._queued_rows() + rows
        rows.sort(key=lambda r: (_ORDER.get(r.argus_state, 9), r.machine, r.short))
        self._render_rows(rows)

    def _queued_rows(self) -> list[Row]:
        """Not-yet-placed tasks from the queue, shown as rows under a synthetic 'queue' machine."""
        if not self.taskmgr:
            return []
        out: list[Row] = []
        for t in self.taskmgr.list_tasks():
            if t["status"] in ("queued", "placing"):
                tgt = t.get("target") or {}
                label = tgt.get("machine") or (", ".join(tgt.get("labels", [])) or "any")
                out.append(Row(machine="queue", short=t["id"][:8], session_id="", cwd=t.get("cwd", ""),
                               status=t["status"], name=t["prompt"], argus_state="queued",
                               detail=f"→ {label}: {t['prompt'][:40]}", queued=True))
        return out

    def _render_rows(self, rows: list[Row]) -> None:
        t = self.query_one(DataTable)
        prev = self._selected_key()
        t.clear()
        for r in rows:
            key = f"{r.machine}/{r.short}"
            detail = r.waiting_for or r.detail or r.name
            t.add_row(r.machine, r.short, Text(r.argus_state, style=_STYLE.get(r.argus_state, "")),
                      r.status, detail, r.cwd, key=key)
        self._rows = {f"{r.machine}/{r.short}": r for r in rows}
        n = len(rows)
        nw = sum(1 for r in rows if r.argus_state == "waiting_input")
        self.sub_title = f"{self.source.title} · {n} session{'s' if n != 1 else ''} · {nw} need you"
        if prev:
            try:
                t.move_cursor(row=t.get_row_index(prev))
            except Exception:  # noqa: BLE001
                pass

    def _selected_key(self) -> str | None:
        t = self.query_one(DataTable)
        if t.row_count == 0:
            return None
        try:
            return t.coordinate_to_cell_key(Coordinate(t.cursor_row, 0)).row_key.value
        except Exception:  # noqa: BLE001
            return None

    def _selected_row(self) -> Row | None:
        key = self._selected_key()
        return self._rows.get(key) if key else None

    # ---- actions ----
    def action_refresh_now(self) -> None:
        self.refresh_sessions()

    def action_spawn(self) -> None:
        sel = self._selected_row()
        default_cwd = sel.cwd if sel and sel.cwd else str(Path.home())

        def _on_close(spec: dict | None) -> None:
            if spec:
                self._do_spawn(spec)

        self.push_screen(SpawnScreen(default_cwd), _on_close)

    @work(exclusive=True, group="spawn")
    async def _do_spawn(self, spec: dict) -> None:
        target = parse_target(spec.get("target", ""))
        try:
            if self.taskmgr:
                tid = await self.taskmgr.submit(spec["prompt"], spec["cwd"], target=target)
                self.notify(f"queued {tid} → {spec.get('target') or 'any'}")
                self.place_tick()
            else:
                self.notify(f"dispatching to {spec.get('target') or 'any'}…")
                res = await self.source.spawn(spec["prompt"], spec["cwd"], target=target)
                self.notify(f"spawned {res.get('short')} on {res.get('machine')}")
            self.refresh_sessions()
        except Exception as e:  # noqa: BLE001
            self.notify(f"spawn failed: {e}", severity="error")

    @work(exclusive=True, group="place")
    async def place_tick(self) -> None:
        if not self.taskmgr:
            return
        try:
            if await self.taskmgr.place_once():
                self.refresh_sessions()
        except Exception as e:  # noqa: BLE001
            self.notify(f"placement failed: {e}", severity="error")

    def _actionable(self, row: Row | None) -> bool:
        """Validate the row selected AT KEYPRESS time (workers must not re-read live selection)."""
        if not row:
            self.notify("no session selected")
            return False
        if getattr(row, "queued", False):
            self.notify("task not placed yet")
            return False
        if not row.online:
            self.notify("worker offline")
            return False
        return True

    def action_reply(self) -> None:
        row = self._selected_row()
        if not self._actionable(row):
            return

        def _on_close(text: str | None) -> None:
            if text:
                self._do_reply(row, text)

        self.push_screen(ReplyScreen(f"{row.machine}/{row.short}", row.name), _on_close)

    @work(exclusive=True, group="reply")
    async def _do_reply(self, row: Row, text: str) -> None:
        self.notify(f"injecting reply into {row.machine}/{row.short}…")
        try:
            res = await self.source.reply(row, text)
            err = res.get("error") if isinstance(res, dict) else None
            ok = res.get("ok") if isinstance(res, dict) else None
            if err:  # attach failed — session gone/unattachable; show the real reason, not "did not land"
                self.notify(f"reply failed: {err} → {row.short}", severity="error")
            elif ok:
                self.notify(f"reply delivered → {row.short}")
            else:  # typed in but the turn's start wasn't confirmed in time — watch the table
                self.notify(f"reply sent, couldn't confirm → {row.short}", severity="warning")
        except Exception as e:  # noqa: BLE001
            self.notify(f"reply failed: {e}", severity="error")

    def action_stop(self) -> None:
        self._run_verb("stop", "stopped", self._selected_row())

    def action_respawn(self) -> None:
        self._run_verb("respawn", "respawned", self._selected_row())

    def action_rm(self) -> None:
        self._run_verb("rm", "removed", self._selected_row())

    def action_peek(self) -> None:
        row = self._selected_row()
        if self._actionable(row):
            self._open_peek(row)

    def _run_verb(self, verb: str, past: str, row: Row | None) -> None:
        # Resolve the row synchronously here so a refresh re-sort can't move the action to another session.
        if self._actionable(row):
            self._verb(verb, past, row)

    @work(exclusive=True, group="verb")
    async def _verb(self, verb: str, past: str, row: Row) -> None:
        try:
            await getattr(self.source, verb)(row)
            self.notify(f"{past} {row.machine}/{row.short}")
        except Exception as e:  # noqa: BLE001
            self.notify(f"{verb} failed: {e}", severity="error")

    @work(exclusive=True, group="peek")
    async def _open_peek(self, row: Row) -> None:
        try:
            data = await self.source.peek(row)
        except Exception as e:  # noqa: BLE001
            self.notify(f"peek failed: {e}", severity="error")
            return
        self.push_screen(PeekScreen(f"{row.machine}/{row.short} — {row.name}", data))


def main() -> None:
    from dispatcher.source import make_source
    from dispatcher.taskq import TaskManager
    source = make_source()
    ArgusCockpit(source, TaskManager(source, actor="cockpit")).run()


if __name__ == "__main__":
    main()
