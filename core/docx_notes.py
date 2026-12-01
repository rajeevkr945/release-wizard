"""Cumulative Release Notes DOCX builder, reviewer parser, and LibreOffice PDF exporter."""

from __future__ import annotations

import copy
import re
import shutil
import subprocess
from pathlib import Path
from typing import Iterable

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from .commit_lint import ReleaseNoteRow

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
XML_NS = "http://www.w3.org/XML/1998/namespace"


def _semver_key(ver: str) -> tuple[int, ...]:
    nums = [int(n) for n in re.findall(r"\d+", ver)]
    return tuple(nums)


def find_latest_release_docx(smb_root: Path, exclude_version: str = "") -> Path | None:
    """Locate the highest-version GP5_Firmware_Release_Notes_*.docx on the SMB share."""
    if not smb_root.is_dir():
        return None
    candidates: list[tuple[tuple[int, ...], Path]] = []
    for p in smb_root.glob("GP5_Firmware_*/GP5_Firmware_Release_Notes_*.docx"):
        if p.name.startswith(".~"):
            continue
        m = re.search(r"GP5_Firmware_Release_Notes_([0-9.]+)\.docx$", p.name)
        if m:
            ver = m.group(1)
            if exclude_version and ver == exclude_version:
                continue
            candidates.append((_semver_key(ver), p))
    if not candidates:
        if exclude_version:
            return find_latest_release_docx(smb_root, exclude_version="")
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _make_el(tag: str, **attrs: str) -> OxmlElement:
    el = OxmlElement(tag)
    for k, v in attrs.items():
        el.set(qn(k), v)
    return el


def _set_run_font(
    rPr: OxmlElement,
    ascii_font: str = "Arial",
    sz_half_pt: str | None = None,
    bold: bool = False,
    italic: bool | None = None,
    color_hex: str | None = None,
    cs_font: str | None = None,
) -> None:
    rFonts = _make_el(
        "w:rFonts",
        **{
            "w:ascii": ascii_font,
            "w:hAnsi": ascii_font,
            "w:cs": cs_font or ascii_font,
        },
    )
    rPr.append(rFonts)
    if bold:
        rPr.append(_make_el("w:b"))
        rPr.append(_make_el("w:bCs"))
    if italic is False:
        rPr.append(_make_el("w:i", **{"w:val": "0"}))
        rPr.append(_make_el("w:iCs", **{"w:val": "0"}))
    if color_hex:
        rPr.append(_make_el("w:color", **{"w:val": color_hex}))
    if sz_half_pt:
        rPr.append(_make_el("w:sz", **{"w:val": sz_half_pt}))
        rPr.append(_make_el("w:szCs", **{"w:val": sz_half_pt}))
    rPr.append(_make_el("w:lang", **{"w:val": "en-US"}))


def _make_text_run(
    text: str,
    ascii_font: str = "Arial",
    sz_half_pt: str | None = None,
    bold: bool = False,
    italic: bool | None = None,
    color_hex: str | None = None,
    cs_font: str | None = None,
) -> OxmlElement:
    r = _make_el("w:r")
    rPr = _make_el("w:rPr")
    _set_run_font(
        rPr,
        ascii_font=ascii_font,
        sz_half_pt=sz_half_pt,
        bold=bold,
        italic=italic,
        color_hex=color_hex,
        cs_font=cs_font,
    )
    r.append(rPr)
    t = _make_el("w:t")
    if text.startswith(" ") or text.endswith(" "):
        t.set(f"{{{XML_NS}}}space", "preserve")
    t.text = text
    r.append(t)
    return r


def _next_bookmark_id(body: OxmlElement) -> int:
    max_id = 100
    for bm in body.findall(f".//{{{W_NS}}}bookmarkStart"):
        raw = bm.get(qn("w:id"))
        if raw and raw.isdigit():
            max_id = max(max_id, int(raw))
    return max_id + 1


