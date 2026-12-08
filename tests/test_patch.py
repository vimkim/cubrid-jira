"""Unit tests for pure surgical-edit helpers in cubrid_jira.patch."""

from __future__ import annotations

import json

import pytest

from cubrid_jira.patch import (
    PatchError,
    apply_replacements,
    load_patch_specs,
    sha256_text,
    unified_diff_text,
    verify_body_match,
)


def test_load_patch_specs_valid_and_invalid(tmp_path):
    good = tmp_path / "patch.json"
    good.write_text(json.dumps([{"old": "a", "new": "b"}]), encoding="utf-8")
    assert load_patch_specs(good) == [("a", "b")]

    empty_list = tmp_path / "empty.json"
    empty_list.write_text("[]", encoding="utf-8")
    with pytest.raises(PatchError):
        load_patch_specs(empty_list)

    empty_old = tmp_path / "empty_old.json"
    empty_old.write_text(json.dumps([{"old": "", "new": "b"}]), encoding="utf-8")
    with pytest.raises(PatchError, match="must not be empty"):
        load_patch_specs(empty_old)

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{", encoding="utf-8")
    with pytest.raises(PatchError, match="invalid JSON"):
        load_patch_specs(bad_json)


def test_apply_replacements_strict_unique_and_sequential():
    src = "<h2>Title</h2>\n<p>foo</p>\n<p>bar</p>\n"
    out = apply_replacements(src, [("<p>foo</p>", "<p>FOO</p>"), ("<p>FOO</p>", "<p>BAZ</p>")])
    assert out == "<h2>Title</h2>\n<p>BAZ</p>\n<p>bar</p>\n"


def test_apply_replacements_rejects_missing_or_ambiguous():
    with pytest.raises(PatchError, match="not found"):
        apply_replacements("<p>a</p>", [("<p>missing</p>", "<p>b</p>")])

    with pytest.raises(PatchError, match="ambiguous match \\(2 occurrences\\)"):
        apply_replacements("<p>x</p><p>x</p>", [("<p>x</p>", "<p>y</p>")])


def test_verify_body_match_modes():
    assert verify_body_match("a\nb", "a\nb") == "exact"
    assert verify_body_match("a\nb", "a\r\nb") == "crlf_normalized"
    assert verify_body_match("a\nb", "a\r\nb", strict_crlf=True) == "mismatch"
    assert verify_body_match("a\nb", "a\nc") == "mismatch"


def test_sha256_and_diff():
    assert len(sha256_text("abc")) == 64
    diff = unified_diff_text("line1\nold\n", "line1\nnew\n", label="RND-2534")
    assert "-old" in diff
    assert "+new" in diff
