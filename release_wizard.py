#!/usr/bin/env python3
"""GP5 Firmware Release Wizard — Textual TUI & CLI entry point."""

from __future__ import annotations

import sys
from pathlib import Path

import click

# Allow importing `core` and `tui` when invoked from anywhere.
WIZARD_DIR = Path(__file__).resolve().parent
if str(WIZARD_DIR) not in sys.path:
    sys.path.insert(0, str(WIZARD_DIR))

from github.core.builder import verify_release_artifacts
from github.core.commit_lint import group_commits_to_release_rows, load_commits_in_range
from github.core.config import find_repo_root, load_config
from github.core.preflight import run_preflight


def _resolve_repo(cfg: dict, repo_opt: str | None) -> Path:
    return find_repo_root(configured=repo_opt or cfg.get("build", {}).get("repo_root", ""))


@click.group(invoke_without_command=True)
@click.option("--resume", "resume_ver", default=None, help="Resume saved checkpoint for version (e.g. 1.6.4)")
@click.option("--repo", "repo_path", default=None, help="Path to sysg_gp5g repository")
@click.pass_context
def cli(ctx: click.Context, resume_ver: str | None, repo_path: str | None) -> None:
    """Launch the GP5 Release Wizard TUI (or run a headless subcommand)."""
    if ctx.invoked_subcommand is None:
        from github.tui.app import ReleaseWizardApp

        ReleaseWizardApp(resume_version=resume_ver, repo_override=repo_path).run()


@cli.command()
@click.option("--mode", type=click.Choice(["release", "test"]), default="release")
@click.option("--repo", "repo_path", default=None, help="Path to sysg_gp5g repository")
def preflight(mode: str, repo_path: str | None) -> None:
    """Run preflight checks in the terminal."""
    cfg = load_config()
    repo = _resolve_repo(cfg, repo_path)
    rep = run_preflight(repo, cfg, release_mode=mode)
    click.echo(f"Branch: {rep.branch} @ {rep.head_sha} | Version: {rep.version} | CONFIG_VERSION: {rep.config_version}")
    click.echo(f"CubeIDE: {rep.cubeide_path or 'MISSING'} | SMB accessible: {rep.smb_accessible}")
    for w in rep.warnings:
        click.echo(f"[WARN]  {w}")
    for e in rep.errors:
        click.echo(f"[ERROR] {e}", err=True)
    sys.exit(0 if rep.ok else 1)


@cli.command()
@click.option("--base", "base_ref", default=None, help="Base git ref (defaults to previous [Release] commit)")
@click.option("--head", "head_ref", default="HEAD")
@click.option("--mode", type=click.Choice(["release", "test"]), default="release")
@click.option("--repo", "repo_path", default=None, help="Path to sysg_gp5g repository")
def lint(base_ref: str | None, head_ref: str, mode: str, repo_path: str | None) -> None:
    """Run Gerrit commit-message lint & grouping summary in the terminal."""
    cfg = load_config()
    repo = _resolve_repo(cfg, repo_path)
    if not base_ref:
        rep = run_preflight(repo, cfg, release_mode=mode)
        base_ref = rep.prev_release_sha or ""
    commits = load_commits_in_range(repo, base_ref, head_ref, cfg["lint"], release_mode=mode)
    err_count = 0
    for c in commits:
        tag = "ERROR" if c.has_errors else ("WARN" if c.has_issues else "OK")
        if c.has_errors:
            err_count += 1
        click.echo(f"{c.short_sha} [{tag:5}] {c.subject}")
        for i in c.issues:
            click.echo(f"    - [{i.severity}] {i.rule}: {i.message}")
    rows = group_commits_to_release_rows(commits)
    click.echo(f"\nGrouped {len(rows)} release-note row(s) from {len(commits)} commit(s).")
    sys.exit(1 if err_count else 0)


@cli.command()
@click.option("--version", "expected_ver", default=None, help="Expected version (defaults to app_version.h)")
@click.option("--repo", "repo_path", default=None, help="Path to sysg_gp5g repository")
def verify(expected_ver: str | None, repo_path: str | None) -> None:
    """Verify existing Debug build artifacts (.bin/.hex bootloader, CRC32, AppVersionInfo_t)."""
    cfg = load_config()
    repo = _resolve_repo(cfg, repo_path)
    if not expected_ver:
        expected_ver = run_preflight(repo, cfg).version
    res = verify_release_artifacts(repo, expected_ver, cfg)
    click.echo(
        f"[OK] {res.bin_path.name} ({res.bin_size} B, CRC32=0x{res.bin_crc32:08X}) | "
        f"embedded={res.embedded_version} ({res.embedded_build_date}) | bootloader_hex=OK"
    )


if __name__ == "__main__":
    cli()
