"""Configuration persistence and per-release state checkpointing."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

import yaml

WIZARD_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = WIZARD_DIR / "config.yaml"
STATE_DIR = WIZARD_DIR / ".release_state"

DEFAULT_CONFIG: dict[str, Any] = {
    "build": {
        "repo_root": "",
        "cubeide_path": "",
        "configuration": "Debug",
        "build_script": "build_production.sh",
        "postbuild_script": "gp5_postbuild.sh",
        "bootloader_addr": "0x08000000",
        "metadata_addr": "0x08010000",
        "app_start_addr": "0x08010200",
        "app_version_addr": "0x08010500",
        "app_version_magic": "0x47503547",
        "forbidden_macros": ["CONFIG_YMODEM_TRANSFER"],
    },
    "hooks": {
        "pre_build_patches": [],
        "pre_build_scripts": [],
        "post_build_scripts": [],
        "auto_revert_patches": True,
    },
    "lint": {
        "max_subject_length": 72,
        "max_body_line_length": 72,
        "require_change_id": True,
        "require_refs": True,
        "allow_tbd_in_test_release": True,
        "allowed_types": ["Development", "BugFix", "Release"],
    },
    "packaging": {
        "variant_suffix": "BGA",
        "smb_share_root": "/run/user/1000/gvfs/smb-share:server=192.168.5.230,share=gp5_server/Firmwares",
        "smb_uri": "smb://192.168.5.230/gp5_server/Firmwares",
        "customer_folder_pattern": "GP5_Firmware_{ver_underscore}",
        "test_folder_pattern": "GP5_Firmware_{ver_underscore}_{variant}",
        "local_staging_root": "staging",
    },
    "release_notes": {
        "base_docx_override": "",
        "libreoffice_bin": "libreoffice",
        "open_command": "xdg-open",
    },
    "mail": {
        "recipient": "Michael",
        "gitlab_package_link": "GP5_Firmware_{ver_underscore}",
        "gitlab_source_link": "iCU-GP5-Firmware",
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], val)
        else:
            merged[key] = copy.deepcopy(val)
    return merged


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    """Load wizard configuration merged with schema defaults."""
    path = config_path or DEFAULT_CONFIG_PATH
    if not path.is_file():
        return copy.deepcopy(DEFAULT_CONFIG)
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return _deep_merge(DEFAULT_CONFIG, raw)


def save_config(cfg: dict[str, Any], config_path: Path | None = None) -> Path:
    """Persist wizard configuration to YAML."""
    path = config_path or DEFAULT_CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(cfg, sort_keys=False, default_flow_style=False),
        encoding="utf-8",
    )
    return path


def is_valid_repo_root(path: Path) -> bool:
    """Return True if path looks like a sysg_gp5g checkout."""
    return path.is_dir() and (path / "GP5_Firmware").is_dir() and (path / ".git").exists()


def find_repo_root(configured: str = "", start: Path | None = None) -> Path:
    """Resolve repository root from explicit config/env, or auto-discover from cwd/siblings."""
    if configured:
        cand = Path(configured).expanduser().resolve()
        if is_valid_repo_root(cand):
            return cand
        raise FileNotFoundError(
            f"Configured repository path is not a valid sysg_gp5g checkout: {cand}"
        )

    env_repo = os.environ.get("GP5_REPO_ROOT", "").strip()
    if env_repo:
        cand = Path(env_repo).expanduser().resolve()
        if is_valid_repo_root(cand):
            return cand
        raise FileNotFoundError(
            f"GP5_REPO_ROOT is not a valid sysg_gp5g checkout: {cand}"
        )

    cwd = Path.cwd().resolve()
    bases = [start.resolve()] if start else [cwd, WIZARD_DIR.resolve()]
    candidates: list[Path] = []
    for b in bases:
        candidates.extend([b, *b.parents])
        candidates.append(b / "sysg_gp5g")
        if b.parent.is_dir():
            candidates.append(b.parent / "sysg_gp5g")

    # Also scan immediate sibling directories next to WIZARD_DIR.
    if WIZARD_DIR.parent.is_dir():
        for child in sorted(WIZARD_DIR.parent.iterdir()):
            if child.is_dir():
                candidates.append(child)

    seen: set[Path] = set()
    for cand in candidates:
        try:
            res = cand.resolve()
        except OSError:
            continue
        if res in seen:
            continue
        seen.add(res)
        if is_valid_repo_root(res):
            return res
    raise FileNotFoundError(
        "Could not locate sysg_gp5g repository root (set build.repo_root or GP5_REPO_ROOT)."
    )


def resolve_staging_root(cfg: dict[str, Any]) -> Path:
    """Resolve staging directory (relative paths anchor inside WIZARD_DIR)."""
    raw = str(cfg.get("packaging", {}).get("local_staging_root", "")).strip() or "staging"
    if raw.startswith("tools/release_wizard/"):
        raw = raw[len("tools/release_wizard/") :] or "staging"
    p = Path(raw).expanduser()
    return p if p.is_absolute() else (WIZARD_DIR / p)


def state_file_for(version: str, state_dir: Path | None = None) -> Path:
    safe_ver = version.replace("/", "_").strip() or "unknown"
    return (state_dir or STATE_DIR) / f"release_{safe_ver}.json"


def save_state(version: str, data: dict[str, Any], state_dir: Path | None = None) -> Path:
    """Write checkpoint JSON for pause/resume across DOCX review."""
    path = state_file_for(version, state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


def load_state(version: str, state_dir: Path | None = None) -> dict[str, Any] | None:
    """Load checkpoint JSON for a version if present."""
    path = state_file_for(version, state_dir)
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def list_saved_states(state_dir: Path | None = None) -> list[dict[str, Any]]:
    """List saved checkpoint summaries sorted newest first."""
    sdir = state_dir or STATE_DIR
    if not sdir.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    for p in sorted(sdir.glob("release_*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            data["_state_path"] = str(p)
            entries.append(data)
        except Exception:
            continue
    return entries
