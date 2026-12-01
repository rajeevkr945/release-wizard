"""Tests for transactional patch apply/revert and custom pre/post scripts."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

WIZARD_DIR = Path(__file__).resolve().parent.parent
if str(WIZARD_DIR) not in sys.path:
    sys.path.insert(0, str(WIZARD_DIR))

from github.core.hook_runner import TransactionalPatchManager, run_custom_scripts


def _init_temp_git_repo(repo: Path) -> Path:
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True)
    f = repo / "hello.txt"
    f.write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "hello.txt"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

    # Create a patch file
    f.write_text("hello patched\n", encoding="utf-8")
    diff = subprocess.check_output(["git", "-C", str(repo), "diff"], text=True)
    patch_file = repo / "fix.patch"
    patch_file.write_text(diff, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "checkout", "--", "hello.txt"], check=True)
    return patch_file


def test_transactional_patch_reverts_even_on_exception(tmp_path: Path) -> None:
    patch_file = _init_temp_git_repo(tmp_path)
    target = tmp_path / "hello.txt"

    try:
        with TransactionalPatchManager(tmp_path) as pm:
            pm.apply_patches([{"path": str(patch_file), "enabled": True}])
            assert target.read_text(encoding="utf-8") == "hello patched\n"
            raise RuntimeError("Simulated build failure")
    except RuntimeError:
        pass

    assert target.read_text(encoding="utf-8") == "hello\n"


def test_dirty_tree_and_already_applied_patch_tolerated(tmp_path: Path) -> None:
    patch_file = _init_temp_git_repo(tmp_path)
    # Create an unrelated dirty tracked file and leave it dirty.
    other = tmp_path / "other.txt"
    other.write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "other.txt"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "other"], check=True, capture_output=True)
    other.write_text("dirty user edit\n", encoding="utf-8")

    # Apply patch ahead of time too, to simulate already-applied patch.
    subprocess.run(["git", "-C", str(tmp_path), "apply", str(patch_file)], check=True)

    with TransactionalPatchManager(tmp_path) as pm:
        pm.apply_patches([{"path": str(patch_file), "enabled": True}])
        assert (tmp_path / "hello.txt").read_text(encoding="utf-8") == "hello patched\n"

    # Existing user dirty file and pre-applied patch are left untouched.
    assert other.read_text(encoding="utf-8") == "dirty user edit\n"
    assert (tmp_path / "hello.txt").read_text(encoding="utf-8") == "hello patched\n"


def test_custom_script_execution(tmp_path: Path) -> None:
    marker = tmp_path / "out.txt"
    script = tmp_path / "custom.py"
    script.write_text(
        f"import json, sys\n"
        f"ctx = json.load(open(sys.argv[1]))\n"
        f"open({str(marker)!r}, 'w').write(ctx['version'])\n",
        encoding="utf-8",
    )
    logs: list[str] = []
    run_custom_scripts(
        [{"path": str(script), "enabled": True}],
        "post_build",
        tmp_path,
        {"version": "1.6.5", "release_mode": "release"},
        log_cb=logs.append,
    )
    assert marker.read_text(encoding="utf-8") == "1.6.5"
