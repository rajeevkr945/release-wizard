"""Debug-only STM32CubeIDE build execution and binary/HEX integrity verification."""

from __future__ import annotations

import os
import signal
import struct
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

EOF_RECORD = ":00000001FF"


@dataclass
class BuildVerificationResult:
    bin_path: Path
    hex_path: Path
    bootloader_hex_path: Path
    bin_size: int
    bin_crc32: int
    hex_meta_size: int
    hex_meta_crc32: int
    embedded_version: str
    embedded_build_date: int
    embedded_magic: int
    has_bootloader_records: bool


def crc32_stm32(data: bytes) -> int:
    """Compute STM32 HW CRC32 (poly 0x04C11DB7, init 0xFFFFFFFF, LE 32-bit words)."""
    if len(data) % 4 != 0:
        raise ValueError(f"Binary length {len(data)} is not 4-byte aligned.")
    crc = 0xFFFFFFFF
    for (word,) in struct.iter_unpack("<I", data):
        crc ^= word
        for _ in range(32):
            if crc & 0x80000000:
                crc = ((crc << 1) ^ 0x04C11DB7) & 0xFFFFFFFF
            else:
                crc = (crc << 1) & 0xFFFFFFFF
    return crc


def parse_hex_metadata_at(hex_path: Path, address: int) -> tuple[int, int] | None:
    """Read fw_info_t (uint32 app_size, uint32 app_crc32) at `address` from Intel HEX."""
    hi16 = (address >> 16) & 0xFFFF
    lo16 = address & 0xFFFF
    current_hi = None
    mem: dict[int, int] = {}

    for raw in hex_path.read_text(encoding="ascii").splitlines():
        line = raw.strip()
        if not line.startswith(":") or len(line) < 11:
            continue
        rec = bytes.fromhex(line[1:])
        length = rec[0]
        offset = (rec[1] << 8) | rec[2]
        rtype = rec[3]
        payload = rec[4 : 4 + length]
        if rtype == 0x04 and length == 2:
            current_hi = (payload[0] << 8) | payload[1]
        elif rtype == 0x00 and current_hi == hi16:
            for i, b in enumerate(payload):
                mem[offset + i] = b
        elif rtype == 0x01:
            break

    raw8 = bytes(mem.get(lo16 + i, -1) if (lo16 + i) in mem else 0 for i in range(8))
    if not all((lo16 + i) in mem for i in range(8)):
        return None
    return struct.unpack("<II", raw8)


def read_embedded_app_version(
    bin_path: Path, app_start_addr: int = 0x08010200, app_version_addr: int = 0x08010500
) -> tuple[int, int, int, int, int, str]:
    """Unpack AppVersionInfo_t from compiled .bin at fixed offset."""
    offset = app_version_addr - app_start_addr
    data = bin_path.read_bytes()
    if len(data) < offset + 28:
        raise ValueError(f"{bin_path} too small ({len(data)} bytes) for AppVersionInfo_t")
    magic, maj, min_, pat, _res, bdate, vraw = struct.unpack_from("<IBBBBI16s", data, offset)
    vstr = vraw.split(b"\x00", 1)[0].decode("ascii", errors="replace")
    return magic, maj, min_, pat, bdate, vstr


