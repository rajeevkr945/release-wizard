"""Preflight inspection: git cleanliness, firmware version, guardrails, and SMB mount."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class PreflightReport:
    repo_root: Path
    branch: str
    head_sha: str
    head_subject: str
    version: str
    major: int
    minor: int
    patch: int
    config_version: int | None
    release_redmine_id: str | None
    prev_release_sha: str | None
    prev_release_subject: str | None
    tracked_dirty_files: list[str] = field(default_factory=list)
    forbidden_macros_found: list[str] = field(default_factory=list)
    smb_accessible: bool = False
    cubeide_path: str = ""
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _run_git(repo_root: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo_root), *args],
        text=True,
        stderr=subprocess.STDOUT,
    ).strip()


def parse_app_version(header_path: Path) -> tuple[int, int, int, str]:
    """Read APP_VERSION_{MAJOR,MINOR,PATCH,STRING} from app_version.h."""
    text = header_path.read_text(encoding="utf-8", errors="replace")
    maj = re.search(r"#define\s+APP_VERSION_MAJOR\s+(\d+)", text)
    min_ = re.search(r"#define\s+APP_VERSION_MINOR\s+(\d+)", text)
    pat = re.search(r"#define\s+APP_VERSION_PATCH\s+(\d+)", text)
    ver_s = re.search(r'#define\s+APP_VERSION_STRING\s+"([^"]+)"', text)
    if not (maj and min_ and pat and ver_s):
        raise ValueError(f"Could not parse version macros in {header_path}")
    return int(maj.group(1)), int(min_.group(1)), int(pat.group(1)), ver_s.group(1)


def parse_config_version(header_path: Path) -> int | None:
    """Read CONFIG_VERSION from configuration.h."""
    if not header_path.is_file():
        return None
    text = header_path.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"#define\s+CONFIG_VERSION\s+(\d+)", text)
    return int(m.group(1)) if m else None


def find_forbidden_macros(app_config_path: Path, macros: list[str]) -> list[str]:
    """Detect active #define lines for forbidden production macros."""
    if not app_config_path.is_file() or not macros:
        return []
    found: list[str] = []
    # Strip /* ... */ block comments before scanning #define lines.
    raw = app_config_path.read_text(encoding="utf-8", errors="replace")
    no_block = re.sub(r"/\*.*?\*/", "", raw, flags=re.DOTALL)
    for line in no_block.splitlines():
        code = line.split("//", 1)[0].strip()
        for macro in macros:
            if re.match(rf"^#define\s+{re.escape(macro)}\b", code):
                found.append(macro)
    return sorted(set(found))


def resolve_cubeide(configured: str = "") -> str:
    """Resolve STM32CubeIDE binary from config, env, or /opt/st/ (preferring tested 1.19.x)."""
    if configured and os.path.isfile(configured) and os.access(configured, os.X_OK):
        return configured
    env = os.environ.get("STM32CUBEIDE", "")
    if env and os.path.isfile(env) and os.access(env, os.X_OK):
        return env
    opt_st = Path("/opt/st")
    if opt_st.is_dir():
        candidates = sorted(opt_st.glob("stm32cubeide_*/stm32cubeide"))
        # GP5_Bootloader compiles cleanly under CubeIDE 1.19.x (GCC 13); 2.1.x GCC 14 rejects
        # pre-existing implicit declarations in GP5_Bootloader unless patched further.
        preferred = [c for c in candidates if "1.19" in c.parent.name]
        for c in [*reversed(preferred), *reversed(candidates)]:
            if c.is_file() and os.access(c, os.X_OK):
                return str(c)
    return ""


def detect_release_commits(repo_root: Path) -> tuple[str | None, str | None, str | None]:
    """Return (release_redmine_id_from_HEAD, prev_release_sha, prev_release_subject)."""
    head_subj = _run_git(repo_root, "log", "-1", "--format=%s", "HEAD")
    rel_redmine = None
    if "[Release]" in head_subj:
        m = re.search(r"Refs\s+#(\d+)", head_subj)
        if m:
            rel_redmine = m.group(1)

    log_lines = _run_git(
        repo_root, "log", "-n", "100", "--format=%H\t%s", "HEAD~1"
    ).splitlines()
    for line in log_lines:
        sha, _, subj = line.partition("\t")
        if subj.lstrip().startswith("[Release]"):
            return rel_redmine, sha, subj
    return rel_redmine, None, None


def run_preflight(
    repo_root: Path,
    cfg: dict[str, Any],
    release_mode: str = "release",
    smb_share_override: str | None = None,
) -> PreflightReport:
    """Inspect repo state, version headers, production macros, and tools."""
    branch = _run_git(repo_root, "symbolic-ref", "--short", "HEAD")
    head_sha = _run_git(repo_root, "rev-parse", "--short", "HEAD")
    head_subject = _run_git(repo_root, "log", "-1", "--format=%s", "HEAD")

    maj, min_, pat, ver_str = parse_app_version(
        repo_root / "GP5_Firmware/App/Inc/app_version.h"
    )
    cfg_ver = parse_config_version(
        repo_root / "GP5_Firmware/App/Config/Inc/configuration.h"
    )
    rel_redmine, prev_sha, prev_subj = detect_release_commits(repo_root)

    # Check tracked modified/staged files, ignoring Eclipse auto-generated language.settings.xml.
    porcelain = _run_git(repo_root, "status", "--porcelain", "-uno")
    dirty = [
        l[3:]
        for l in porcelain.splitlines()
        if l.strip() and not l[3:].strip().endswith("language.settings.xml")
    ]

    forbidden = find_forbidden_macros(
        repo_root / "GP5_Firmware/App/Inc/app_config.h",
        cfg.get("build", {}).get("forbidden_macros", []),
    )

    smb_path = Path(
        smb_share_override or cfg.get("packaging", {}).get("smb_share_root", "")
    )
    smb_ok = smb_path.is_dir() and os.access(smb_path, os.R_OK | os.W_OK)

    cubeide = resolve_cubeide(cfg.get("build", {}).get("cubeide_path", ""))

    warnings: list[str] = []
    errors: list[str] = []

    if dirty:
        warnings.append(
            f"Tracked git tree has uncommitted changes ({len(dirty)} file(s)); "
            "existing edits will be preserved while temporary patches are reverted."
        )

    if release_mode == "release":
        if forbidden:
            errors.append(
                f"Forbidden debug/test macro(s) defined in app_config.h: {', '.join(forbidden)}"
            )
        if not head_subject.lstrip().startswith("[Release]"):
            warnings.append(
                "HEAD commit is not a [Release] commit (you can still choose the base ref manually)."
            )
    else:
        if forbidden:
            warnings.append(
                f"Note: debug/test macro(s) enabled in app_config.h: {', '.join(forbidden)}"
            )

    if not cubeide:
        errors.append("STM32CubeIDE binary not found (check build.cubeide_path or /opt/st/).")

    if not smb_ok:
        warnings.append(
            f"SMB share path not writable/mounted at '{smb_path}' — you can edit path in UI or stage locally."
        )

    return PreflightReport(
        repo_root=repo_root,
        branch=branch,
        head_sha=head_sha,
        head_subject=head_subject,
        version=ver_str,
        major=maj,
        minor=min_,
        patch=pat,
        config_version=cfg_ver,
        release_redmine_id=rel_redmine,
        prev_release_sha=prev_sha,
        prev_release_subject=prev_subj,
        tracked_dirty_files=dirty,
        forbidden_macros_found=forbidden,
        smb_accessible=smb_ok,
        cubeide_path=cubeide,
        warnings=warnings,
        errors=errors,
    )
