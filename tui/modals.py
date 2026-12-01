"""Modal dialogs for editing release-note rows, hooks, settings, resume, and inspecting commits."""

from __future__ import annotations

from typing import Any

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, DataTable, Input, Label, Select, TextArea

from github.core.commit_lint import ParsedCommit, ReleaseNoteRow


class CommitDetailModal(ModalScreen[None]):
    """Displays full commit message and exact Gerrit lint violations."""

    CSS = """
    CommitDetailModal {
        align: center middle;
        background: rgba(14, 9, 24, 0.8);
    }
    #dialog {
        width: 85%;
        height: 80%;
        border: round #FF6D5A;
        background: #1A1626;
        color: #C8C6D7;
        padding: 1 2;
    }
    #commit_body {
        height: 1fr;
        background: #0E0918;
        border: round #3A364E;
    }
    """

    def __init__(self, commit: ParsedCommit) -> None:
        super().__init__()
        self.commit = commit

    def compose(self) -> ComposeResult:
        lines: list[str] = [
            f"SHA     : {self.commit.sha}",
            f"Author  : {self.commit.author} ({self.commit.date})",
            f"Type    : {self.commit.commit_type} | Refs: #{self.commit.redmine_id or 'NONE'} | Change-Id: {self.commit.change_id or 'MISSING'}",
            "",
            "--- Lint Findings ---",
        ]
        if self.commit.issues:
            for iss in self.commit.issues:
                loc = f"L{iss.line_no}" if iss.line_no else "-"
                lines.append(f"[{iss.severity}] ({iss.rule} @ {loc}) {iss.message}")
                if iss.line_text:
                    lines.append(f"    > {iss.line_text}")
        else:
            lines.append("No lint issues found.")

        lines.extend(["", "--- Full Commit Message ---", self.commit.subject, self.commit.body])

        with Vertical(id="dialog"):
            yield Label(f"Commit {self.commit.short_sha}: {self.commit.subject}")
            yield TextArea("\n".join(lines), read_only=True, id="commit_body")
            with Horizontal():
                yield Button("Close", variant="primary", id="close_btn")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "close_btn":
            self.dismiss(None)


class NoteRowModal(ModalScreen[ReleaseNoteRow | None]):
    """Modal editor for adding/modifying a Supported Features or Fixes row."""

    CSS = """
    NoteRowModal {
        align: center middle;
        background: rgba(14, 9, 24, 0.8);
    }
    #dialog {
        width: 82%;
        height: 82%;
        border: round #FF6D5A;
        background: #1A1626;
        color: #C8C6D7;
        padding: 1 2;
    }
    #bullets_area {
        height: 1fr;
        margin-bottom: 1;
        background: #0E0918;
        border: round #3A364E;
    }
    """

    def __init__(self, row: ReleaseNoteRow | None = None) -> None:
        super().__init__()
        self.row = row or ReleaseNoteRow("feature", "", "#TBD", [""], [], True)

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label("Edit Release Note Row (one bullet per line in Description)")
            yield Label("Category:")
            yield Select(
                [("Supported Features", "feature"), ("Fixes", "fix")],
                value=self.row.category,
                id="cat_sel",
            )
            yield Label("Feature / Fix Title:")
            yield Input(value=self.row.title, id="title_in")
            yield Label("Redmine ID (e.g. #96976):")
            yield Input(value=self.row.redmine_id, id="rid_in")
            yield Checkbox("Include in Release Notes", value=self.row.included, id="inc_chk")
            yield Label("Description Bullets (one per line):")
            yield TextArea("\n".join(self.row.bullets), id="bullets_area")
            with Horizontal():
                yield Button("Save", variant="success", id="save_btn")
                yield Button("Cancel", variant="default", id="cancel_btn")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel_btn":
            self.dismiss(None)
            return
        if event.button.id == "save_btn":
            cat = str(self.query_one("#cat_sel", Select).value)
            title = self.query_one("#title_in", Input).value.strip() or "-"
            rid = self.query_one("#rid_in", Input).value.strip() or "#TBD"
            if not rid.startswith("#") and rid != "-":
                rid = "#" + rid
            included = self.query_one("#inc_chk", Checkbox).value
            raw_bullets = self.query_one("#bullets_area", TextArea).text.splitlines()
            bullets = [b.strip() for b in raw_bullets if b.strip()] or [title]
            self.dismiss(
                ReleaseNoteRow(
                    category=cat,
                    title=title,
                    redmine_id=rid,
                    bullets=bullets,
                    commits=list(self.row.commits),
                    included=included,
                )
            )