def _detect_bullet_num_id(doc: Document) -> str | None:
    """Find a Wingdings bullet numId (preferring \\uf06c) from word/numbering.xml if present."""
    try:
        num_part = doc.part.numbering_part
    except Exception:
        return None
    if num_part is None:
        return None
    num_root = num_part.numbering_definitions._numbering
    preferred_abs: set[str] = set()
    fallback_abs: set[str] = set()
    for anum in num_root.findall(f"{{{W_NS}}}abstractNum"):
        lvl0 = anum.find(f"{{{W_NS}}}lvl[@{{{W_NS}}}ilvl='0']")
        if lvl0 is None:
            continue
        nf = lvl0.find(f"{{{W_NS}}}numFmt")
        if nf is not None and nf.get(qn("w:val")) == "bullet":
            aid = anum.get(qn("w:abstractNumId"))
            if not aid:
                continue
            lt = lvl0.find(f"{{{W_NS}}}lvlText")
            if lt is not None and lt.get(qn("w:val")) == "\uf06c":
                preferred_abs.add(aid)
            else:
                fallback_abs.add(aid)
    for target_set in (preferred_abs, fallback_abs):
        for num in num_root.findall(f"{{{W_NS}}}num"):
            abs_el = num.find(f"{{{W_NS}}}abstractNumId")
            if abs_el is not None and abs_el.get(qn("w:val")) in target_set:
                nid = num.get(qn("w:numId"))
                if nid:
                    return nid
    return None


def _build_heading1(version: str, bm_id: int, bm_name: str) -> OxmlElement:
    p = _make_el("w:p")
    pPr = _make_el("w:pPr")
    pPr.append(_make_el("w:pStyle", **{"w:val": "2"}))
    numPr = _make_el("w:numPr")
    numPr.append(_make_el("w:ilvl", **{"w:val": "0"}))
    numPr.append(_make_el("w:numId", **{"w:val": "0"}))
    pPr.append(numPr)
    pPr.append(_make_el("w:ind", **{"w:left": "0", "w:firstLine": "0"}))
    rPr = _make_el("w:rPr")
    rPr.append(_make_el("w:lang", **{"w:val": "en-US"}))
    pPr.append(rPr)
    p.append(pPr)

    p.append(_make_el("w:bookmarkStart", **{"w:id": str(bm_id), "w:name": bm_name}))
    r = _make_el("w:r")
    rr = _make_el("w:rPr")
    rr.append(_make_el("w:lang", **{"w:val": "en-US"}))
    r.append(rr)
    t = _make_el("w:t")
    t.set(f"{{{XML_NS}}}space", "preserve")
    t.text = f"Version – {version}"
    r.append(t)
    p.append(r)
    p.append(_make_el("w:bookmarkEnd", **{"w:id": str(bm_id)}))
    return p


def _build_meta_paragraph(text: str) -> OxmlElement:
    p = _make_el("w:p")
    pPr = _make_el("w:pPr")
    rPr = _make_el("w:rPr")
    _set_run_font(rPr, ascii_font="Arial", sz_half_pt="28")
    pPr.append(rPr)
    p.append(pPr)
    p.append(_make_text_run(text, ascii_font="Arial", sz_half_pt="28"))
    return p


def _build_section_heading(title: str) -> OxmlElement:
    p = _make_el("w:p")
    pPr = _make_el("w:pPr")
    rPr = _make_el("w:rPr")
    rPr.append(_make_el("w:i", **{"w:val": "0"}))
    rPr.append(_make_el("w:iCs", **{"w:val": "0"}))
    rPr.append(_make_el("w:lang", **{"w:val": "en-US"}))
    pPr.append(rPr)
    p.append(pPr)
    p.append(
        _make_text_run(
            title,
            ascii_font="Cambria-Bold",
            sz_half_pt="32",
            bold=True,
            italic=False,
            color_hex="4F82BE",
        )
    )
    return p


def _build_cell_borders() -> OxmlElement:
    borders = _make_el("w:tcBorders")
    for side in ("top", "left", "bottom", "right"):
        borders.append(
            _make_el(
                f"w:{side}",
                **{"w:val": "single", "w:color": "000000", "w:sz": "4", "w:space": "0"},
            )
        )
    return borders


