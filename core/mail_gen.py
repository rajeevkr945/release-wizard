"""Release Mail Jinja2 generator and clipboard/file exporter."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from jinja2 import Template

from .commit_lint import ReleaseNoteRow

RELEASE_MAIL_TEMPLATE = Template(
    """Hello {{ recipient }},

  GP5 Firmware version {{ version }} has been uploaded to GitLab under: {{ gitlab_package_link }}

  The release package includes:

      {{ bga_zip_name }} (with {{ hex_name }} and {{ bin_name }})
      {{ pdf_name }}
      {{ docx_name }}


  Release {{ version }} Summary

 Features
{% if features %}
{% for item in features %}
     {{ item }}
{% endfor %}
{% else %}
     None
{% endif %}


  Fixes
{% if fixes %}
{% for item in fixes %}
     {{ item }}
{% endfor %}
{% else %}
     None
{% endif %}


  The source code will be committed to GitLab under: {{ gitlab_source_link }}"""
)


def summarize_row_for_mail(row: ReleaseNoteRow) -> str:
    """Condense a ReleaseNoteRow into a clean single-line summary for email."""
    title = row.title.strip().rstrip(".:")
    if not row.bullets:
        return f"{title}."
    first = row.bullets[0].strip()
    if first.lower().rstrip(".") == title.lower():
        return first if first.endswith(".") else f"{first}."
    if first.endswith("."):
        return f"{title}: {first}"
    return f"{title}: {first}."


def render_release_mail(
    version: str,
    recipient: str,
    gitlab_package_link: str,
    gitlab_source_link: str,
    variant: str,
    features: list[ReleaseNoteRow],
    fixes: list[ReleaseNoteRow],
) -> str:
    """Render exact-format Release Mail text from reviewed release notes."""
    ver_under = version.replace(".", "_")
    bga_base = f"GP5_Firmware_{ver_under}_{variant}"
    return RELEASE_MAIL_TEMPLATE.render(
        recipient=recipient.strip() or "Michael",
        version=version,
        gitlab_package_link=gitlab_package_link.strip() or f"GP5_Firmware_{ver_under}",
        gitlab_source_link=gitlab_source_link.strip() or "iCU-GP5-Firmware",
        bga_zip_name=f"{bga_base}.zip",
        hex_name=f"{bga_base}.hex",
        bin_name=f"{bga_base}.bin",
        pdf_name=f"GP5_Firmware_Release_Notes_{version}.pdf",
        docx_name=f"GP5_Firmware_Release_Notes_{version}.docx",
        features=[summarize_row_for_mail(r) for r in features if r.included],
        fixes=[summarize_row_for_mail(r) for r in fixes if r.included],
    )


def copy_to_clipboard(text: str) -> tuple[bool, str]:
    """Copy text using wl-copy (Wayland) or xclip/xsel fallback."""
    for cmd in (
        ["wl-copy"],
        ["xclip", "-selection", "clipboard"],
        ["xsel", "--clipboard", "--input"],
    ):
        exe = shutil.which(cmd[0])
        if not exe:
            continue
        res = subprocess.run([exe, *cmd[1:]], input=text, text=True, capture_output=True)
        if res.returncode == 0:
            return True, cmd[0]
    return False, "No clipboard utility succeeded (wl-copy/xclip/xsel)"


def save_release_mail(text: str, dest_path: Path) -> Path:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_text(text + "\n", encoding="utf-8")
    return dest_path