class AddHookModal(ModalScreen[dict | None]):
    """Modal for adding a custom patch or pre/post-build script hook."""

    CSS = """
    AddHookModal {
        align: center middle;
        background: rgba(14, 9, 24, 0.8);
    }
    #dialog {
        width: 72%;
        height: auto;
        border: round #FF6D5A;
        background: #1A1626;
        color: #C8C6D7;
        padding: 1 2;
    }
    """

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label("Add Custom Patch or Script Hook")
            yield Label("Hook Phase:")
            yield Select(
                [
                    ("Pre-Build Patch (.patch, auto-reverted)", "pre_build_patches"),
                    ("Pre-Build Script (.sh / .py)", "pre_build_scripts"),
                    ("Post-Build Script (.sh / .py)", "post_build_scripts"),
                ],
                value="post_build_scripts",
                id="phase_sel",
            )
            yield Label("Path (repo-relative or absolute):")
            yield Input(placeholder="e.g. tools/custom/my_hook.sh", id="path_in")
            yield Label("Description:")
            yield Input(placeholder="Optional short note", id="desc_in")
            with Horizontal():
                yield Button("Add Hook", variant="success", id="add_btn")
                yield Button("Cancel", id="cancel_btn")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel_btn":
            self.dismiss(None)
            return
        if event.button.id == "add_btn":
            path = self.query_one("#path_in", Input).value.strip()
            if not path:
                return
            self.dismiss(
                {
                    "phase": str(self.query_one("#phase_sel", Select).value),
                    "path": path,
                    "description": self.query_one("#desc_in", Input).value.strip(),
                    "enabled": True,
                }
            )


class ResumeModal(ModalScreen[str | None]):
    """Allows choosing a saved checkpoint version from .release_state/."""

    CSS = """
    ResumeModal {
        align: center middle;
        background: rgba(14, 9, 24, 0.8);
    }
    #dialog {
        width: 78%;
        height: 65%;
        border: round #FF6D5A;
        background: #1A1626;
        color: #C8C6D7;
        padding: 1 2;
    }
    #resume_table {
        height: 1fr;
        margin-bottom: 1;
        background: #0E0918;
    }
    """

    def __init__(self, states: list[dict[str, Any]]) -> None:
        super().__init__()
        self.states = states

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label("Select Saved Release Checkpoint to Resume")
            yield DataTable(id="resume_table", cursor_type="row")
            with Horizontal():
                yield Button("Resume Selected", variant="success", id="ok_btn")
                yield Button("Cancel", id="cancel_btn")

    def on_mount(self) -> None:
        tbl = self.query_one("#resume_table", DataTable)
        tbl.add_columns("Version", "Mode", "Stage", "DOCX Draft", "Approved")
        for s in self.states:
            tbl.add_row(
                s.get("version", "?"),
                s.get("release_mode", "release"),
                "Staged" if s.get("bga_zip") else "None",
                "Yes" if s.get("draft_docx_path") else "No",
                "Yes" if s.get("docx_approved") else "No",
                key=s.get("version", ""),
            )

    def _pick_selected(self) -> None:
        tbl = self.query_one("#resume_table", DataTable)
        if tbl.row_count == 0 or tbl.cursor_row is None:
            return
        rk, _ = tbl.coordinate_to_cell_key((tbl.cursor_row, 0))
        self.dismiss(str(rk.value))

    def on_data_table_row_selected(self, _event: DataTable.RowSelected) -> None:
        self._pick_selected()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel_btn":
            self.dismiss(None)
        elif event.button.id == "ok_btn":
            self._pick_selected()