def _build_table(rows: list[ReleaseNoteRow], bullet_num_id: str | None) -> OxmlElement:
    col_widths = ["637", "2476", "1401", "4627"]
    tbl = _make_el("w:tbl")

    tblPr = _make_el("w:tblPr")
    tblPr.append(_make_el("w:tblStyle", **{"w:val": "13"}))
    tblPr.append(_make_el("w:tblW", **{"w:w": "9141", "w:type": "dxa"}))
    tblPr.append(_make_el("w:tblInd", **{"w:w": "0", "w:type": "dxa"}))
    tblPr.append(_make_el("w:tblLayout", **{"w:type": "fixed"}))
    mar = _make_el("w:tblCellMar")
    mar.append(_make_el("w:top", **{"w:w": "0", "w:type": "dxa"}))
    mar.append(_make_el("w:left", **{"w:w": "70", "w:type": "dxa"}))
    mar.append(_make_el("w:bottom", **{"w:w": "0", "w:type": "dxa"}))
    mar.append(_make_el("w:right", **{"w:w": "70", "w:type": "dxa"}))
    tblPr.append(mar)
    tbl.append(tblPr)

    tblGrid = _make_el("w:tblGrid")
    for w in col_widths:
        tblGrid.append(_make_el("w:gridCol", **{"w:w": w}))
    tbl.append(tblGrid)

    # Header row ("Feature" is used in both Supported Features and Fixes tables per 1.6.4 spec)
    headers = ["No.", "Feature", "Redmine ID", "Description"]
    hdr_tr = _make_el("w:tr")
    for w, htext in zip(col_widths, headers):
        tc = _make_el("w:tc")
        tcPr = _make_el("w:tcPr")
        tcPr.append(_make_el("w:tcW", **{"w:w": w, "w:type": "dxa"}))
        tcPr.append(_build_cell_borders())
        tcPr.append(_make_el("w:shd", **{"w:val": "clear", "w:color": "auto", "w:fill": "B3B3B3"}))
        tc.append(tcPr)

        p = _make_el("w:p")
        pPr = _make_el("w:pPr")
        pPr.append(_make_el("w:pStyle", **{"w:val": "27"}))
        pPr.append(_make_el("w:keepNext"))
        pPr.append(_make_el("w:widowControl"))
        pPr.append(_make_el("w:spacing", **{"w:before": "60", "w:after": "60"}))
        pPr.append(_make_el("w:jc", **{"w:val": "left"}))
        rPr = _make_el("w:rPr")
        _set_run_font(rPr, ascii_font="Arial", sz_half_pt="22", bold=True, cs_font="Times New Roman")
        pPr.append(rPr)
        p.append(pPr)
        p.append(_make_text_run(htext, ascii_font="Arial", sz_half_pt="22", bold=True))
        tc.append(p)
        hdr_tr.append(tc)
    tbl.append(hdr_tr)

    active_rows = [r for r in rows if r.included]
    if not active_rows:
        active_rows = [ReleaseNoteRow("feature", "-", "-", ["-"], included=True)]

    for idx, row in enumerate(active_rows, start=1):
        tr = _make_el("w:tr")
        num_str = "-" if row.title == "-" else str(idx)
        cells_plain = [num_str, row.title, row.redmine_id]

        for w, text in zip(col_widths[:3], cells_plain):
            tc = _make_el("w:tc")
            tcPr = _make_el("w:tcPr")
            tcPr.append(_make_el("w:tcW", **{"w:w": w, "w:type": "dxa"}))
            tcPr.append(_build_cell_borders())
            tcPr.append(_make_el("w:shd", **{"w:val": "clear", "w:color": "auto", "w:fill": "FFFFFF"}))
            tcPr.append(_make_el("w:vAlign", **{"w:val": "top"}))
            tc.append(tcPr)

            p = _make_el("w:p")
            pPr = _make_el("w:pPr")
            pPr.append(_make_el("w:widowControl"))
            pPr.append(_make_el("w:spacing", **{"w:before": "0", "w:after": "0"}))
            pPr.append(_make_el("w:jc", **{"w:val": "left"}))
            p.append(pPr)
            p.append(_make_text_run(text, ascii_font="Arial", sz_half_pt="22"))
            tc.append(p)
            tr.append(tc)

        # Description cell (bullets)
        tc_desc = _make_el("w:tc")
        tcPr = _make_el("w:tcPr")
        tcPr.append(_make_el("w:tcW", **{"w:w": col_widths[3], "w:type": "dxa"}))
        tcPr.append(_build_cell_borders())
        tcPr.append(_make_el("w:shd", **{"w:val": "clear", "w:color": "auto", "w:fill": "FFFFFF"}))
        tcPr.append(_make_el("w:vAlign", **{"w:val": "top"}))
        tc_desc.append(tcPr)

        bullets = [b.strip() for b in row.bullets if b.strip()] or ["-"]
        use_list = bullet_num_id is not None and not (len(bullets) == 1 and bullets[0] == "-")
        for b in bullets:
            p = _make_el("w:p")
            pPr = _make_el("w:pPr")
            pPr.append(_make_el("w:widowControl"))
            if use_list:
                numPr = _make_el("w:numPr")
                numPr.append(_make_el("w:ilvl", **{"w:val": "0"}))
                numPr.append(_make_el("w:numId", **{"w:val": bullet_num_id}))
                pPr.append(numPr)
                pPr.append(_make_el("w:ind", **{"w:left": "420", "w:hanging": "420"}))
            pPr.append(_make_el("w:spacing", **{"w:before": "0", "w:after": "0"}))
            pPr.append(_make_el("w:jc", **{"w:val": "left"}))
            p.append(pPr)
            txt = b if (use_list or b == "-") else f"• {b}"
            p.append(_make_text_run(txt, ascii_font="Arial", sz_half_pt="22"))
            tc_desc.append(p)
        tr.append(tc_desc)
        tbl.append(tr)

    return tbl


