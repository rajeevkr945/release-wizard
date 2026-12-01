"""Reusable n8n-inspired TUI widgets and Rich log line formatters."""

from __future__ import annotations

import re

from rich.markup import escape
from textual.widgets import Button

_ERR_RE = re.compile(
    r"(\[ERROR\]|\[FAIL\]|\berror:|fatal error:|build failed|undefined reference|\*\*\* \[|traceback|exception:|runtimeerror|filenotfounderror)",
    re.IGNORECASE,
)
_WARN_RE = re.compile(r"(\[WARN\]|\bwarning:)", re.IGNORECASE)
_OK_RE = re.compile(
    r"(\[OK\]|\[PASS\]|\[verify\]\s+OK|0 errors|build complete|live build verified|hex updated successfully)",
    re.IGNORECASE,
)

STATUS_SYMBOLS = {
    "idle": ("○", "#6E6A86"),
    "running": ("●", "#F5A623"),
    "ok": ("✓", "#2ECC71"),
    "error": ("✕", "#E74C3C"),
    "skip": ("⊘", "#6E6A86"),
}


def classify_log_line(raw: str) -> str:
    """Classify a build/hook log line into 'err', 'warn', 'ok', or 'info'."""
    if _ERR_RE.search(raw):
        return "err"
    if _WARN_RE.search(raw):
        return "warn"
    if _OK_RE.search(raw):
        return "ok"
    return "info"


def format_build_log_line(raw: str) -> tuple[str, str]:
    """Return (severity, Rich-markup string) with safe escaping and left status tag."""
    sev = classify_log_line(raw)
    safe = escape(raw)
    if sev == "err":
        return sev, f"[bold #E74C3C][ERR ][/bold #E74C3C] [bold #FFB4AB]{safe}[/bold #FFB4AB]"
    if sev == "warn":
        return sev, f"[bold #F5A623][WARN][/bold #F5A623] [#FCE3A6]{safe}[/#FCE3A6]"
    if sev == "ok":
        return sev, f"[bold #2ECC71][ OK ][/bold #2ECC71] [#B7F0CC]{safe}[/#B7F0CC]"
    return sev, f"[#6E6A86][INFO][/#6E6A86] [#C8C6D7]{safe}[/#C8C6D7]"


class WorkflowNodeButton(Button):
    """Compact rounded workflow node card for the left pipeline rail."""

    def __init__(self, step_num: str, title: str, icon: str, *, id: str) -> None:
        self.step_num = step_num
        self.node_title = title
        self.icon = icon
        self.status_state = "idle"
        super().__init__("", id=id, classes="node_card")
        self.set_state("idle", active=False)

    def set_state(self, state: str, active: bool | None = None) -> None:
        """Update status badge ('idle'|'running'|'ok'|'error'|'skip') and active highlight."""
        self.status_state = state
        sym, color = STATUS_SYMBOLS.get(state, ("○", "#6E6A86"))
        self.label = f"[{color}]{sym}[/{color}] {self.icon} {self.step_num} {self.node_title}"
        if active is not None:
            if active:
                self.add_class("node_active")
            else:
                self.remove_class("node_active")
        self.remove_class("node_ok", "node_err", "node_run", "node_skip")
        if state == "ok":
            self.add_class("node_ok")
        elif state == "error":
            self.add_class("node_err")
        elif state == "running":
            self.add_class("node_run")
        elif state == "skip":
            self.add_class("node_skip")
