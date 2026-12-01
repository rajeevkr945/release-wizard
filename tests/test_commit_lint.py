"""Tests for Gerrit commit linter and Redmine grouping."""

from __future__ import annotations

import sys
from pathlib import Path

WIZARD_DIR = Path(__file__).resolve().parent.parent
if str(WIZARD_DIR) not in sys.path:
    sys.path.insert(0, str(WIZARD_DIR))

from github.core.commit_lint import (
    group_commits_to_release_rows,
    lint_and_parse_commit,
    load_commits_in_range,
)
from github.core.config import find_repo_root, load_config


def test_valid_commit_passes_all_rules() -> None:
    cfg = load_config()["lint"]
    msg = (
        "[Development] Refs #96976 : raise modem UART link to 2 Mbaud\n\n"
        "[Description] :\n"
        "+ Switch modem UART to 2 Mbaud at runtime\n"
        "+ Log the negotiated baud rate\n\n"
        "[Note] : None\n\n"
        "Change-Id: I824d5ccd23fd27a422f922f4bb8fdcdfdf5021a7\n"
    )
    c = lint_and_parse_commit("abcdef123456", "Rajeev", "2026-11-25", msg, cfg)
    assert not c.has_issues
    assert c.commit_type == "Development"
    assert c.redmine_id == "96976"
    assert len(c.description_bullets) == 2


def test_flags_missing_cid_refs_malformed_and_line_limits() -> None:
    cfg = load_config()["lint"]
    long_line = "x" * 80
    msg = (
        f"Bad header without brackets or refs and very long line {long_line}\n"
        f"No blank line above and {long_line}\n"
    )
    c = lint_and_parse_commit("1234567890", "Dev", "2026-11-25", msg, cfg)
    rules = {i.rule for i in c.issues}
    assert "malformed_subject" in rules
    assert "missing_change_id" in rules
    assert "gerrit_subject_len" in rules
    assert "gerrit_body_len" in rules
    assert "missing_blank_after_subject" in rules


def test_tbd_refs_allowed_only_on_test_release_commit() -> None:
    cfg = load_config()["lint"]
    msg = (
        "[Release] Refs #TBD : Test Release 1.6.4T3\n\n"
        "[Description] :\n"
        "+ Test build\n\n"
        "Change-Id: Ide53235003cdb29f3d083c5a59904c7c4c1769ec\n"
    )
    rel_c = lint_and_parse_commit("1111111", "Dev", "2026-11-25", msg, cfg, release_mode="release")
    test_c = lint_and_parse_commit("1111111", "Dev", "2026-11-25", msg, cfg, release_mode="test")
    assert any(i.rule == "placeholder_refs" for i in rel_c.issues)
    assert not any(i.rule == "placeholder_refs" for i in test_c.issues)


def test_real_1_6_4_commits_lint_and_group() -> None:
    full_cfg = load_config()
    repo = find_repo_root(full_cfg["build"].get("repo_root", ""))
    cfg = full_cfg["lint"]
    commits = load_commits_in_range(repo, "0247e38", "0c0b244", cfg, release_mode="release")
    assert len(commits) == 14
    assert all(not c.has_errors for c in commits)

    rows = group_commits_to_release_rows(commits)
    # 1.6.4 commits group into 4 features (#96189, #96190, #96976, #94936) and 4 fixes (#96188, #96378, #96379, #97032).
    feats = [r for r in rows if r.category == "feature"]
    fixes = [r for r in rows if r.category == "fix"]
    assert len(feats) == 4
    assert len(fixes) == 4
    assert any(r.redmine_id == "#96976" and len(r.commits) == 4 for r in feats)
