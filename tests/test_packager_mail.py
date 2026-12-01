"""Tests for clean ZIP packaging (filtering .~* lock files) and Release Mail output."""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

WIZARD_DIR = Path(__file__).resolve().parent.parent
if str(WIZARD_DIR) not in sys.path:
    sys.path.insert(0, str(WIZARD_DIR))

from github.core.commit_lint import ReleaseNoteRow
from github.core.config import load_config
from github.core.mail_gen import render_release_mail
from github.core.packager import publish_to_smb, stage_bga_binaries


def test_packager_filters_lock_files_and_publishes(tmp_path: Path) -> None:
    cfg = load_config()
    cfg["packaging"]["local_staging_root"] = str(tmp_path / "staging")
    fake_bin = tmp_path / "GP5_Firmware.bin"
    fake_hex = tmp_path / "GP5_Firmware.hex"
    fake_bin.write_bytes(b"\x01\x02\x03\x04")
    fake_hex.write_text(":00000001FF\n", encoding="utf-8")

    staged = stage_bga_binaries(fake_bin, fake_hex, "1.6.5", cfg, tmp_path)
    assert staged.bga_zip_path.name == "GP5_Firmware_1_6_5_BGA.zip"

    # Drop a stray WPS lock file inside stage to confirm outer zip skips it.
    (staged.stage_root / ".~lock.docx").write_text("lock", encoding="utf-8")
    docx_f = staged.stage_root / "GP5_Firmware_Release_Notes_1.6.5.docx"
    pdf_f = staged.stage_root / "GP5_Firmware_Release_Notes_1.6.5.pdf"
    docx_f.write_bytes(b"docx")
    pdf_f.write_bytes(b"pdf")

    smb_mock = tmp_path / "smb"
    smb_mock.mkdir()
    res = publish_to_smb(staged, "1.6.5", "release", smb_mock, docx_path=docx_f, pdf_path=pdf_f, cfg=cfg)
    outer_zip = Path(res["outer_zip"])
    assert outer_zip.is_file()
    with zipfile.ZipFile(outer_zip) as zf:
        names = zf.namelist()
        assert "GP5_Firmware_1_6_5/" in names
        assert not any(".~" in n for n in names)
        assert any(n.endswith("GP5_Firmware_1_6_5_BGA.zip") for n in names)
        assert any(n.endswith("GP5_Firmware_Release_Notes_1.6.5.pdf") for n in names)


def test_release_mail_format() -> None:
    mail = render_release_mail(
        version="1.6.5",
        recipient="Michael",
        gitlab_package_link="https://gitlab.local/gp5/GP5_Firmware_1_6_5",
        gitlab_source_link="https://gitlab.local/gp5/iCU-GP5-Firmware",
        variant="BGA",
        features=[ReleaseNoteRow("feature", "Modem upload boost", "#96976", ["UART at 2 Mbaud"])],
        fixes=[ReleaseNoteRow("fix", "SMS framing fixed", "#96378", ["Skip 0x0D delimiter check"])],
    )
    assert "Hello Michael," in mail
    assert "GP5 Firmware version 1.6.5 has been uploaded to GitLab under: https://gitlab.local/gp5/GP5_Firmware_1_6_5" in mail
    assert "GP5_Firmware_1_6_5_BGA.zip (with GP5_Firmware_1_6_5_BGA.hex and GP5_Firmware_1_6_5_BGA.bin)" in mail
    assert "Modem upload boost: UART at 2 Mbaud." in mail
    assert "SMS framing fixed: Skip 0x0D delimiter check." in mail
    assert "The source code will be committed to GitLab under: https://gitlab.local/gp5/iCU-GP5-Firmware" in mail
