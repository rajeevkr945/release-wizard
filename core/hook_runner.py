"""Transactional patch application/rollback and custom hook runner."""

from __future__ import annotations

import atexit
import json
import os
import signal
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable


def _git_output(repo_root: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo_root), *args],
        text=True,
        stderr=subprocess.STDOUT,
    ).strip()


class TransactionalPatchManager:
    """Applies patches safely and reverts only the patches this session applied."""

    def __init__(self, repo_root: Path, log_cb: Callable[[str], None] | None = None):
        self.repo_root = repo_root
        self.log = log_cb or (lambda _msg: None)
        # Store (patch_path, extra_git_apply_args) in application order for exact reverse.
        self.applied_patches: list[tuple[Path, list[str]]] = []
        self._atexit_registered = False

    def __enter__(self) -> "TransactionalPatchManager":
        return self

    def __exit__(self, _exc_type, _exc_val, _exc_tb) -> None:
        self.revert()

    def _try_check(self, patch_path: Path, extra_args: list[str]) -> bool:
        chk = subprocess.run(
            ["git", "-C", str(self.repo_root), "apply", "--check", *extra_args, str(patch_path)],
            capture_output=True,
            text=True,
        )
        return chk.returncode == 0

    def _is_already_applied(self, patch_path: Path, extra_args: list[str]) -> bool:
        rev = subprocess.run(
            [
                "git",
                "-C",
                str(self.repo_root),
                "apply",
                "-R",
                "--check",
                *extra_args,
                str(patch_path),
            ],
            capture_output=True,
            text=True,
        )
        return rev.returncode == 0

    def apply_patches(self, patch_entries: list[dict[str, Any]]) -> None:
        """Apply enabled patches cleanly, tolerating pre-existing IDE or user changes."""
        enabled_paths: list[Path] = []
        for entry in patch_entries:
            if not entry.get("enabled", True):
                continue
            raw_p = Path(entry["path"])
            p = raw_p if raw_p.is_absolute() else (self.repo_root / raw_p)
            if not p.is_file():
                raise FileNotFoundError(f"Configured patch file not found: {p}")
            enabled_paths.append(p)

        if not enabled_paths:
            self.log("[hooks] No pre-build patches enabled.")
            return

        if not self._atexit_registered:
            atexit.register(self.revert)
            self._atexit_registered = True

        # IDE metadata files like language.settings.xml often differ in env-hash alone.
        ide_exclude = ["--exclude=*/.settings/language.settings.xml"]

        for p in enabled_paths:
            extra_args: list[str] = []
            if self._try_check(p, []):
                extra_args = []
            elif self._is_already_applied(p, []):
                self.log(f"[hooks] Patch already applied (keeping as-is): {p.name}")
                continue
            elif self._try_check(p, ide_exclude):
                self.log(
                    f"[hooks] Skipping IDE language.settings.xml hunk in {p.name} (already modified)."
                )
                extra_args = list(ide_exclude)
            elif self._is_already_applied(p, ide_exclude):
                self.log(f"[hooks] Patch code hunks already applied (keeping as-is): {p.name}")
                continue
            else:
                res = subprocess.run(
                    ["git", "-C", str(self.repo_root), "apply", "--check", str(p)],
                    capture_output=True,
                    text=True,
                )
                self.revert()
                raise RuntimeError(
                    f"Patch check failed for {p.name}:\n{res.stderr or res.stdout}"
                )

            self.log(f"[hooks] Applying patch: {p.name}")
            res = subprocess.run(
                ["git", "-C", str(self.repo_root), "apply", *extra_args, str(p)],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                self.revert()
                raise RuntimeError(
                    f"Failed applying patch {p.name}:\n{res.stderr or res.stdout}"
                )
            self.applied_patches.append((p, extra_args))

    def revert(self) -> list[str]:
        """Reverse only the patches that this TransactionalPatchManager applied."""
        if not self.applied_patches:
            return []

        reverted: list[str] = []
        for p, extra_args in reversed(self.applied_patches):
            self.log(f"[hooks] Reverting temporary patch: {p.name}")
            res = subprocess.run(
                ["git", "-C", str(self.repo_root), "apply", "-R", *extra_args, str(p)],
                capture_output=True,
                text=True,
            )
            if res.returncode == 0:
                reverted.append(p.name)
            else:
                self.log(f"[hooks][WARN] Could not reverse {p.name}: {res.stderr or res.stdout}")

        self.applied_patches.clear()
        return reverted


def run_custom_scripts(
    scripts: list[dict[str, Any] | str],
    phase: str,
    repo_root: Path,
    context: dict[str, Any],
    log_cb: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> None:
    """Execute enabled custom pre/post build scripts with JSON context."""
    log = log_cb or (lambda _m: None)
    enabled: list[Path] = []
    for item in scripts:
        if isinstance(item, str):
            raw, is_en = item, True
        else:
            raw, is_en = item.get("path", ""), bool(item.get("enabled", True))
        if not is_en or not raw:
            continue
        p = Path(raw) if Path(raw).is_absolute() else (repo_root / raw)
        if not p.is_file():
            raise FileNotFoundError(f"Custom {phase} script not found: {p}")
        enabled.append(p)

    if not enabled:
        return

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".json", prefix=f"gp5_{phase}_", delete=False, encoding="utf-8"
    ) as tf:
        json.dump(context, tf, indent=2)
        ctx_path = tf.name

    try:
        env = os.environ.copy()
        env["GP5_RELEASE_PHASE"] = phase
        env["GP5_RELEASE_VERSION"] = str(context.get("version", ""))
        env["GP5_RELEASE_MODE"] = str(context.get("release_mode", ""))
        env["GP5_REPO_ROOT"] = str(repo_root)
        env["GP5_STAGE_DIR"] = str(context.get("stage_dir", ""))
        env["GP5_BIN_PATH"] = str(context.get("bin_path", ""))
        env["GP5_HEX_PATH"] = str(context.get("hex_path", ""))
        env["GP5_CONTEXT_JSON"] = ctx_path

        for script in enabled:
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError(f"Cancelled before custom {phase} script {script.name}")
            log(f"[hooks] Running {phase} script: {script}")
            cmd = (
                ["python3", str(script), ctx_path]
                if script.suffix == ".py"
                else ["bash", str(script), ctx_path]
            )
            proc = subprocess.Popen(
                cmd,
                cwd=str(repo_root),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                start_new_session=True,
            )
            assert proc.stdout is not None

            def _watch() -> None:
                if cancel_event is None:
                    return
                while proc.poll() is None:
                    if cancel_event.wait(0.25):
                        try:
                            os.killpg(proc.pid, signal.SIGTERM)
                        except ProcessLookupError:
                            pass
                        break

            if cancel_event is not None:
                threading.Thread(target=_watch, daemon=True).start()

            for line in proc.stdout:
                log(line.rstrip("\n"))
            rc = proc.wait()
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError(f"Custom {phase} script {script.name} cancelled.")
            if rc != 0:
                raise RuntimeError(f"Custom {phase} script {script.name} exited with {rc}")
    finally:
        Path(ctx_path).unlink(missing_ok=True)
