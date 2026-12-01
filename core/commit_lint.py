"""Gerrit commit linter and deterministic Redmine release-note grouping."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SUBJECT_RE = re.compile(
    r"^\[(?P<ctype>[A-Za-z0-9_-]+)\]\s*(?P<rest>.*)$"
)
REFS_RE = re.compile(r"Refs\s+#(?P<ref>[A-Za-z0-9_-]+)?\s*:?\s*(?P<title>.*)")
CHANGE_ID_RE = re.compile(r"^Change-Id:\s*I[0-9a-fA-F]{40}\s*$")
URL_RE = re.compile(r"https?://\S+")


@dataclass
class LintIssue:
    severity: str  # "ERROR" | "WARN"
    rule: str
    message: str
    line_no: int | None = None
    line_text: str = ""


@dataclass
class ParsedCommit:
    sha: str
    short_sha: str
    author: str
    date: str
    subject: str
    body: str
    commit_type: str  # Development | BugFix | Release | Unknown
    redmine_id: str   # Digits string, "TBD", or ""
    clean_title: str
    description_bullets: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    change_id: str = ""
    issues: list[LintIssue] = field(default_factory=list)

    @property
    def has_errors(self) -> bool:
        return any(i.severity == "ERROR" for i in self.issues)

    @property
    def has_issues(self) -> bool:
        return bool(self.issues)


@dataclass
class ReleaseNoteRow:
    category: str      # "feature" | "fix"
    title: str
    redmine_id: str    # e.g. "#96976" or "#TBD"
    bullets: list[str]
    commits: list[str] = field(default_factory=list)
    included: bool = True


def _extract_sections(body_lines: list[str]) -> tuple[list[str], list[str], str, list[str]]:
    """Extract [Description] bullets, [Note] lines, Change-Id, and structural warnings."""
    bullets: list[str] = []
    notes: list[str] = []
    change_id = ""
    struct_warnings: list[str] = []

    section: str | None = None
    current_bullet: list[str] = []

    def flush_bullet() -> None:
        if current_bullet:
            text = " ".join(part.strip() for part in current_bullet if part.strip())
            if text:
                if section == "desc":
                    bullets.append(text)
                elif section == "note":
                    notes.append(text)
            current_bullet.clear()

    for raw in body_lines:
        stripped = raw.strip()
        if stripped.startswith("Change-Id:"):
            flush_bullet()
            change_id = stripped.split(":", 1)[1].strip()
            section = "footer"
            continue
        if re.match(r"^\[Description\]\s*:", stripped, re.IGNORECASE):
            flush_bullet()
            section = "desc"
            tail = stripped.split(":", 1)[1].strip()
            if tail:
                current_bullet.append(tail)
            continue
        if re.match(r"^\[Note\]\s*:", stripped, re.IGNORECASE):
            flush_bullet()
            section = "note"
            tail = stripped.split(":", 1)[1].strip()
            if tail and tail.lower() != "none":
                current_bullet.append(tail)
            continue

        if not stripped:
            flush_bullet()
            continue

        if re.match(r"^\[[A-Za-z0-9_ -]+\]\s*:", stripped):
            struct_warnings.append(f"Unrecognized section header: {stripped}")
            flush_bullet()
            section = "other"
            continue

        if stripped.startswith("+ ") or stripped.startswith("- "):
            flush_bullet()
            if section is None:
                section = "desc"
            current_bullet.append(stripped[2:].strip())
        elif section in ("desc", "note"):
            if current_bullet:
                current_bullet.append(stripped)
            else:
                current_bullet.append(stripped)
        elif section is None:
            # Freeform paragraph before any [Description] tag.
            bullets.append(stripped)

    flush_bullet()
    return bullets, notes, change_id, struct_warnings


def lint_and_parse_commit(
    sha: str,
    author: str,
    date: str,
    raw_message: str,
    lint_cfg: dict[str, Any],
    release_mode: str = "release",
) -> ParsedCommit:
    """Parse and Gerrit-lint a single commit message."""
    lines = raw_message.rstrip("\n").splitlines()
    subject = lines[0] if lines else ""
    body_lines = lines[1:] if len(lines) > 1 else []
    issues: list[LintIssue] = []

    max_subj = int(lint_cfg.get("max_subject_length", 72))
    max_body = int(lint_cfg.get("max_body_line_length", 72))
    require_cid = bool(lint_cfg.get("require_change_id", True))
    require_refs = bool(lint_cfg.get("require_refs", True))
    allow_tbd_test = bool(lint_cfg.get("allow_tbd_in_test_release", True))
    allowed_types = set(lint_cfg.get("allowed_types", ["Development", "BugFix", "Release"]))

    # 1. Subject line length & trailing whitespace
    if len(subject) > max_subj:
        issues.append(
            LintIssue(
                "WARN",
                "gerrit_subject_len",
                f"Subject length {len(subject)} > {max_subj} chars",
                1,
                subject,
            )
        )
    if subject != subject.rstrip():
        issues.append(LintIssue("WARN", "trailing_ws", "Trailing whitespace on subject", 1, subject))

    # 2. Commit type & Refs # parsing
    ctype = "Unknown"
    redmine_id = ""
    clean_title = subject.strip()
    m_subj = SUBJECT_RE.match(subject)
    if not m_subj:
        issues.append(
            LintIssue(
                "ERROR",
                "malformed_subject",
                "Missing '[Type]' prefix (expected [Development], [BugFix], or [Release])",
                1,
                subject,
            )
        )
    else:
        ctype = m_subj.group("ctype")
        if ctype not in allowed_types:
            issues.append(
                LintIssue(
                    "ERROR",
                    "invalid_type",
                    f"Unknown commit type '[{ctype}]' (allowed: {', '.join(sorted(allowed_types))})",
                    1,
                    subject,
                )
            )
        rest = m_subj.group("rest").strip()
        m_refs = REFS_RE.match(rest)
        if not m_refs:
            if require_refs:
                issues.append(
                    LintIssue("ERROR", "missing_refs", "Missing 'Refs #<id> :' in subject", 1, subject)
                )
            clean_title = rest.lstrip(": ").strip()
        else:
            redmine_id = (m_refs.group("ref") or "").strip()
            clean_title = (m_refs.group("title") or "").strip()
            if not redmine_id:
                if require_refs:
                    issues.append(
                        LintIssue("ERROR", "empty_refs", "Empty 'Refs #' without ticket ID", 1, subject)
                    )
            elif not redmine_id.isdigit():
                is_test_rel_tbd = (
                    release_mode == "test"
                    and allow_tbd_test
                    and ctype == "Release"
                    and redmine_id.upper() == "TBD"
                )
                if not is_test_rel_tbd and require_refs:
                    issues.append(
                        LintIssue(
                            "ERROR",
                            "placeholder_refs",
                            f"Non-numeric Redmine reference 'Refs #{redmine_id}'",
                            1,
                            subject,
                        )
                    )
            if not clean_title:
                issues.append(
                    LintIssue("ERROR", "empty_title", "Missing summary title after Refs #<id>", 1, subject)
                )

    # 3. Blank line separator after subject
    if body_lines and body_lines[0].strip():
        issues.append(
            LintIssue(
                "WARN",
                "missing_blank_after_subject",
                "Expected blank line between subject and commit body",
                2,
                body_lines[0],
            )
        )

    # 4. Line-level Gerrit checks on body
    has_valid_cid = False
    for idx, line in enumerate(body_lines, start=2):
        if line != line.rstrip():
            issues.append(LintIssue("WARN", "trailing_ws", f"Trailing whitespace on line {idx}", idx, line))
        if line.startswith("Change-Id:"):
            if CHANGE_ID_RE.match(line):
                has_valid_cid = True
            else:
                issues.append(
                    LintIssue(
                        "ERROR",
                        "malformed_change_id",
                        f"Malformed Change-Id footer on line {idx} (expected I + 40 hex chars)",
                        idx,
                        line,
                    )
                )
            continue
        if len(line) > max_body and not URL_RE.search(line):
            issues.append(
                LintIssue(
                    "WARN",
                    "gerrit_body_len",
                    f"Line {idx} length {len(line)} > {max_body} chars",
                    idx,
                    line,
                )
            )

    if require_cid and not has_valid_cid:
        issues.append(
            LintIssue(
                "ERROR",
                "missing_change_id",
                "Missing valid Gerrit 'Change-Id: I...' footer",
            )
        )

    bullets, notes, change_id, struct_warnings = _extract_sections(body_lines)
    for sw in struct_warnings:
        issues.append(LintIssue("WARN", "malformed_section", sw))

    if ctype in ("Development", "BugFix") and not bullets:
        issues.append(
            LintIssue(
                "WARN",
                "missing_description",
                "No [Description] bullets found; release notes row will rely on commit title",
            )
        )

    return ParsedCommit(
        sha=sha,
        short_sha=sha[:7],
        author=author,
        date=date,
        subject=subject,
        body="\n".join(body_lines),
        commit_type=ctype,
        redmine_id=redmine_id,
        clean_title=clean_title,
        description_bullets=bullets,
        notes=notes,
        change_id=change_id,
        issues=issues,
    )


def load_commits_in_range(
    repo_root: Path,
    base_ref: str,
    head_ref: str,
    lint_cfg: dict[str, Any],
    release_mode: str = "release",
) -> list[ParsedCommit]:
    """Read and lint commits in git range base_ref..head_ref (excluding merge commits)."""
    rev_spec = f"{base_ref}..{head_ref}" if base_ref else head_ref
    sep_commit = "\x1e"
    sep_field = "\x1f"
    raw = subprocess.check_output(
        [
            "git",
            "-C",
            str(repo_root),
            "log",
            "--no-merges",
            "--reverse",
            f"--format=%H{sep_field}%an{sep_field}%as{sep_field}%B{sep_commit}",
            rev_spec,
        ],
        text=True,
    )
    commits: list[ParsedCommit] = []
    for record in raw.split(sep_commit):
        record = record.strip("\n")
        if not record:
            continue
        parts = record.split(sep_field, 3)
        if len(parts) != 4:
            continue
        sha, author, date, msg = parts
        commits.append(lint_and_parse_commit(sha, author, date, msg, lint_cfg, release_mode))
    return commits


def group_commits_to_release_rows(commits: list[ParsedCommit]) -> list[ReleaseNoteRow]:
    """Deterministically group [Development] & [BugFix] commits by Redmine ID."""
    grouped: dict[tuple[str, str], ReleaseNoteRow] = {}
    order: list[tuple[str, str]] = []

    for c in commits:
        if c.commit_type == "Release":
            continue
        category = "fix" if c.commit_type == "BugFix" else "feature"
        rid = f"#{c.redmine_id}" if c.redmine_id else "#TBD"
        # Commits without a numeric ticket shouldn't accidentally merge together under #TBD.
        key = (category, rid if c.redmine_id.isdigit() else f"sha:{c.short_sha}")

        bullets = list(c.description_bullets) or [c.clean_title]
        if key not in grouped:
            grouped[key] = ReleaseNoteRow(
                category=category,
                title=c.clean_title or c.subject,
                redmine_id=rid,
                bullets=bullets,
                commits=[c.short_sha],
                included=True,
            )
            order.append(key)
        else:
            row = grouped[key]
            row.commits.append(c.short_sha)
            for b in bullets:
                if b not in row.bullets:
                    row.bullets.append(b)

    features = [grouped[k] for k in order if grouped[k].category == "feature"]
    fixes = [grouped[k] for k in order if grouped[k].category == "fix"]
    return features + fixes