def run_debug_build(
    repo_root: Path,
    cubeide_path: str,
    cfg: dict[str, Any],
    log_cb: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> None:
    """Execute build_production.sh (Debug configuration only) streaming output."""
    log = log_cb or (lambda _m: None)
    build_cfg = cfg.get("build", {})
    build_script = repo_root / build_cfg.get("build_script", "build_production.sh")
    if not build_script.is_file():
        raise FileNotFoundError(f"Build script not found: {build_script}")

    env = os.environ.copy()
    if cubeide_path:
        env["STM32CUBEIDE"] = cubeide_path

    cmd = ["bash", str(build_script)]
    if cubeide_path:
        cmd.append(cubeide_path)

    log(f"[build] Running: {' '.join(cmd)}")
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

    def _watch_cancel() -> None:
        if cancel_event is None:
            return
        while proc.poll() is None:
            if cancel_event.wait(0.25):
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                break

    watcher = threading.Thread(target=_watch_cancel, daemon=True)
    if cancel_event is not None:
        watcher.start()

    for line in proc.stdout:
        log(line.rstrip("\n"))
    rc = proc.wait()
    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("Build cancelled by user.")
    if rc != 0:
        raise RuntimeError(f"Production Debug build failed with exit code {rc}")


def verify_release_artifacts(
    repo_root: Path,
    expected_version: str,
    cfg: dict[str, Any],
) -> BuildVerificationResult:
    """Verify bootloader merge, CRC32 metadata, freshness, and AppVersionInfo_t."""
    build_cfg = cfg.get("build", {})
    config_name = build_cfg.get("configuration", "Debug")
    if config_name != "Debug":
        raise ValueError(f"Only Debug configuration is supported, got {config_name!r}")

    bl_dir = repo_root / "GP5_Bootloader" / config_name
    app_dir = repo_root / "GP5_Firmware" / config_name

    bl_hex = bl_dir / "GP5_Bootloader.hex"
    app_elf = app_dir / "GP5_Firmware.elf"
    app_hex = app_dir / "GP5_Firmware.hex"
    app_bin = app_dir / "GP5_Firmware.bin"

    for f in (bl_hex, app_elf, app_hex, app_bin):
        if not f.is_file():
            raise FileNotFoundError(f"Expected build artifact missing: {f}")

    elf_mtime = app_elf.stat().st_mtime
    for f in (app_hex, app_bin):
        if f.stat().st_mtime + 1.0 < elf_mtime:
            raise RuntimeError(f"Artifact {f.name} is older than {app_elf.name}; rebuild needed.")

    hex_text = app_hex.read_text(encoding="ascii", errors="replace")
    has_bl = any(line.startswith(":020000040800") for line in hex_text.splitlines())
    if not has_bl:
        raise RuntimeError(f"{app_hex} does not contain bootloader records (0x0800xxxx).")

    meta_addr = int(str(build_cfg.get("metadata_addr", "0x08010000")), 16)
    app_start = int(str(build_cfg.get("app_start_addr", "0x08010200")), 16)
    ver_addr = int(str(build_cfg.get("app_version_addr", "0x08010500")), 16)
    exp_magic = int(str(build_cfg.get("app_version_magic", "0x47503547")), 16)

    bin_bytes = app_bin.read_bytes()
    bin_size = len(bin_bytes)
    bin_crc = crc32_stm32(bin_bytes)

    meta = parse_hex_metadata_at(app_hex, meta_addr)
    if meta is None:
        raise RuntimeError(f"No fw_info_t metadata record found at 0x{meta_addr:08X} in {app_hex}")
    meta_size, meta_crc = meta
    if meta_size != bin_size or meta_crc != bin_crc:
        raise RuntimeError(
            f"Metadata mismatch @ 0x{meta_addr:08X}: hex has (size={meta_size}, crc=0x{meta_crc:08X}), "
            f"actual .bin is (size={bin_size}, crc=0x{bin_crc:08X})"
        )

    magic, _maj, _min, _pat, bdate, vstr = read_embedded_app_version(
        app_bin, app_start, ver_addr
    )
    if magic != exp_magic:
        raise RuntimeError(
            f"Invalid AppVersionInfo_t magic 0x{magic:08X} @ 0x{ver_addr:08X} (expected 0x{exp_magic:08X})"
        )
    if vstr != expected_version:
        raise RuntimeError(
            f"Embedded version {vstr!r} in {app_bin.name} does not match expected {expected_version!r}"
        )

    return BuildVerificationResult(
        bin_path=app_bin,
        hex_path=app_hex,
        bootloader_hex_path=bl_hex,
        bin_size=bin_size,
        bin_crc32=bin_crc,
        hex_meta_size=meta_size,
        hex_meta_crc32=meta_crc,
        embedded_version=vstr,
        embedded_build_date=bdate,
        embedded_magic=magic,
        has_bootloader_records=has_bl,
    )
