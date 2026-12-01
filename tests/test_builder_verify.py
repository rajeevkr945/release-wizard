"""Tests for binary/HEX verification and CRC32 checks."""

from __future__ import annotations

import struct
import sys
from pathlib import Path

import pytest

WIZARD_DIR = Path(__file__).resolve().parent.parent
if str(WIZARD_DIR) not in sys.path:
    sys.path.insert(0, str(WIZARD_DIR))

from github.core.builder import crc32_stm32, verify_release_artifacts
from github.core.config import find_repo_root, load_config


def _hex_rec(rtype: int, offset: int, payload: bytes) -> str:
    body = bytes([len(payload), (offset >> 8) & 0xFF, offset & 0xFF, rtype]) + payload
    chk = (-sum(body)) & 0xFF
    return ":" + (body + bytes([chk])).hex().upper()


def test_crc32_known_word() -> None:
    assert crc32_stm32(b"\x00\x00\x00\x00") == 0xC704DD7B


def test_verify_synthetic_artifacts_and_mismatch_detection(tmp_path: Path) -> None:
    cfg = load_config()
    bl_dir = tmp_path / "GP5_Bootloader/Debug"
    app_dir = tmp_path / "GP5_Firmware/Debug"
    bl_dir.mkdir(parents=True)
    app_dir.mkdir(parents=True)

    (bl_dir / "GP5_Bootloader.hex").write_text(":020000040800F2\n:00000001FF\n", encoding="ascii")
    (app_dir / "GP5_Firmware.elf").write_bytes(b"ELF")

    # Build synthetic 1024-byte app binary with AppVersionInfo_t at +0x300
    buf = bytearray(b"\x00" * 1024)
    struct.pack_into("<IBBBBI16s", buf, 0x300, 0x47503547, 1, 6, 5, 0, 20261126, b"1.6.5\x00")
    bin_path = app_dir / "GP5_Firmware.bin"
    bin_path.write_bytes(bytes(buf))

    crc = crc32_stm32(bytes(buf))
    hex_path = app_dir / "GP5_Firmware.hex"
    hex_lines = [
        _hex_rec(0x04, 0, struct.pack(">H", 0x0800)),
        _hex_rec(0x00, 0x0000, b"\x01\x02\x03\x04"),
        _hex_rec(0x04, 0, struct.pack(">H", 0x0801)),
        _hex_rec(0x00, 0x0000, struct.pack("<II", len(buf), crc)),
        ":00000001FF",
    ]
    hex_path.write_text("\n".join(hex_lines) + "\n", encoding="ascii")

    res = verify_release_artifacts(tmp_path, "1.6.5", cfg)
    assert res.bin_size == 1024
    assert res.embedded_version == "1.6.5"

    with pytest.raises(RuntimeError, match="does not match expected"):
        verify_release_artifacts(tmp_path, "1.6.4", cfg)


def test_verify_existing_debug_build() -> None:
    cfg = load_config()
    repo = find_repo_root(cfg["build"].get("repo_root", ""))
    required = [
        repo / "GP5_Bootloader/Debug/GP5_Bootloader.hex",
        repo / "GP5_Firmware/Debug/GP5_Firmware.elf",
        repo / "GP5_Firmware/Debug/GP5_Firmware.hex",
        repo / "GP5_Firmware/Debug/GP5_Firmware.bin",
    ]
    if not all(p.is_file() for p in required):
        return
    res = verify_release_artifacts(repo, "1.6.4", cfg)
    assert res.has_bootloader_records
    assert res.bin_size == res.hex_meta_size
    assert res.bin_crc32 == res.hex_meta_crc32
    assert res.embedded_version == "1.6.4"
    assert res.embedded_magic == 0x47503547