class SettingsModal(ModalScreen[dict[str, Any] | None]):
    """Advanced persistent settings modal covering all config.yaml parameters."""

    CSS = """
    SettingsModal {
        align: center middle;
        background: rgba(14, 9, 24, 0.8);
    }
    #dialog {
        width: 82%;
        height: 85%;
        border: round #FF6D5A;
        background: #1A1626;
        color: #C8C6D7;
        padding: 1 2;
    }
    """

    def __init__(self, cfg: dict[str, Any]) -> None:
        super().__init__()
        self.cfg = cfg

    def compose(self) -> ComposeResult:
        bld = self.cfg.get("build", {})
        lint = self.cfg.get("lint", {})
        pkg = self.cfg.get("packaging", {})
        rn = self.cfg.get("release_notes", {})
        hooks = self.cfg.get("hooks", {})
        with Vertical(id="dialog"):
            yield Label("Advanced Persistent Settings (config.yaml)")
            with VerticalScroll():
                yield Label("Forbidden Production Macros (comma-separated):")
                yield Input(value=", ".join(bld.get("forbidden_macros", [])), id="s_macros")
                yield Label("Local Staging Root:")
                yield Input(value=pkg.get("local_staging_root", ""), id="s_staging")
                yield Label("LibreOffice Binary:")
                yield Input(value=rn.get("libreoffice_bin", "libreoffice"), id="s_lo")
                yield Label("DOCX Open Command:")
                yield Input(value=rn.get("open_command", "xdg-open"), id="s_open")
                yield Checkbox("Require Gerrit Change-Id", value=bool(lint.get("require_change_id", True)), id="s_cid")
                yield Checkbox("Require Redmine Refs #", value=bool(lint.get("require_refs", True)), id="s_refs")
                yield Checkbox("Allow Refs #TBD in Test Release", value=bool(lint.get("allow_tbd_in_test_release", True)), id="s_tbd")
                yield Checkbox("Auto-revert temporary patches after build", value=bool(hooks.get("auto_revert_patches", True)), id="s_rev")
            with Horizontal():
                yield Button("Apply & Save", variant="success", id="save_btn")
                yield Button("Cancel", id="cancel_btn")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel_btn":
            self.dismiss(None)
            return
        if event.button.id == "save_btn":
            macros = [m.strip() for m in self.query_one("#s_macros", Input).value.split(",") if m.strip()]
            self.dismiss(
                {
                    "forbidden_macros": macros,
                    "local_staging_root": self.query_one("#s_staging", Input).value.strip(),
                    "libreoffice_bin": self.query_one("#s_lo", Input).value.strip() or "libreoffice",
                    "open_command": self.query_one("#s_open", Input).value.strip(),
                    "require_change_id": self.query_one("#s_cid", Checkbox).value,
                    "require_refs": self.query_one("#s_refs", Checkbox).value,
                    "allow_tbd_in_test_release": self.query_one("#s_tbd", Checkbox).value,
                    "auto_revert_patches": self.query_one("#s_rev", Checkbox).value,
                }
            )


class ConfirmOverwriteModal(ModalScreen[bool]):
    """Simple confirmation dialog before overwriting an edited draft DOCX."""

    CSS = """
    ConfirmOverwriteModal {
        align: center middle;
        background: rgba(14, 9, 24, 0.8);
    }
    #dialog {
        width: 65%;
        height: auto;
        border: round #F5A623;
        background: #1A1626;
        color: #C8C6D7;
        padding: 1 2;
    }
    """

    def __init__(self, message: str) -> None:
        super().__init__()
        self.message = message

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self.message)
            with Horizontal():
                yield Button("Overwrite Draft", variant="warning", id="yes_btn")
                yield Button("Cancel", variant="primary", id="no_btn")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes_btn")
