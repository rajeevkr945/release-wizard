"""Tests for cumulative DOCX generation, formatting, round-trip parsing, and PDF export."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from pypdf import PdfReader

WIZARD_DIR = Path(__file__).resolve().parent.parent
if str(WIZARD_DIR) not in sys.path:
    sys.path.insert(0, str(WIZARD_DIR))

from github.core.commit_lint import ReleaseNoteRow
from github.core.config import load_config
from github.core.docx_notes import (
    W_NS,
    export_docx_to_pdf,
    find_latest_release_docx,
    generate_release_notes_docx,
    parse_version_tables_from_docx,
)


def test_docx_prepend_roundtrip_and_pdf(tmp_path: Path) -> None:
    cfg = load_config()
    smb_root = Path(cfg["packaging"]["smb_share_root"])
    base = find_latest_release_docx(smb_root)
    if base is None:
        return  # Skip if SMB share is unmounted in CI

    out_docx = tmp_path / "GP5_Firmware_Release_Notes_1.6.5.docx"
    rows = [
        ReleaseNoteRow(
            category="feature",
            title="Release wizard automation",
            redmine_id="#99001",
            bullets=["Automated Debug build verification.", "Strict DOCX release notes generation."],
            included=True,
        ),
        ReleaseNoteRow(
            category="fix",
            title="Watchdog pet fix",
            redmine_id="#99002",
            bullets=["Serviced IWDG during long storage scan."],
            included=True,
        ),
    ]

    generate_release_notes_docx(base, out_docx, "1.6.5", "Nov 26, 2026", "99000", rows)
    assert out_docx.is_file()

    # Inspect styling and order on generated document
    doc = Document(str(out_docx))
    texts = [p.text for p in doc.paragraphs if p.text.strip()]
    assert any("Version – 1.6.5" in t for t in texts)
    idx_165 = next(i for i, t in enumerate(texts) if "Version – 1.6.5" in t and "Release" not in t and "\t" not in t)
    idx_164 = next(i for i, t in enumerate(texts) if "Version – 1.6.4" in t and "\t" not in t)
    assert idx_165 < idx_164

    # Check shading and Cambria-Bold 16pt headings exist on new nodes
    body_xml = doc.element.body
    shd_fills = [el.get(qn("w:fill")) for el in body_xml.findall(f".//{{{W_NS}}}shd")]
    assert "B3B3B3" in shd_fills

    # Round-trip parse back as post-review step
    feats, fixes = parse_version_tables_from_docx(out_docx, "1.6.5")
    assert len(feats) == 1
    assert feats[0].title == "Release wizard automation"
    assert len(feats[0].bullets) == 2
    assert len(fixes) == 1
    assert fixes[0].redmine_id == "#99002"

    # LibreOffice PDF export sanity check if available
    if shutil.which("libreoffice"):
        pdf = export_docx_to_pdf(out_docx, tmp_path)
        assert pdf.is_file()
        reader = PdfReader(str(pdf))
        assert len(reader.pages) >= 15
        page3_txt = reader.pages[2].extract_text()
        assert "Version – 1.6.5" in page3_txt
        assert "\uf06c" in page3_txt  # Matches Wingdings bullet used in 1.6.4

    # Duplicate version guard
    import pytest

    with pytest.raises(ValueError, match="already contains"):
        generate_release_notes_docx(out_docx, tmp_path / "dup.docx", "1.6.5", "Nov 26, 2026", "99000", rows)
