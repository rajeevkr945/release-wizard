"""Main Textual TUI application with n8n-inspired dark node-graph workflow UI."""

from __future__ import annotations

import datetime
import os
import shlex
import subprocess
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any

from rich.markup import escape
from textual import work
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import (
    Button,
    Checkbox,
    ContentSwitcher,
    DataTable,
    Input,
    Label,
    RadioButton,
    RadioSet,
    RichLog,
    Static,
    TextArea,
)

from github.core.builder import BuildVerificationResult, run_debug_build, verify_release_artifacts
from github.core.commit_lint import (
    ParsedCommit,
    ReleaseNoteRow,
    group_commits_to_release_rows,
    load_commits_in_range,
)
from github.core.config import (
    find_repo_root,
    is_valid_repo_root,
    list_saved_states,
    load_config,
    load_state,
    resolve_staging_root,
    save_config,
    save_state,
)
from github.core.docx_notes import (
    export_docx_to_pdf,
    find_latest_release_docx,
    generate_release_notes_docx,
    parse_version_tables_from_docx,
)
from github.core.hook_runner import TransactionalPatchManager, run_custom_scripts
from github.core.mail_gen import copy_to_clipboard, render_release_mail, save_release_mail
from github.core.packager import StagedPackage, publish_to_smb, stage_bga_binaries
from github.core.preflight import PreflightReport, run_preflight
from github.tui.modals import (
    AddHookModal,
    CommitDetailModal,
    ConfirmOverwriteModal,
    NoteRowModal,
    ResumeModal,
    SettingsModal,
)
from github.tui.widgets import WorkflowNodeButton, format_build_log_line

DOTTED_CANVAS_LINE = " ".join(["·"] * 60)


