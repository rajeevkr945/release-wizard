"""Packaging, lock-file-safe zipping, SHA-256 manifests, and SMB upload."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import resolve_staging_root


@dataclass
class StagedPackage:
    stage_root: Path
    bga_dir_name: str
    bga_zip_path: Path
    staged_bin_path: Path
    staged_hex_path: Path
    checksum_file: Path


def _is_ignored_artifact(path: Path) -> bool:
    name = path.name
    return name.startswith(".~") or name.startswith("~$") or name == ".DS_Store"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def zip_directory_clean(src_dir: Path, dest_zip: Path, root_folder_name: str | None = None) -> Path:
    """Create zip containing src_dir tree while excluding lock/temp files."""
    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    top_name = root_folder_name or src_dir.name
    with zipfile.ZipFile(dest_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(top_name.rstrip("/") + "/", "")
        for item in sorted(src_dir.rglob("*")):
            if _is_ignored_artifact(item):
                continue
            rel = item.relative_to(src_dir)
            arcname = str(Path(top_name) / rel)
            if item.is_dir():
                zf.writestr(arcname.rstrip("/") + "/", "")
            elif item.is_file():
                zf.write(item, arcname=arcname)
    return dest_zip


def stage_bga_binaries(
    bin_path: Path,
    hex_path: Path,
    version: str,
    cfg: dict[str, Any],
    repo_root: Path,
) -> StagedPackage:
    """Stage renamed versioned .bin/.hex into GP5_Firmware_<ver>_<variant>.zip."""
    pkg_cfg = cfg.get("packaging", {})
    variant = pkg_cfg.get("variant_suffix", "BGA").strip() or "BGA"
    ver_under = version.replace(".", "_")

    staging_base = resolve_staging_root(cfg)

    release_stage = staging_base / f"GP5_Firmware_{ver_under}"
    release_stage.mkdir(parents=True, exist_ok=True)

    bga_name = f"GP5_Firmware_{ver_under}_{variant}"
    bga_dir = release_stage / bga_name
    if bga_dir.exists():
        shutil.rmtree(bga_dir)
    bga_dir.mkdir(parents=True)

    staged_bin = bga_dir / f"{bga_name}.bin"
    staged_hex = bga_dir / f"{bga_name}.hex"
    shutil.copy2(bin_path, staged_bin)
    shutil.copy2(hex_path, staged_hex)

    bga_zip = release_stage / f"{bga_name}.zip"
    zip_directory_clean(bga_dir, bga_zip, root_folder_name=bga_name)

    csum_file = release_stage / "CHECKSUMS.sha256"
    lines = [
        f"{sha256_file(staged_bin)}  {bga_name}/{staged_bin.name}",
        f"{sha256_file(staged_hex)}  {bga_name}/{staged_hex.name}",
        f"{sha256_file(bga_zip)}  {bga_zip.name}",
    ]
    csum_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    return StagedPackage(
        stage_root=release_stage,
        bga_dir_name=bga_name,
        bga_zip_path=bga_zip,
        staged_bin_path=staged_bin,
        staged_hex_path=staged_hex,
        checksum_file=csum_file,
    )


def _copy_to_dest(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copyfile(src, dst)
    except OSError:
        # Fallback to gio copy if GVFS FUSE rejects direct metadata/copy.
        gio = shutil.which("gio")
        if not gio:
            raise
        subprocess.run([gio, "copy", str(src), str(dst)], check=True)
    if not dst.is_file() or dst.stat().st_size != src.stat().st_size:
        raise IOError(
            f"Upload size verification failed for {dst} "
            f"(expected {src.stat().st_size} B)"
        )


def publish_to_smb(
    staged: StagedPackage,
    version: str,
    release_mode: str,
    smb_root: Path,
    docx_path: Path | None = None,
    pdf_path: Path | None = None,
    folder_pattern_override: str | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Assemble final release payload and copy atomically to SMB share."""
    pkg_cfg = (cfg or {}).get("packaging", {})
    variant = pkg_cfg.get("variant_suffix", "BGA").strip() or "BGA"
    ver_under = version.replace(".", "_")

    if not smb_root.is_dir():
        raise FileNotFoundError(
            f"SMB share directory is not mounted/accessible: {smb_root}"
        )

    if release_mode == "test":
        pattern = folder_pattern_override or pkg_cfg.get(
            "test_folder_pattern", "GP5_Firmware_{ver_underscore}_{variant}"
        )
        folder_name = pattern.format(
            version=version, ver_underscore=ver_under, variant=variant
        )
        target_dir = smb_root / folder_name
        target_dir.mkdir(parents=True, exist_ok=True)

        dest_zip = target_dir / staged.bga_zip_path.name
        _copy_to_dest(staged.bga_zip_path, dest_zip)
        return {
            "smb_folder": str(target_dir),
            "bga_zip": str(dest_zip),
        }

    # Customer release: assemble clean payload folder, zip outer archive, copy both.
    pattern = folder_pattern_override or pkg_cfg.get(
        "customer_folder_pattern", "GP5_Firmware_{ver_underscore}"
    )
    folder_name = pattern.format(
        version=version, ver_underscore=ver_under, variant=variant
    )

    payload_dir = staged.stage_root / "_smb_payload"
    if payload_dir.exists():
        shutil.rmtree(payload_dir)
    payload_dir.mkdir(parents=True)

    shutil.copy2(staged.bga_zip_path, payload_dir / staged.bga_zip_path.name)
    if docx_path and docx_path.is_file():
        shutil.copy2(docx_path, payload_dir / docx_path.name)
    if pdf_path and pdf_path.is_file():
        shutil.copy2(pdf_path, payload_dir / pdf_path.name)

    outer_zip = staged.stage_root / f"{folder_name}.zip"
    zip_directory_clean(payload_dir, outer_zip, root_folder_name=folder_name)

    target_dir = smb_root / folder_name
    target_dir.mkdir(parents=True, exist_ok=True)
    uploaded: dict[str, str] = {"smb_folder": str(target_dir)}
    for f in sorted(payload_dir.iterdir()):
        if f.is_file() and not _is_ignored_artifact(f):
            dest = target_dir / f.name
            _copy_to_dest(f, dest)
            uploaded[f.name] = str(dest)

    outer_dest = smb_root / outer_zip.name
    _copy_to_dest(outer_zip, outer_dest)
    uploaded["outer_zip"] = str(outer_dest)
    return uploaded
