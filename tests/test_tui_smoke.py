"""Async Textual pilot smoke tests for ReleaseWizardApp screens, modals, and gates."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from textual.widgets import Button, ContentSwitcher, DataTable, Input

WIZARD_DIR = Path(__file__).resolve().parent.parent
if str(WIZARD_DIR) not in sys.path:
    sys.path.insert(0, str(WIZARD_DIR))

from github.core.config import DEFAULT_CONFIG, save_config
from github.tui.app import ReleaseWizardApp
from github.tui.widgets import WorkflowNodeButton, format_build_log_line


async def _run_smoke(tmp_cfg_path: Path, tmp_stage_dir: Path) -> None:
    cfg = dict(DEFAULT_CONFIG)
    cfg["hooks"] = {
        "pre_build_patches": [
            {"path": "bootloader_Fix.patch", "enabled": True, "description": "BL"},
            {"path": "buildScriptChanges.patch", "enabled": True, "description": "Build"},
        ],
        "pre_build_scripts": [],
        "post_build_scripts": [],
        "auto_revert_patches": True,
    }
    cfg["build"] = dict(DEFAULT_CONFIG["build"])
    cfg["build"]["repo_root"] = str(Path("/home/rajeev/Documents/systart/latest_systart/sysg_gp5g"))
    cfg["packaging"] = dict(DEFAULT_CONFIG["packaging"])
    cfg["packaging"]["local_staging_root"] = str(tmp_stage_dir)
    cfg["release_notes"] = dict(DEFAULT_CONFIG["release_notes"])
    cfg["release_notes"]["open_command"] = ""
    save_config(cfg, tmp_cfg_path)

    app = ReleaseWizardApp(config_path=tmp_cfg_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause()
        assert app.preflight is not None
        assert app.preflight.version == "1.6.4"
        assert "1.19" in app.query_one("#in_cubeide", Input).value

        # Navigate to Commit Linter via Next button
        await pilot.click("#btn_next_0")
        await pilot.pause()
        assert app.query_one("#switcher", ContentSwitcher).current == "step1"
        assert app.query_one("#lint_table", DataTable).row_count == 14

        # Open CommitDetailModal and close it
        await pilot.click("#btn_inspect_commit")
        await pilot.pause()
        await pilot.click("#close_btn")
        await pilot.pause()

        # Navigate to Step 2 (Hooks & Build)
        await pilot.click("#btn_next_1")
        await pilot.pause()
        assert app.query_one("#switcher", ContentSwitcher).current == "step2"
        assert app.query_one("#hooks_table", DataTable).row_count == 2
        assert not app.query("#btn_hook_up")
        assert not app.query("#btn_hook_down")

        # Navigate to Step 3 (Release Notes) and generate Draft DOCX even without binaries
        await pilot.click("#nav_step3")
        await pilot.pause()
        assert app.query_one("#switcher", ContentSwitcher).current == "step3"
        assert app.query_one("#btn_approve_docx", Button).disabled
        assert app.query_one("#btn_next_3", Button).disabled
        if app.query_one("#in_base_docx", Input).value.strip():
            await pilot.click("#btn_gen_docx")
            await pilot.pause()
            assert app.draft_docx_path is not None and app.draft_docx_path.is_file()
            assert not app.query_one("#btn_approve_docx", Button).disabled
            assert not app.query_one("#btn_reopen_docx", Button).disabled

        # Verify Test Release mode disables Steps 3 & 4 and marks nodes skipped
        await pilot.click("#nav_step0")
        await pilot.pause()
        await pilot.click("#mode_test")
        await pilot.pause()
        assert app.query_one("#nav_step3", WorkflowNodeButton).disabled
        assert app.query_one("#nav_step4", WorkflowNodeButton).disabled
        assert app.query_one("#nav_step3", WorkflowNodeButton).status_state == "skip"
        assert not app.query_one("#btn_pub_test", Button).disabled

        # Verify error log highlighting activates build_error_card safely even with [brackets]
        app._append_build_log("../User/Src/a.c:12: error: implicit declaration of 'foo[0]'")
        await pilot.pause()
        assert "visible" in app.query_one("#build_error_card").classes


def test_log_formatter_highlights_and_escapes() -> None:
    from rich.text import Text

    sev_err, m_err = format_build_log_line("[ERROR] fail on [red]arr[0][/red]")
    assert sev_err == "err"
    assert "#E74C3C" in m_err
    parsed = Text.from_markup(m_err)
    assert "[ERROR] fail on [red]arr[0][/red]" in parsed.plain

    sev_warn, m_warn = format_build_log_line("foo.c:1: warning: unused variable")
    assert sev_warn == "warn"
    assert "#F5A623" in m_warn

    sev_ok, m_ok = format_build_log_line("[verify] OK: CRC match")
    assert sev_ok == "ok"
    assert "#2ECC71" in m_ok


def test_textual_wizard_smoke(tmp_path: Path) -> None:
    asyncio.run(_run_smoke(tmp_path / "cfg.yaml", tmp_path / "staging"))


def test_invalid_repo_root_does_not_crash_startup(tmp_path: Path) -> None:
    async def _run() -> None:
        cfg = dict(DEFAULT_CONFIG)
        cfg["build"] = dict(DEFAULT_CONFIG["build"])
        cfg["build"]["repo_root"] = str(tmp_path / "nonexistent_repo")
        cfg_p = tmp_path / "bad_repo_cfg.yaml"
        save_config(cfg, cfg_p)
        app = ReleaseWizardApp(config_path=cfg_p)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            assert app.preflight is None
            await pilot.click("#btn_next_0")
            await pilot.pause()
            assert app.query_one("#switcher", ContentSwitcher).current == "step0"

    asyncio.run(_run())