class ReleaseWizardApp(App[None]):
    """Step-by-step n8n-style node-graph TUI wizard for GP5 Debug releases."""

    TITLE = "GP5 Release Workflow"
    BINDINGS = [
        ("ctrl+q", "quit_clean", "Quit"),
        ("ctrl+s", "save_cfg", "Save Defaults"),
        ("ctrl+o", "open_settings", "Settings"),
    ]

    CSS = """
    Screen {
        background: #0E0918;
        color: #C8C6D7;
    }

    /* Top Bar */
    #top_bar {
        height: 3;
        background: #1A1626;
        border-bottom: solid #3A364E;
        padding: 0 2;
        align: left middle;
    }
    #brand_title {
        width: 1fr;
        color: #F4F4F6;
        text-style: bold;
        padding-top: 1;
    }
    #mode_pill {
        width: auto;
        padding: 0 2;
        margin: 0 2;
        background: #2A1B24;
        color: #FF6D5A;
        border: round #FF6D5A;
        text-style: bold;
    }
    #mode_pill.test_mode {
        background: #282015;
        color: #F5A623;
        border: round #F5A623;
    }
    #global_status {
        width: auto;
        color: #C8C6D7;
        padding-top: 1;
    }

    /* Main Split Workspace */
    #main_row {
        height: 1fr;
        background: #0E0918;
    }

    /* Left Workflow Node Rail */
    #sidebar {
        width: 34;
        background: #130F1F;
        border-right: solid #3A364E;
        padding: 1 1;
    }
    #rail_header {
        color: #6E6A86;
        text-style: bold;
        margin-bottom: 1;
        padding-left: 1;
    }
    .node_card {
        width: 100%;
        height: 3;
        background: #1A1626;
        color: #C8C6D7;
        border: round #3A364E;
        content-align: left middle;
        padding: 0 1;
    }
    .node_card:hover {
        border: round #FF6D5A;
        background: #221C33;
    }
    .node_card.node_ok {
        border: round #2ECC71;
    }
    .node_card.node_run {
        border: round #F5A623;
    }
    .node_card.node_err {
        border: round #E74C3C;
        background: #26141C;
    }
    .node_card.node_skip {
        color: #6E6A86;
        background: #130F1F;
    }
    .node_card.node_active {
        border: round #FF6D5A;
        background: #271B29;
        color: #F4F4F6;
        text-style: bold;
    }
    .node_connector {
        height: 1;
        color: #3A364E;
        padding-left: 3;
    }
    .node_connector.conn_ok {
        color: #2ECC71;
    }
    .node_connector.conn_active {
        color: #FF6D5A;
    }
    #btn_settings {
        width: 100%;
        margin-top: 1;
        background: #1A1626;
        color: #C8C6D7;
        border: round #3A364E;
    }
    #btn_settings:hover {
        border: round #FF6D5A;
    }
    #sidebar_summary {
        margin-top: 1;
        padding: 0 1;
        color: #6E6A86;
    }

    /* Right Canvas & Inspector */
    #workspace {
        width: 1fr;
        background: #0E0918;
        padding: 0 2;
    }
    #switcher {
        height: 1fr;
    }
    .canvas_dots {
        height: 1;
        color: #262335;
        overflow: hidden hidden;
    }
    #status_banner {
        height: auto;
        padding: 0 2;
        margin-bottom: 1;
        background: #1A1626;
        color: #C8C6D7;
        border: round #3A364E;
    }
    #status_banner.banner_ok {
        border: round #2ECC71;
        color: #B7F0CC;
    }
    #status_banner.banner_warn {
        border: round #F5A623;
        color: #FCE3A6;
    }
    #status_banner.banner_err {
        border: round #E74C3C;
        background: #2A1218;
        color: #FFB4AB;
        text-style: bold;
    }
    .inspector_card {
        height: 1fr;
        background: #1A1626;
        border: round #FF6D5A;
        padding: 1 2;
    }
    .inspector_card > VerticalScroll {
        height: 1fr;
    }
    .step_title {
        text-style: bold;
        color: #F4F4F6;
        margin-bottom: 1;
    }
    .sub_card {
        height: auto;
        background: #130F1F;
        border: round #3A364E;
        padding: 0 1;
        margin-bottom: 1;
    }
    .field_row {
        height: auto;
        margin-bottom: 0;
        padding: 0 0 1 0;
    }
    .field_lbl {
        width: 22;
        color: #C8C6D7;
        padding-top: 1;
    }
    .field_in {
        width: 1fr;
        background: #0E0918;
        border: round #3A364E;
        color: #F4F4F6;
    }
    .field_in:focus {
        border: round #FF6D5A;
    }
    RadioSet {
        background: #130F1F;
        border: round #3A364E;
        padding: 0 1;
    }
    .btn_bar {
        height: auto;
        margin-top: 1;
    }
    .btn_bar Button {
        height: 1;
        min-width: 8;
        margin-right: 1;
        padding: 0 2;
        background: #241F33;
        color: #F4F4F6;
        border: none;
    }
    .btn_bar Button:hover {
        background: #352D4B;
        color: #FF6D5A;
    }
    .btn_bar Button.-primary {
        background: #FF6D5A;
        color: #0E0918;
        text-style: bold;
        border: none;
    }
    .btn_bar Button.-success {
        background: #2ECC71;
        color: #0E0918;
        text-style: bold;
        border: none;
    }
    .btn_bar Button.-warning {
        background: #F5A623;
        color: #0E0918;
        text-style: bold;
        border: none;
    }
    .btn_bar Button.-error {
        background: #E74C3C;
        color: #F4F4F6;
        text-style: bold;
        border: none;
    }
    DataTable {
        height: 1fr;
        min-height: 4;
        margin-bottom: 1;
        background: #130F1F;
        border: round #3A364E;
    }
    DataTable > .datatable--header {
        background: #241F33;
        color: #F4F4F6;
        text-style: bold;
    }
    DataTable > .datatable--cursor {
        background: #FF6D5A;
        color: #0E0918;
        text-style: bold;
    }
    #preflight_box {
        height: auto;
        background: #130F1F;
        border: round #3A364E;
        padding: 1 2;
        color: #C8C6D7;
    }
    #verify_box {
        height: auto;
        padding: 0 2;
        background: #130F1F;
        border: round #3A364E;
        color: #C8C6D7;
        margin-bottom: 1;
    }
    #verify_box.ok {
        border: round #2ECC71;
        color: #B7F0CC;
    }
    #verify_box.err {
        border: round #E74C3C;
        background: #2A1218;
        color: #FFB4AB;
        text-style: bold;
    }
    #build_error_card {
        display: none;
        height: auto;
        max-height: 8;
        padding: 0 2;
        margin-bottom: 1;
        background: #2A1218;
        border: round #E74C3C;
        color: #FFB4AB;
    }
    #build_error_card.visible {
        display: block;
    }
    #build_log {
        height: 1fr;
        min-height: 9;
        background: #0E0918;
        border: round #3A364E;
        padding: 0 1;
    }
    #mail_preview {
        height: 1fr;
        min-height: 12;
        background: #0E0918;
        border: round #3A364E;
        color: #F4F4F6;
    }

    /* Bottom Action Dock */
    #action_dock {
        height: 1;
        background: #1A1626;
        padding: 0 2;
        color: #6E6A86;
        content-align: left middle;
    }
    """

    def __init__(
        self,
        resume_version: str | None = None,
        config_path: Path | None = None,
        repo_override: str | None = None,
    ) -> None:
        super().__init__()
        self.config_path = config_path
        self.cfg: dict[str, Any] = load_config(config_path)
        configured_repo = repo_override or self.cfg.get("build", {}).get("repo_root", "")
        try:
            self.repo_root: Path | None = find_repo_root(configured=configured_repo)
        except FileNotFoundError:
            self.repo_root = Path(configured_repo).expanduser() if configured_repo else None
        self.release_mode: str = "release"
        self.preflight: PreflightReport | None = None
        self.commits: list[ParsedCommit] = []
        self.note_rows: list[ReleaseNoteRow] = []
        self._notes_edited: bool = False
        self._auto_base_docx: str = ""
        self._auto_gl_pkg: str = ""
        self.verified_build: BuildVerificationResult | None = None
        self.staged_pkg: StagedPackage | None = None
        self.draft_docx_path: Path | None = None
        self.approved_pdf_path: Path | None = None
        self.docx_approved: bool = False
        self.resume_version = resume_version
        self._busy = False
        self._cancel_event = threading.Event()
        self._active_patch_mgr: TransactionalPatchManager | None = None
        self._active_step = "step0"
        self._node_states: dict[str, str] = {
            "step0": "idle",
            "step1": "idle",
            "step2": "idle",
            "step3": "idle",
            "step4": "idle",
        }
        self._build_errors: list[str] = []

    def compose(self) -> ComposeResult:
        with Horizontal(id="top_bar"):
            yield Static("⚡ GP5 Release Workflow", id="brand_title")
            yield Static("CUSTOMER RELEASE", id="mode_pill")
            yield Static("[#6E6A86]● IDLE[/#6E6A86]", id="global_status")
        with Horizontal(id="main_row"):
            with Vertical(id="sidebar"):
                yield Label("WORKFLOW PIPELINE", id="rail_header")
                yield WorkflowNodeButton("01", "Preflight & Mode", "◆", id="nav_step0")
                yield Static("  │ ▼", id="conn_0_1", classes="node_connector")
                yield WorkflowNodeButton("02", "Commit Linter", "☰", id="nav_step1")
                yield Static("  │ ▼", id="conn_1_2", classes="node_connector")
                yield WorkflowNodeButton("03", "Hooks & Build", "⚙", id="nav_step2")
                yield Static("  │ ▼", id="conn_2_3", classes="node_connector")
                yield WorkflowNodeButton("04", "Notes & Review", "✎", id="nav_step3")
                yield Static("  │ ▼", id="conn_3_4", classes="node_connector")
                yield WorkflowNodeButton("05", "Release Mail", "✉", id="nav_step4")
                yield Button("⚙ Settings (Ctrl+O)", id="btn_settings")
                yield Static("", id="sidebar_summary")
            with Vertical(id="workspace"):
                yield Static(DOTTED_CANVAS_LINE, classes="canvas_dots")
                yield Static("Initializing workflow...", id="status_banner")
                with ContentSwitcher(initial="step0", id="switcher"):
                    yield self._build_step0()
                    yield self._build_step1()
                    yield self._build_step2()
                    yield self._build_step3()
                    yield self._build_step4()
                yield Static(DOTTED_CANVAS_LINE, classes="canvas_dots")
        yield Static(
            "[bold #F4F4F6][Tab][/bold #F4F4F6] Switch Pane  [#3A364E]│[/#3A364E]  "
            "[bold #F4F4F6][Enter][/bold #F4F4F6] Inspect/Edit Row  [#3A364E]│[/#3A364E]  "
            "[bold #F4F4F6][Ctrl+S][/bold #F4F4F6] Save Defaults  [#3A364E]│[/#3A364E]  "
            "[bold #F4F4F6][Ctrl+O][/bold #F4F4F6] Settings  [#3A364E]│[/#3A364E]  "
            "[bold #FF6D5A][Ctrl+Q][/bold #FF6D5A] Quit",
            id="action_dock",
        )

    def _field(self, label: str, widget_id: str, value: str = "", placeholder: str = "") -> Horizontal:
        return Horizontal(
            Label(label, classes="field_lbl"),
            Input(value=value, placeholder=placeholder, id=widget_id, classes="field_in"),
            classes="field_row",
        )

    def _build_step0(self) -> Vertical:
        pkg = self.cfg.get("packaging", {})
        bld = self.cfg.get("build", {})
        return Vertical(
            Label("NODE 01 · Release Mode, Configuration & Preflight", classes="step_title"),
            VerticalScroll(
                Horizontal(
                    Label("Release Type", classes="field_lbl"),
                    RadioSet(
                        RadioButton("Customer Release (Build + DOCX Notes + SMB + Mail)", value=True, id="mode_release"),
                        RadioButton("Test Release (Build + SMB only, no Notes/Mail)", id="mode_test"),
                        id="mode_radio",
                    ),
                    classes="field_row",
                ),
                self._field(
                    "Repository Path",
                    "in_repo_root",
                    str(self.repo_root) if self.repo_root else bld.get("repo_root", ""),
                    "/path/to/sysg_gp5g",
                ),
                self._field("Target Version", "in_version", ""),
                self._field("Release Redmine ID", "in_redmine", ""),
                self._field("Base Git Ref", "in_base_ref", ""),
                self._field("Variant Suffix", "in_variant", pkg.get("variant_suffix", "BGA")),
                self._field("SMB Share Root", "in_smb_root", pkg.get("smb_share_root", "")),
                self._field("SMB Folder Pattern", "in_smb_pattern", pkg.get("customer_folder_pattern", "")),
                self._field("STM32CubeIDE Path", "in_cubeide", bld.get("cubeide_path", ""), "Auto-detect /opt/st/stm32cubeide_*"),
                Static("", id="preflight_box"),
            ),
            Horizontal(
                Button("▶ Run Preflight", id="btn_preflight", variant="primary"),
                Button("↺ Resume Saved", id="btn_resume"),
                Button("Save Defaults", id="btn_save_cfg_0"),
                Button("Execute & Next →", id="btn_next_0", variant="success"),
                classes="btn_bar",
            ),
            id="step0",
            classes="inspector_card",
        )

    def _build_step1(self) -> Vertical:
        lint_cfg = self.cfg.get("lint", {})
        return Vertical(
            Label("NODE 02 · Gerrit Commit Message Linter", classes="step_title"),
            Horizontal(
                Label("Max Subject Chars", classes="field_lbl"),
                Input(value=str(lint_cfg.get("max_subject_length", 72)), id="in_max_subj", classes="field_in"),
                Label("Max Body Chars", classes="field_lbl"),
                Input(value=str(lint_cfg.get("max_body_line_length", 72)), id="in_max_body", classes="field_in"),
                classes="field_row",
            ),
            DataTable(id="lint_table", cursor_type="row"),
            Checkbox("Acknowledge flagged commit warnings/errors and allow proceeding", id="chk_lint_override"),
            Horizontal(
                Button("↺ Re-run Lint", id="btn_relint", variant="primary"),
                Button("Inspect Commit (Enter)", id="btn_inspect_commit"),
                Button("Next: Hooks & Build →", id="btn_next_1", variant="success"),
                classes="btn_bar",
            ),
            id="step1",
            classes="inspector_card",
        )

    def _build_step2(self) -> Vertical:
        return Vertical(
            Label("NODE 03 · Pre/Post Hooks & Debug Build Verification", classes="step_title"),
            DataTable(id="hooks_table", cursor_type="row"),
            Horizontal(
                Button("Toggle Enable", id="btn_toggle_hook"),
                Button("Add Hook", id="btn_add_hook"),
                Button("Remove Hook", id="btn_del_hook"),
                Button("Save Hooks", id="btn_save_cfg_2"),
                classes="btn_bar",
            ),
            Static("Build verification pending.", id="verify_box"),
            Static("", id="build_error_card"),
            RichLog(id="build_log", highlight=False, markup=True),
            Horizontal(
                Button("▶ Run Build & Verify", id="btn_run_build", variant="primary"),
                Button("■ Cancel Build", id="btn_cancel_build", variant="error", disabled=True),
                Button("Publish Test to SMB", id="btn_pub_test", variant="warning"),
                Button("Next: Release Notes →", id="btn_next_2", variant="success"),
                classes="btn_bar",
            ),
            id="step2",
            classes="inspector_card",
        )

    def _build_step3(self) -> Vertical:
        today_str = datetime.date.today().strftime("%b %d, %Y")
        return Vertical(
            Label("NODE 04 · Release Notes Curation & DOCX Review Gate", classes="step_title"),
            self._field("Release Date", "in_rel_date", today_str),
            self._field(
                "Base Cumulative DOCX",
                "in_base_docx",
                self.cfg.get("release_notes", {}).get("base_docx_override", ""),
                "Auto-detect highest version on SMB share",
            ),
            DataTable(id="notes_table", cursor_type="row"),
            Horizontal(
                Button("↺ Reset from Git", id="btn_notes_reset"),
                Button("Edit (Enter)", id="btn_note_edit"),
                Button("Add", id="btn_note_add"),
                Button("Delete", id="btn_note_del"),
                Button("Toggle Inc", id="btn_note_toggle"),
                Button("Up", id="btn_note_up"),
                Button("Down", id="btn_note_down"),
                classes="btn_bar",
            ),
            Horizontal(
                Button("1. Generate Draft DOCX & Open", id="btn_gen_docx", variant="primary"),
                Button("Re-open Draft", id="btn_reopen_docx", disabled=True),
                Button("2. Approve DOCX → PDF & SMB", id="btn_approve_docx", variant="warning", disabled=True),
                Button("Next: Release Mail →", id="btn_next_3", variant="success", disabled=True),
                classes="btn_bar",
            ),
            id="step3",
            classes="inspector_card",
        )

    def _build_step4(self) -> Vertical:
        mail_cfg = self.cfg.get("mail", {})
        return Vertical(
            Label("NODE 05 · Release Mail Dispatch", classes="step_title"),
            self._field("Recipient", "in_mail_to", mail_cfg.get("recipient", "Michael")),
            self._field("GitLab Package Link", "in_gl_pkg", mail_cfg.get("gitlab_package_link", "")),
            self._field("GitLab Source Link", "in_gl_src", mail_cfg.get("gitlab_source_link", "")),
            TextArea("", id="mail_preview"),
            Horizontal(
                Button("↺ Render from Approved DOCX", id="btn_render_mail", variant="primary"),
                Button("Save Mail Settings", id="btn_save_cfg_4"),
                Button("Copy (wl-copy)", id="btn_copy_mail", variant="success"),
                Button("Save release_mail.txt", id="btn_save_mail_txt"),
                classes="btn_bar",
            ),
            id="step4",
            classes="inspector_card",
        )

    # ----------------------------------------------------------------- Lifecycle
    def on_mount(self) -> None:
        lint_tbl = self.query_one("#lint_table", DataTable)
        lint_tbl.add_columns("SHA", "Status", "Type", "Refs #", "Change-Id", "Subj/Body", "Issues")

        hooks_tbl = self.query_one("#hooks_table", DataTable)
        hooks_tbl.add_columns("Phase", "Enabled", "Path", "Description")

        notes_tbl = self.query_one("#notes_table", DataTable)
        notes_tbl.add_columns("#", "Inc", "Section", "Title", "Redmine ID", "Bullets", "Commits")

        self._refresh_hooks_table()
        self._execute_preflight()
        self._sync_node_rail()
        if self.resume_version:
            self._apply_resume(self.resume_version)

    def on_unmount(self) -> None:
        self._cancel_event.set()
        if self._active_patch_mgr is not None:
            self._active_patch_mgr.revert()

    def action_quit_clean(self) -> None:
        self._cancel_event.set()
        if self._active_patch_mgr is not None:
            self._active_patch_mgr.revert()
        self.exit()

    def action_open_settings(self) -> None:
        self._sync_cfg_from_inputs()

        def _on_saved(res: dict[str, Any] | None) -> None:
            if not res:
                return
            self.cfg["build"]["forbidden_macros"] = res["forbidden_macros"]
            self.cfg["packaging"]["local_staging_root"] = res["local_staging_root"]
            self.cfg["release_notes"]["libreoffice_bin"] = res["libreoffice_bin"]
            self.cfg["release_notes"]["open_command"] = res["open_command"]
            self.cfg["lint"]["require_change_id"] = res["require_change_id"]
            self.cfg["lint"]["require_refs"] = res["require_refs"]
            self.cfg["lint"]["allow_tbd_in_test_release"] = res["allow_tbd_in_test_release"]
            self.cfg["hooks"]["auto_revert_patches"] = res["auto_revert_patches"]
            path = save_config(self.cfg, self.config_path)
            self._execute_preflight()
            self._set_banner(f"Updated & saved settings to {path}", severity="ok")

        self.push_screen(SettingsModal(self.cfg), _on_saved)

    # ----------------------------------------------------------------- Visual Helpers
    def _set_banner(self, msg: str, severity: str = "information") -> None:
        banner = self.query_one("#status_banner", Static)
        banner.update(msg)
        banner.remove_class("banner_ok", "banner_warn", "banner_err")
        if severity == "ok":
            banner.add_class("banner_ok")
        elif severity == "warning":
            banner.add_class("banner_warn")
            self.notify(msg, severity="warning", timeout=6)
        elif severity == "error":
            banner.add_class("banner_err")
            self.notify(msg, severity="error", timeout=6)

    def _set_global_status(self, state: str, label: str) -> None:
        gs = self.query_one("#global_status", Static)
        colors = {
            "idle": "#6E6A86",
            "running": "#F5A623",
            "ok": "#2ECC71",
            "error": "#E74C3C",
        }
        col = colors.get(state, "#6E6A86")
        sym = "✓" if state == "ok" else ("✕" if state == "error" else "●")
        gs.update(f"[bold {col}]{sym} {escape(label)}[/bold {col}]")

    def _sync_node_rail(self) -> None:
        for i in range(5):
            sid = f"step{i}"
            btn = self.query_one(f"#nav_{sid}", WorkflowNodeButton)
            st = self._node_states[sid]
            if self.release_mode == "test" and sid in ("step3", "step4"):
                st = "skip"
            btn.set_state(st, active=(sid == self._active_step))
        for i in range(4):
            conn = self.query_one(f"#conn_{i}_{i+1}", Static)
            conn.remove_class("conn_ok", "conn_active")
            if self._active_step == f"step{i+1}":
                conn.add_class("conn_active")
            elif self._node_states[f"step{i}"] == "ok":
                conn.add_class("conn_ok")
        self._refresh_sidebar_summary()

    def _sync_cfg_from_inputs(self) -> None:
        pkg = self.cfg["packaging"]
        bld = self.cfg["build"]
        lint = self.cfg["lint"]
        rn = self.cfg["release_notes"]
        mail = self.cfg["mail"]

        pkg["variant_suffix"] = self.query_one("#in_variant", Input).value.strip() or "BGA"
        pkg["smb_share_root"] = self.query_one("#in_smb_root", Input).value.strip()
        pat = self.query_one("#in_smb_pattern", Input).value.strip()
        if pat:
            key = "test_folder_pattern" if self.release_mode == "test" else "customer_folder_pattern"
            pkg[key] = pat
        repo_txt = self.query_one("#in_repo_root", Input).value.strip()
        if repo_txt:
            bld["repo_root"] = repo_txt
            self.repo_root = Path(repo_txt).expanduser().resolve()
        bld["cubeide_path"] = self.query_one("#in_cubeide", Input).value.strip()

        try:
            lint["max_subject_length"] = int(self.query_one("#in_max_subj", Input).value.strip())
            lint["max_body_line_length"] = int(self.query_one("#in_max_body", Input).value.strip())
        except ValueError:
            pass

        base_docx_val = self.query_one("#in_base_docx", Input).value.strip()
        if base_docx_val != self._auto_base_docx:
            rn["base_docx_override"] = base_docx_val
        mail["recipient"] = self.query_one("#in_mail_to", Input).value.strip() or "Michael"
        gl_pkg_val = self.query_one("#in_gl_pkg", Input).value.strip()
        if gl_pkg_val != self._auto_gl_pkg:
            mail["gitlab_package_link"] = gl_pkg_val
        mail["gitlab_source_link"] = self.query_one("#in_gl_src", Input).value.strip()

    def action_save_cfg(self) -> None:
        self._sync_cfg_from_inputs()
        path = save_config(self.cfg, self.config_path)
        self._set_banner(f"Saved persistent defaults to {path}", severity="ok")

    def _switch_step(self, step_id: str) -> None:
        if self.release_mode == "test" and step_id in ("step3", "step4"):
            self._set_banner("Test Release mode skips Release Notes and Release Mail.", severity="warning")
            return
        self._active_step = step_id
        self.query_one("#switcher", ContentSwitcher).current = step_id
        self._sync_node_rail()

    def _update_mode_ui(self) -> None:
        is_test = self.release_mode == "test"
        self.query_one("#nav_step3", WorkflowNodeButton).disabled = is_test
        self.query_one("#nav_step4", WorkflowNodeButton).disabled = is_test
        self.query_one("#btn_pub_test", Button).disabled = not is_test
        self.query_one("#btn_next_2", Button).disabled = is_test

        ver = self.query_one("#in_version", Input).value.strip() or (
            self.preflight.version if self.preflight else "?"
        )
        pill = self.query_one("#mode_pill", Static)
        if is_test:
            pill.add_class("test_mode")
            pill.update(f"TEST RELEASE · v{ver}")
        else:
            pill.remove_class("test_mode")
            pill.update(f"CUSTOMER RELEASE · v{ver}")

        pkg = self.cfg["packaging"]
        pat_key = "test_folder_pattern" if is_test else "customer_folder_pattern"
        self.query_one("#in_smb_pattern", Input).value = pkg.get(pat_key, "")
        self._sync_node_rail()

    def _refresh_sidebar_summary(self) -> None:
        ver = self.query_one("#in_version", Input).value.strip() or (
            self.preflight.version if self.preflight else "?"
        )
        docx_status = (
            "Skipped"
            if self.release_mode == "test"
            else ("Approved" if self.docx_approved else ("Draft" if self.draft_docx_path else "Pending"))
        )
        lines = [
            f"Ver  : {ver}",
            f"Build: {'OK' if self.staged_pkg else 'Pending'}",
            f"DOCX : {docx_status}",
        ]
        self.query_one("#sidebar_summary", Static).update("\n".join(lines))

    def _checkpoint(self) -> None:
        ver = self.query_one("#in_version", Input).value.strip()
        if not ver:
            return
        data = {
            "version": ver,
            "release_mode": self.release_mode,
            "redmine_id": self.query_one("#in_redmine", Input).value.strip(),
            "base_ref": self.query_one("#in_base_ref", Input).value.strip(),
            "release_date": self.query_one("#in_rel_date", Input).value.strip(),
            "stage_root": str(self.staged_pkg.stage_root) if self.staged_pkg else "",
            "bga_zip": str(self.staged_pkg.bga_zip_path) if self.staged_pkg else "",
            "staged_bin": str(self.staged_pkg.staged_bin_path) if self.staged_pkg else "",
            "staged_hex": str(self.staged_pkg.staged_hex_path) if self.staged_pkg else "",
            "bga_dir_name": self.staged_pkg.bga_dir_name if self.staged_pkg else "",
            "checksum_file": str(self.staged_pkg.checksum_file) if self.staged_pkg else "",
            "draft_docx_path": str(self.draft_docx_path) if self.draft_docx_path else "",
            "approved_pdf_path": str(self.approved_pdf_path) if self.approved_pdf_path else "",
            "docx_approved": self.docx_approved,
            "note_rows": [asdict(r) for r in self.note_rows],
        }
        save_state(ver, data)

    def _apply_resume(self, version: str) -> None:
        data = load_state(version)
        if not data:
            self._set_banner(f"No saved state found for {version}", severity="warning")
            return
        self.release_mode = data.get("release_mode", "release")
        self.query_one("#in_version", Input).value = data.get("version", "")
        self.query_one("#in_redmine", Input).value = data.get("redmine_id", "")
        self.query_one("#in_base_ref", Input).value = data.get("base_ref", "")
        self.query_one("#in_rel_date", Input).value = data.get("release_date", "")

        if data.get("bga_zip") and Path(data["bga_zip"]).is_file():
            self.staged_pkg = StagedPackage(
                stage_root=Path(data["stage_root"]),
                bga_dir_name=data["bga_dir_name"],
                bga_zip_path=Path(data["bga_zip"]),
                staged_bin_path=Path(data["staged_bin"]),
                staged_hex_path=Path(data["staged_hex"]),
                checksum_file=Path(data["checksum_file"]),
            )
            self._node_states["step2"] = "ok"
            vbox = self.query_one("#verify_box", Static)
            vbox.remove_class("err")
            vbox.add_class("ok")
            vbox.update(f"[PASS] Resumed staged package: {self.staged_pkg.bga_zip_path}")
        if data.get("draft_docx_path") and Path(data["draft_docx_path"]).is_file():
            self.draft_docx_path = Path(data["draft_docx_path"])
            self.query_one("#btn_approve_docx", Button).disabled = False
            self.query_one("#btn_reopen_docx", Button).disabled = False
        if data.get("approved_pdf_path") and Path(data["approved_pdf_path"]).is_file():
            self.approved_pdf_path = Path(data["approved_pdf_path"])
        self.docx_approved = bool(data.get("docx_approved", False))
        if self.docx_approved:
            self._node_states["step3"] = "ok"
            self.query_one("#btn_next_3", Button).disabled = False
        self.note_rows = [ReleaseNoteRow(**r) for r in data.get("note_rows", [])]
        self._notes_edited = bool(self.note_rows)
        self._refresh_notes_table()
        self._update_mode_ui()
        if self.docx_approved:
            self._render_mail_preview()
            self._switch_step("step4")
        elif self.draft_docx_path:
            self._switch_step("step3")
        self._set_banner(f"Resumed checkpoint for version {version}", severity="ok")

    # ----------------------------------------------------------------- Node 01: Preflight
    def _execute_preflight(self) -> None:
        self._sync_cfg_from_inputs()
        if not self.repo_root or not is_valid_repo_root(self.repo_root):
            self.preflight = None
            self._node_states["step0"] = "error"
            self._set_global_status("error", "INVALID REPO")
            msg = (
                f"Invalid Repository Path: '{self.repo_root or '(empty)'}'.\n"
                "Must contain GP5_Firmware/ and .git/. Update 'Repository Path' above and click Run Preflight."
            )
            self.query_one("#preflight_box", Static).update(f"[ERROR] {msg}")
            self._sync_node_rail()
            self._set_banner("Repository Path not found — enter valid sysg_gp5g path", severity="error")
            return

        smb = self.query_one("#in_smb_root", Input).value.strip()
        rep = run_preflight(
            self.repo_root, self.cfg, release_mode=self.release_mode, smb_share_override=smb
        )
        self.preflight = rep

        if not self.query_one("#in_version", Input).value.strip():
            self.query_one("#in_version", Input).value = rep.version
        if not self.query_one("#in_redmine", Input).value.strip() and rep.release_redmine_id:
            self.query_one("#in_redmine", Input).value = rep.release_redmine_id
        if not self.query_one("#in_base_ref", Input).value.strip() and rep.prev_release_sha:
            self.query_one("#in_base_ref", Input).value = rep.prev_release_sha
        if not self.query_one("#in_cubeide", Input).value.strip() and rep.cubeide_path:
            self.query_one("#in_cubeide", Input).value = rep.cubeide_path

        ver = self.query_one("#in_version", Input).value.strip() or rep.version
        ver_under = ver.replace(".", "_")
        pkg_tpl = self.cfg.get("mail", {}).get("gitlab_package_link", "GP5_Firmware_{ver_underscore}")
        gl_in = self.query_one("#in_gl_pkg", Input)
        if "{ver_underscore}" in pkg_tpl or not gl_in.value.strip():
            formatted = pkg_tpl.format(version=ver, ver_underscore=ver_under)
            self._auto_gl_pkg = formatted
            gl_in.value = formatted

        if not self.query_one("#in_base_docx", Input).value.strip():
            latest = find_latest_release_docx(Path(smb), exclude_version=ver)
            if latest:
                self._auto_base_docx = str(latest)
                self.query_one("#in_base_docx", Input).value = str(latest)

        lines = [
            f"Branch       : {rep.branch} @ {rep.head_sha} ({rep.head_subject})",
            f"Version      : {rep.version}  (CONFIG_VERSION={rep.config_version})",
            f"Prev Release : {rep.prev_release_sha[:7] if rep.prev_release_sha else 'N/A'} ({rep.prev_release_subject or 'none'})",
            f"CubeIDE      : {rep.cubeide_path or 'NOT FOUND'}",
            f"SMB Writable : {'YES' if rep.smb_accessible else 'NO'}",
        ]
        for w in rep.warnings:
            lines.append(f"[WARN]  {w}")
        for e in rep.errors:
            lines.append(f"[ERROR] {e}")
        self.query_one("#preflight_box", Static).update("\n".join(lines))

        self._node_states["step0"] = "ok" if rep.ok else "error"
        self._set_global_status("ok" if rep.ok else "error", "READY" if rep.ok else "PREFLIGHT ERR")
        self._update_mode_ui()
        self._set_banner(
            "Preflight checks passed." if rep.ok else "Preflight flagged errors — inspect Node 01.",
            severity="ok" if rep.ok else "error",
        )

    # ----------------------------------------------------------------- Node 02: Lint
    def _run_commit_lint(self) -> None:
        self._sync_cfg_from_inputs()
        if not self.repo_root or not is_valid_repo_root(self.repo_root):
            self._set_banner("Valid Repository Path required in Node 01 before linting.", severity="error")
            return
        base_ref = self.query_one("#in_base_ref", Input).value.strip()
        self.commits = load_commits_in_range(
            self.repo_root,
            base_ref,
            "HEAD",
            self.cfg["lint"],
            release_mode=self.release_mode,
        )
        tbl = self.query_one("#lint_table", DataTable)
        tbl.clear()
        err_cnt = 0
        warn_cnt = 0
        for idx, c in enumerate(self.commits):
            if c.has_errors:
                status = "ERROR"
                err_cnt += 1
            elif c.has_issues:
                status = "WARN"
                warn_cnt += 1
            else:
                status = "OK"
            max_b = max((len(l) for l in c.body.splitlines() if not l.startswith("Change-Id:")), default=0)
            lens = f"{len(c.subject)}/{max_b}"
            cid = c.change_id[:10] + "..." if c.change_id else "MISSING"
            refs = f"#{c.redmine_id}" if c.redmine_id else "NONE"
            iss_txt = "; ".join(i.rule for i in c.issues) if c.issues else "-"
            tbl.add_row(c.short_sha, status, c.commit_type, refs, cid, lens, iss_txt, key=str(idx))

        if not self._notes_edited:
            self.note_rows = group_commits_to_release_rows(self.commits)
            self._refresh_notes_table()

        chk = self.query_one("#chk_lint_override", Checkbox)
        if err_cnt == 0 and warn_cnt == 0:
            chk.value = True
            self._node_states["step1"] = "ok"
            self._set_banner(f"Linted {len(self.commits)} commit(s): all clean.", severity="ok")
        else:
            chk.value = False
            self._node_states["step1"] = "error" if err_cnt else "running"
            self._set_banner(
                f"Linted {len(self.commits)} commit(s): {err_cnt} error(s), {warn_cnt} warning(s).",
                severity="error" if err_cnt else "warning",
            )
        self._sync_node_rail()

    # ----------------------------------------------------------------- Node 03: Hooks & Build
    def _refresh_hooks_table(self) -> None:
        tbl = self.query_one("#hooks_table", DataTable)
        tbl.clear()
        hooks = self.cfg.get("hooks", {})
        for phase in ("pre_build_patches", "pre_build_scripts", "post_build_scripts"):
            for i, entry in enumerate(hooks.get(phase, [])):
                if isinstance(entry, str):
                    entry = {"path": entry, "enabled": True, "description": ""}
                en = "YES" if entry.get("enabled", True) else "NO"
                tbl.add_row(
                    phase,
                    en,
                    entry.get("path", ""),
                    entry.get("description", ""),
                    key=f"{phase}:{i}",
                )

    def _selected_hook_key(self) -> tuple[str, int] | None:
        tbl = self.query_one("#hooks_table", DataTable)
        if tbl.row_count == 0 or tbl.cursor_row is None:
            return None
        rk, _ = tbl.coordinate_to_cell_key((tbl.cursor_row, 0))
        phase, idx_s = str(rk.value).split(":", 1)
        return phase, int(idx_s)

    def _reset_build_diagnostics(self) -> None:
        self._build_errors.clear()
        err_card = self.query_one("#build_error_card", Static)
        err_card.remove_class("visible")
        err_card.update("")
        vbox = self.query_one("#verify_box", Static)
        vbox.remove_class("ok", "err")
        vbox.update("Running build & verification...")
        self.query_one("#build_log", RichLog).clear()

    def _append_build_log(self, raw_line: str) -> None:
        sev, formatted = format_build_log_line(raw_line)
        self.query_one("#build_log", RichLog).write(formatted)
        if sev == "err":
            self._build_errors.append(raw_line)
            err_card = self.query_one("#build_error_card", Static)
            err_card.add_class("visible")
            tail = self._build_errors[-6:]
            summary = f"[bold #E74C3C]✕ {len(self._build_errors)} Error(s) Detected:[/bold #E74C3C]\n" + "\n".join(
                f"  [bold #FFB4AB]• {escape(e)}[/bold #FFB4AB]" for e in tail
            )
            err_card.update(summary)

    @work(thread=True)
    def _worker_build_and_verify(self) -> None:
        def post_log(line: str) -> None:
            self.call_from_thread(self._append_build_log, line)

        self._busy = True
        self._cancel_event.clear()

        def _ui_start() -> None:
            self._reset_build_diagnostics()
            self._node_states["step2"] = "running"
            self._set_global_status("running", "BUILDING")
            self._sync_node_rail()
            self.query_one("#btn_cancel_build", Button).disabled = False
            self.query_one("#btn_run_build", Button).disabled = True

        self.call_from_thread(_ui_start)

        ver = self.query_one("#in_version", Input).value.strip()
        cubeide = self.query_one("#in_cubeide", Input).value.strip()
        hooks = self.cfg.get("hooks", {})
        auto_rev = bool(hooks.get("auto_revert_patches", True))
        ctx = {
            "version": ver,
            "release_mode": self.release_mode,
            "repo_root": str(self.repo_root),
            "stage_dir": "",
            "bin_path": "",
            "hex_path": "",
        }

        assert self.repo_root is not None
        pm = TransactionalPatchManager(self.repo_root, log_cb=post_log)
        self._active_patch_mgr = pm
        try:
            pm.apply_patches(hooks.get("pre_build_patches", []))
            run_custom_scripts(
                hooks.get("pre_build_scripts", []),
                "pre_build",
                self.repo_root,
                ctx,
                post_log,
                cancel_event=self._cancel_event,
            )
            run_debug_build(
                self.repo_root,
                cubeide,
                self.cfg,
                log_cb=post_log,
                cancel_event=self._cancel_event,
            )
            res = verify_release_artifacts(self.repo_root, ver, self.cfg)
            post_log(
                f"[verify] OK: bin={res.bin_size}B crc=0x{res.bin_crc32:08X} "
                f"embedded={res.embedded_version} ({res.embedded_build_date})"
            )
            staged = stage_bga_binaries(
                res.bin_path, res.hex_path, ver, self.cfg, self.repo_root
            )
            ctx.update(
                {
                    "stage_dir": str(staged.stage_root),
                    "bin_path": str(staged.staged_bin_path),
                    "hex_path": str(staged.staged_hex_path),
                }
            )
            run_custom_scripts(
                hooks.get("post_build_scripts", []),
                "post_build",
                self.repo_root,
                ctx,
                post_log,
                cancel_event=self._cancel_event,
            )
            reverted = pm.revert() if auto_rev else []
            if reverted:
                post_log(f"[hooks] Reverted temporary patches cleanly: {', '.join(reverted)}")

            self.verified_build = res
            self.staged_pkg = staged

            def _on_ok() -> None:
                vbox = self.query_one("#verify_box", Static)
                vbox.remove_class("err")
                vbox.add_class("ok")
                vbox.update(
                    f"[PASS] {staged.bga_zip_path.name} | BIN={res.bin_size}B CRC32=0x{res.bin_crc32:08X} | "
                    f"Bootloader=OK | AppVersion={res.embedded_version} ({res.embedded_build_date}) | "
                    f"PatchesReverted={'YES' if auto_rev else 'KEPT'}"
                )
                self._node_states["step2"] = "ok"
                self._set_global_status("ok", "BUILD VERIFIED")
                self._checkpoint()
                self._sync_node_rail()
                self._set_banner(f"Build & verification PASSED for {ver}.", severity="ok")

            self.call_from_thread(_on_ok)
        except Exception as exc:
            if auto_rev:
                pm.revert()
            post_log(f"[ERROR] {exc}")

            def _on_err() -> None:
                vbox = self.query_one("#verify_box", Static)
                vbox.remove_class("ok")
                vbox.add_class("err")
                vbox.update(f"[FAIL] {exc}")
                self._node_states["step2"] = "error"
                self._set_global_status("error", "BUILD FAILED")
                self._sync_node_rail()
                self._set_banner(f"Build/Verify failed: {exc}", severity="error")

            self.call_from_thread(_on_err)
        finally:
            if auto_rev:
                pm.revert()
            self._active_patch_mgr = None
            self._busy = False
            self.call_from_thread(lambda: setattr(self.query_one("#btn_cancel_build", Button), "disabled", True))
            self.call_from_thread(lambda: setattr(self.query_one("#btn_run_build", Button), "disabled", False))

    # ----------------------------------------------------------------- Node 04: Notes
    def _refresh_notes_table(self) -> None:
        tbl = self.query_one("#notes_table", DataTable)
        tbl.clear()
        for idx, r in enumerate(self.note_rows):
            sec = "Feature" if r.category == "feature" else "Fix"
            inc = "YES" if r.included else "no"
            tbl.add_row(
                str(idx + 1),
                inc,
                sec,
                r.title[:48],
                r.redmine_id,
                str(len(r.bullets)),
                ",".join(r.commits[:3]),
                key=str(idx),
            )

    def _selected_note_index(self) -> int | None:
        tbl = self.query_one("#notes_table", DataTable)
        if tbl.row_count == 0 or tbl.cursor_row is None:
            return None
        row_key, _ = tbl.coordinate_to_cell_key((tbl.cursor_row, 0))
        return int(str(row_key.value))

    def _open_docx_for_review(self, docx_path: Path) -> None:
        has_disp = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
        opener = self.cfg.get("release_notes", {}).get("open_command", "xdg-open")
        if has_disp and opener:
            try:
                subprocess.Popen(
                    [*shlex.split(opener), str(docx_path)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                msg = f"Draft created & opened ({docx_path.name}). Review/edit, then click Approve."
                self._set_banner(msg, severity="ok")
                self.notify(msg, timeout=6)
                return
            except Exception as exc:
                self._set_banner(
                    f"Saved DOCX at {docx_path} (auto-open failed: {exc}). Open manually, then Approve.",
                    severity="warning",
                )
                return
        msg = f"Saved DOCX at {docx_path} (headless session). Review manually, then Approve."
        self._set_banner(msg, severity="ok")
        self.notify(msg, timeout=8)

    def _resolve_stage_dir(self, version: str) -> Path:
        if self.staged_pkg:
            return self.staged_pkg.stage_root
        base = resolve_staging_root(self.cfg)
        stage_dir = base / f"GP5_Firmware_{version.replace('.', '_')}"
        stage_dir.mkdir(parents=True, exist_ok=True)
        return stage_dir

    def _generate_draft_docx(self) -> None:
        self._sync_cfg_from_inputs()
        ver = self.query_one("#in_version", Input).value.strip()
        if not ver:
            self._set_banner("Target Version is empty — run Preflight in Node 01 first.", severity="error")
            return
        base_raw = self.query_one("#in_base_docx", Input).value.strip()
        if not base_raw:
            latest = find_latest_release_docx(
                Path(self.query_one("#in_smb_root", Input).value.strip()),
                exclude_version=ver,
            )
            if latest:
                base_raw = str(latest)
                self.query_one("#in_base_docx", Input).value = base_raw
        base_docx = Path(base_raw) if base_raw else Path("")
        if not base_raw or not base_docx.is_file():
            self._set_banner(f"Base Cumulative DOCX not found: {base_raw or '(empty)'}", severity="error")
            return
        if not self.note_rows and not self.commits and self.repo_root and is_valid_repo_root(self.repo_root):
            base_ref = self.query_one("#in_base_ref", Input).value.strip()
            self.commits = load_commits_in_range(
                self.repo_root, base_ref, "HEAD", self.cfg["lint"], release_mode=self.release_mode
            )
            self.note_rows = group_commits_to_release_rows(self.commits)
            self._refresh_notes_table()

        rdate = self.query_one("#in_rel_date", Input).value.strip()
        rid = self.query_one("#in_redmine", Input).value.strip()
        stage_dir = self._resolve_stage_dir(ver)
        out_docx = stage_dir / f"GP5_Firmware_Release_Notes_{ver}.docx"
        try:
            generate_release_notes_docx(base_docx, out_docx, ver, rdate, rid, self.note_rows)
        except Exception as exc:
            self._set_banner(f"DOCX generation failed: {exc}", severity="error")
            return
        self.draft_docx_path = out_docx
        self.docx_approved = False
        self._node_states["step3"] = "running"
        self.query_one("#btn_approve_docx", Button).disabled = False
        self.query_one("#btn_reopen_docx", Button).disabled = False
        self.query_one("#btn_next_3", Button).disabled = True
        self._checkpoint()
        self._sync_node_rail()
        self._open_docx_for_review(out_docx)

    def _render_mail_preview(self) -> None:
        self._sync_cfg_from_inputs()
        ver = self.query_one("#in_version", Input).value.strip()
        features = [r for r in self.note_rows if r.category == "feature" and r.included]
        fixes = [r for r in self.note_rows if r.category == "fix" and r.included]
        mail_txt = render_release_mail(
            version=ver,
            recipient=self.query_one("#in_mail_to", Input).value,
            gitlab_package_link=self.query_one("#in_gl_pkg", Input).value,
            gitlab_source_link=self.query_one("#in_gl_src", Input).value,
            variant=self.cfg["packaging"].get("variant_suffix", "BGA"),
            features=features,
            fixes=fixes,
        )
        self.query_one("#mail_preview", TextArea).load_text(mail_txt)

    # ----------------------------------------------------------------- Events
    def on_radio_set_changed(self, event: RadioSet.Changed) -> None:
        if event.radio_set.id == "mode_radio":
            self.release_mode = "test" if event.pressed.id == "mode_test" else "release"
            self._update_mode_ui()
            if self.preflight:
                self._execute_preflight()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        tid = event.data_table.id
        if tid == "lint_table":
            idx = int(str(event.row_key.value))
            self.push_screen(CommitDetailModal(self.commits[idx]))
        elif tid == "notes_table":
            idx = int(str(event.row_key.value))
            def _on_edit(updated: ReleaseNoteRow | None) -> None:
                if updated:
                    self.note_rows[idx] = updated
                    self._notes_edited = True
                    self._refresh_notes_table()
            self.push_screen(NoteRowModal(self.note_rows[idx]), _on_edit)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid.startswith("nav_step"):
            self._switch_step(bid.replace("nav_", ""))
            return
        if bid == "btn_settings":
            self.action_open_settings()
            return
        if bid == "btn_cancel_build":
            self._cancel_event.set()
            self._set_banner("Cancelling build and reverting temporary patches...", severity="warning")
            return
        if self._busy:
            self._set_banner("Build job is running; click Cancel Build or wait.", severity="warning")
            return

        if bid == "btn_preflight":
            self._execute_preflight()
        elif bid == "btn_resume":
            states = list_saved_states()
            if not states:
                self._set_banner("No saved release checkpoints found in .release_state/", severity="warning")
            elif len(states) == 1:
                self._apply_resume(states[0]["version"])
            else:
                self.push_screen(
                    ResumeModal(states),
                    lambda ver: self._apply_resume(ver) if ver else None,
                )
        elif bid in ("btn_save_cfg_0", "btn_save_cfg_2", "btn_save_cfg_4"):
            self.action_save_cfg()
        elif bid == "btn_next_0":
            if not self.preflight or not self.preflight.ok:
                self._set_banner("Fix Preflight errors before proceeding.", severity="error")
                return
            if self.release_mode == "test":
                self._switch_step("step2")
            else:
                self._run_commit_lint()
                self._switch_step("step1")
        elif bid == "btn_relint":
            self._run_commit_lint()
        elif bid == "btn_inspect_commit":
            tbl = self.query_one("#lint_table", DataTable)
            if tbl.row_count and tbl.cursor_row is not None:
                rk, _ = tbl.coordinate_to_cell_key((tbl.cursor_row, 0))
                self.push_screen(CommitDetailModal(self.commits[int(str(rk.value))]))
        elif bid == "btn_next_1":
            has_issues = any(c.has_issues for c in self.commits)
            ok_override = self.query_one("#chk_lint_override", Checkbox).value
            if has_issues and not ok_override:
                self._set_banner("Acknowledge flagged commit warnings/errors checkbox first.", severity="warning")
                return
            if self._node_states["step1"] != "ok":
                self._node_states["step1"] = "ok"
            self._switch_step("step2")
        elif bid == "btn_toggle_hook":
            sel = self._selected_hook_key()
            if sel:
                phase, idx = sel
                entry = self.cfg["hooks"][phase][idx]
                if isinstance(entry, dict):
                    entry["enabled"] = not entry.get("enabled", True)
                self._refresh_hooks_table()
        elif bid == "btn_del_hook":
            sel = self._selected_hook_key()
            if sel:
                phase, idx = sel
                del self.cfg["hooks"][phase][idx]
                self._refresh_hooks_table()
        elif bid == "btn_add_hook":
            def _on_add(res: dict | None) -> None:
                if res:
                    phase = res.pop("phase")
                    self.cfg["hooks"].setdefault(phase, []).append(res)
                    self._refresh_hooks_table()
            self.push_screen(AddHookModal(), _on_add)
        elif bid == "btn_run_build":
            self._sync_cfg_from_inputs()
            if not self.repo_root or not is_valid_repo_root(self.repo_root):
                self._set_banner("Valid Repository Path required in Node 01 before building.", severity="error")
                return
            self._worker_build_and_verify()
        elif bid == "btn_pub_test":
            if not self.staged_pkg:
                self._set_banner("Run Build & Verify first.", severity="warning")
                return
            self._sync_cfg_from_inputs()
            ver = self.query_one("#in_version", Input).value.strip()
            pat = self.query_one("#in_smb_pattern", Input).value.strip()
            smb = Path(self.query_one("#in_smb_root", Input).value.strip())
            try:
                out = publish_to_smb(
                    self.staged_pkg, ver, "test", smb, folder_pattern_override=pat, cfg=self.cfg
                )
                self._set_global_status("ok", "TEST PUBLISHED")
                self._set_banner(f"Test Release uploaded to {out['smb_folder']}", severity="ok")
            except Exception as exc:
                self._set_banner(f"SMB upload failed: {exc}", severity="error")
        elif bid == "btn_next_2":
            if not self.staged_pkg:
                self._set_banner("Build & Verify must succeed before generating release notes.", severity="warning")
                return
            if not self.note_rows and self.commits:
                self.note_rows = group_commits_to_release_rows(self.commits)
                self._refresh_notes_table()
            self._switch_step("step3")
        elif bid == "btn_notes_reset":
            self.note_rows = group_commits_to_release_rows(self.commits)
            self._notes_edited = False
            self._refresh_notes_table()
        elif bid == "btn_note_edit":
            idx = self._selected_note_index()
            if idx is not None:
                def _on_edit(updated: ReleaseNoteRow | None) -> None:
                    if updated:
                        self.note_rows[idx] = updated
                        self._notes_edited = True
                        self._refresh_notes_table()
                self.push_screen(NoteRowModal(self.note_rows[idx]), _on_edit)
        elif bid == "btn_note_add":
            def _on_new(created: ReleaseNoteRow | None) -> None:
                if created:
                    self.note_rows.append(created)
                    self._notes_edited = True
                    self._refresh_notes_table()
            self.push_screen(NoteRowModal(), _on_new)
        elif bid == "btn_note_del":
            idx = self._selected_note_index()
            if idx is not None:
                del self.note_rows[idx]
                self._notes_edited = True
                self._refresh_notes_table()
        elif bid == "btn_note_toggle":
            idx = self._selected_note_index()
            if idx is not None:
                self.note_rows[idx].included = not self.note_rows[idx].included
                self._notes_edited = True
                self._refresh_notes_table()
        elif bid == "btn_note_up":
            idx = self._selected_note_index()
            if idx is not None and idx > 0:
                self.note_rows[idx - 1], self.note_rows[idx] = self.note_rows[idx], self.note_rows[idx - 1]
                self._notes_edited = True
                self._refresh_notes_table()
        elif bid == "btn_note_down":
            idx = self._selected_note_index()
            if idx is not None and idx + 1 < len(self.note_rows):
                self.note_rows[idx + 1], self.note_rows[idx] = self.note_rows[idx], self.note_rows[idx + 1]
                self._notes_edited = True
                self._refresh_notes_table()
        elif bid == "btn_gen_docx":
            if self.draft_docx_path and self.draft_docx_path.is_file():
                self.push_screen(
                    ConfirmOverwriteModal(
                        f"{self.draft_docx_path.name} already exists (any manual edits will be overwritten). Regenerate?"
                    ),
                    lambda ok: self._generate_draft_docx() if ok else None,
                )
            else:
                self._generate_draft_docx()
        elif bid == "btn_reopen_docx":
            if self.draft_docx_path and self.draft_docx_path.is_file():
                self._open_docx_for_review(self.draft_docx_path)
            else:
                self._set_banner("No draft DOCX exists yet.", severity="warning")
        elif bid == "btn_approve_docx":
            if not self.draft_docx_path:
                return
            self._sync_cfg_from_inputs()
            ver = self.query_one("#in_version", Input).value.strip()
            try:
                feats, fixes = parse_version_tables_from_docx(self.draft_docx_path, ver)
                if feats or fixes:
                    self.note_rows = feats + fixes
                    self._refresh_notes_table()
                lo_bin = self.cfg.get("release_notes", {}).get("libreoffice_bin", "libreoffice")
                out_dir = self._resolve_stage_dir(ver)
                pdf_path = export_docx_to_pdf(self.draft_docx_path, out_dir, lo_bin)
                self.approved_pdf_path = pdf_path
                if self.staged_pkg:
                    smb = Path(self.query_one("#in_smb_root", Input).value.strip())
                    pat = self.query_one("#in_smb_pattern", Input).value.strip()
                    res = publish_to_smb(
                        self.staged_pkg,
                        ver,
                        "release",
                        smb,
                        docx_path=self.draft_docx_path,
                        pdf_path=pdf_path,
                        folder_pattern_override=pat,
                        cfg=self.cfg,
                    )
                    msg = f"Approved! PDF exported & release uploaded to {res['smb_folder']}"
                else:
                    msg = f"Approved! PDF exported to {pdf_path} (SMB upload skipped — binaries not built yet)."
                self.docx_approved = True
                self._node_states["step3"] = "ok"
                self.query_one("#btn_next_3", Button).disabled = False
                self._checkpoint()
                self._sync_node_rail()
                self._render_mail_preview()
                self._set_banner(msg, severity="ok")
                self.notify(msg, timeout=6)
            except Exception as exc:
                self._node_states["step3"] = "error"
                self._sync_node_rail()
                self._set_banner(f"Approval / PDF / SMB publish failed: {exc}", severity="error")
        elif bid == "btn_next_3":
            if not self.docx_approved:
                self._set_banner("DOCX review must be approved first.", severity="warning")
                return
            self._render_mail_preview()
            self._switch_step("step4")
        elif bid == "btn_render_mail":
            self._render_mail_preview()
            self._set_banner("Release Mail re-rendered from approved notes & GitLab inputs.", severity="ok")
        elif bid in ("btn_copy_mail", "btn_save_mail_txt"):
            gl_pkg = self.query_one("#in_gl_pkg", Input).value.strip()
            gl_src = self.query_one("#in_gl_src", Input).value.strip()
            if "{ver_underscore}" in gl_pkg or not gl_pkg or not gl_src:
                self._set_banner("Enter valid GitLab Package and Source links before exporting.", severity="warning")
                return
            txt = self.query_one("#mail_preview", TextArea).text
            if bid == "btn_copy_mail":
                ok, tool = copy_to_clipboard(txt)
                if ok:
                    self._node_states["step4"] = "ok"
                    self._set_global_status("ok", "RELEASE COMPLETE")
                    self._sync_node_rail()
                self._set_banner(
                    f"Copied Release Mail via {tool}" if ok else f"Clipboard failed: {tool}",
                    severity="ok" if ok else "error",
                )
            else:
                ver = self.query_one("#in_version", Input).value.strip() or "unknown"
                dest = self._resolve_stage_dir(ver) / f"release_mail_{ver}.txt"
                save_release_mail(txt, dest)
                self._node_states["step4"] = "ok"
                self._set_global_status("ok", "RELEASE COMPLETE")
                self._sync_node_rail()
                self._set_banner(f"Saved Release Mail to {dest}", severity="ok")