def _build_toc_paragraph(version: str, bm_name: str, with_outer_toc_begin: bool) -> OxmlElement:
    p = _make_el("w:p")
    pPr = _make_el("w:pPr")
    pPr.append(_make_el("w:pStyle", **{"w:val": "22"}))
    tabs = _make_el("w:tabs")
    tabs.append(_make_el("w:tab", **{"w:val": "right", "w:leader": "dot", "w:pos": "9070"}))
    for pos in ("480", "709", "1134", "9072", "9781"):
        tabs.append(_make_el("w:tab", **{"w:val": "clear", "w:pos": pos}))
    pPr.append(tabs)
    p.append(pPr)

    def add_fld(fld_type: str) -> None:
        r = _make_el("w:r")
        r.append(_make_el("w:fldChar", **{"w:fldCharType": fld_type}))
        p.append(r)

    def add_instr(instr: str) -> None:
        r = _make_el("w:r")
        it = _make_el("w:instrText")
        it.set(f"{{{XML_NS}}}space", "preserve")
        it.text = instr
        r.append(it)
        p.append(r)

    if with_outer_toc_begin:
        add_fld("begin")
        add_instr(' TOC \\o "1-3" \\h \\z ')
        add_fld("separate")

    add_fld("begin")
    add_instr(f" HYPERLINK \\l {bm_name} ")
    add_fld("separate")

    p.append(_make_text_run(f"Version – {version}", ascii_font="Arial"))
    r_tab = _make_el("w:r")
    r_tab.append(_make_el("w:tab"))
    p.append(r_tab)

    add_fld("begin")
    add_instr(f" PAGEREF {bm_name} \\h ")
    add_fld("separate")
    p.append(_make_text_run("3", ascii_font="Arial"))
    add_fld("end")
    add_fld("end")
    return p


def _strip_outer_toc_begin(p: OxmlElement) -> bool:
    """Remove leading outer TOC field begin+instr+separate from previous first toc 1 entry."""
    runs = p.findall(f"{{{W_NS}}}r")
    if len(runs) < 3:
        return False
    instr = runs[1].find(f"{{{W_NS}}}instrText")
    if instr is None or "TOC " not in (instr.text or ""):
        return False
    for r in runs[:3]:
        p.remove(r)
    return True


def _insert_toc_entry(body: OxmlElement, version: str, bm_name: str) -> None:
    children = list(body)
    for idx, el in enumerate(children):
        if el.tag != f"{{{W_NS}}}p":
            continue
        pPr = el.find(f"{{{W_NS}}}pPr")
        pStyle = pPr.find(f"{{{W_NS}}}pStyle") if pPr is not None else None
        if pStyle is not None and pStyle.get(qn("w:val")) == "22":
            had_outer = _strip_outer_toc_begin(el)
            new_toc = _build_toc_paragraph(version, bm_name, with_outer_toc_begin=had_outer)
            body.insert(idx, new_toc)
            return


def generate_release_notes_docx(
    base_docx: Path,
    output_docx: Path,
    version: str,
    release_date_str: str,
    redmine_id: str,
    rows: Iterable[ReleaseNoteRow],
) -> Path:
    """Clone cumulative base DOCX and prepend a strictly formatted Version section."""
    output_docx.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(base_docx, output_docx)

    doc = Document(str(output_docx))
    body = doc.element.body
    from docx.text.paragraph import Paragraph

    for el in list(body):
        if el.tag == f"{{{W_NS}}}p":
            pPr = el.find(f"{{{W_NS}}}pPr")
            pStyle = pPr.find(f"{{{W_NS}}}pStyle") if pPr is not None else None
            sid = pStyle.get(qn("w:val")) if pStyle is not None else None
            if sid == "2" and f"Version – {version}" in Paragraph(el, doc).text:
                raise ValueError(
                    f"Base DOCX {base_docx.name} already contains 'Version – {version}'."
                )

    bullet_num_id = _detect_bullet_num_id(doc)

    bm_id = _next_bookmark_id(body)
    bm_name = f"_Toc{bm_id * 137}"
    _insert_toc_entry(body, version, bm_name)

    all_rows = list(rows)
    features = [r for r in all_rows if r.category == "feature" and r.included]
    fixes = [r for r in all_rows if r.category == "fix" and r.included]

    # Locate first existing Version heading (styleId="2") to prepend before it.
    insert_idx = len(list(body)) - 1  # Before sectPr as fallback
    for idx, el in enumerate(list(body)):
        if el.tag != f"{{{W_NS}}}p":
            continue
        pPr = el.find(f"{{{W_NS}}}pPr")
        pStyle = pPr.find(f"{{{W_NS}}}pStyle") if pPr is not None else None
        if pStyle is not None and pStyle.get(qn("w:val")) == "2":
            insert_idx = idx
            break

    redmine_display = redmine_id.lstrip("#").strip() or "TBD"
    new_nodes: list[OxmlElement] = [
        _build_heading1(version, bm_id, bm_name),
        _build_meta_paragraph(f"Release Date – {release_date_str}"),
        _build_meta_paragraph(f"Redmine ID – #{redmine_display}"),
        _build_meta_paragraph(""),
        _build_section_heading("Supported Features"),
        _build_table(features, bullet_num_id),
        _make_el("w:p"),
        _build_section_heading("Fixes"),
        _build_table(fixes, bullet_num_id),
    ]
    p_br = _make_el("w:p")
    r_br = _make_el("w:r")
    r_br.append(_make_el("w:br", **{"w:type": "page"}))
    p_br.append(r_br)
    new_nodes.append(p_br)

    for offset, node in enumerate(new_nodes):
        body.insert(insert_idx + offset, node)

    doc.save(str(output_docx))
    return output_docx


def parse_version_tables_from_docx(
    docx_path: Path, version: str
) -> tuple[list[ReleaseNoteRow], list[ReleaseNoteRow]]:
    """Read back Supported Features and Fixes tables for `version` after user DOCX review."""
    doc = Document(str(docx_path))
    body = doc.element.body
    children = list(body)

    in_target = False
    section: str | None = None
    features: list[ReleaseNoteRow] = []
    fixes: list[ReleaseNoteRow] = []

    from docx.table import Table
    from docx.text.paragraph import Paragraph

    for el in children:
        if el.tag == f"{{{W_NS}}}p":
            para = Paragraph(el, doc)
            text = para.text.strip()
            pPr = el.find(f"{{{W_NS}}}pPr")
            pStyle = pPr.find(f"{{{W_NS}}}pStyle") if pPr is not None else None
            style_id = pStyle.get(qn("w:val")) if pStyle is not None else None
            is_h1 = style_id == "2" or (para.style is not None and para.style.name.lower().startswith("heading 1"))
            if is_h1 and "Version" in text:
                if in_target:
                    break  # Reached the next older version section
                if version in text:
                    in_target = True
                    section = None
                    continue
            if in_target:
                if text == "Supported Features":
                    section = "feature"
                elif text == "Fixes":
                    section = "fix"
        elif el.tag == f"{{{W_NS}}}tbl" and in_target and section in ("feature", "fix"):
            tbl = Table(el, doc)
            for row in tbl.rows[1:]:
                cells = row.cells
                if len(cells) < 4:
                    continue
                no_txt = cells[0].text.strip()
                title = " ".join(cells[1].text.split()).strip()
                rid = " ".join(cells[2].text.split()).strip()
                bullets = [
                    " ".join(p.text.lstrip("• ").split()).strip()
                    for p in cells[3].paragraphs
                    if p.text.strip()
                ]
                if title == "-" and no_txt == "-":
                    continue
                if not title and not bullets:
                    continue
                item = ReleaseNoteRow(
                    category=section,
                    title=title,
                    redmine_id=rid,
                    bullets=bullets or [title],
                    included=True,
                )
                if section == "feature":
                    features.append(item)
                else:
                    fixes.append(item)

    return features, fixes


def export_docx_to_pdf(
    docx_path: Path, out_dir: Path, libreoffice_bin: str = "libreoffice"
) -> Path:
    """Convert reviewed DOCX to PDF via LibreOffice headless."""
    out_dir.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [
            libreoffice_bin,
            "--headless",
            "--convert-to",
            "pdf",
            "--outdir",
            str(out_dir),
            str(docx_path),
        ],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(
            f"LibreOffice PDF conversion failed ({res.returncode}):\n{res.stderr or res.stdout}"
        )
    pdf_path = out_dir / f"{docx_path.stem}.pdf"
    if not pdf_path.is_file():
        raise FileNotFoundError(f"Expected PDF was not generated at {pdf_path}")
    return pdf_path
