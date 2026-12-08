"""CLI integration tests for surgical edit, optimistic concurrency (exit 6), backup, and verify."""

from __future__ import annotations

import json
import urllib.request

import pytest

from cubrid_jira.cli import main_com


def test_surgical_edit_dry_run_shows_diff_and_sends_no_put(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    orig = "<h2>Hub</h2>\n<p>old line</p>\n"
    fake_server.route(
        "GET",
        "/rest/api/2/issue/RND-2534?fields=description,updated",
        response={
            "key": "RND-2534",
            "fields": {
                "description": orig,
                "updated": "2026-12-08T09:58:16.000+0000",
            },
        },
    )
    patch_file = tmp_path / "patch.json"
    patch_file.write_text(
        json.dumps([{"old": "<p>old line</p>", "new": "<p>new line</p>"}]),
        encoding="utf-8",
    )

    main_com([
        "update", "RND-2534",
        "--replace-file", str(patch_file),
        "--output", "json",
    ])
    plan = json.loads(capsys.readouterr().out)
    assert plan["dry_run"] is True
    assert plan["base_updated"] == "2026-12-08T09:58:16.000+0000"
    assert "-<p>old line</p>" in plan["diff"]
    assert "+<p>new line</p>" in plan["diff"]
    assert plan["requests"][0]["method"] == "PUT"
    assert plan["requests"][0]["body"] == {
        "fields": {"description": "<h2>Hub</h2>\n<p>new line</p>\n"}
    }
    # Only the snapshot GET was sent.
    assert [r.method for r in fake_server.requests] == ["GET"]


def test_surgical_edit_live_6step_creates_backup_and_verifies_exact(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    orig = "<h2>Hub</h2>\n<p>v1</p>\n"
    new = "<h2>Hub</h2>\n<p>v2</p>\n"
    (tmp_path / "jira.cubrid.com").mkdir(parents=True)
    (tmp_path / "jira.cubrid.com" / "RND-2534.md").write_text("stale")

    get_calls = 0

    def urlopen(req, timeout=None):
        nonlocal get_calls
        if req.get_method().upper() == "GET" and "fields=description,updated" in req.full_url:
            get_calls += 1
            body = orig if get_calls == 1 else new
            fake_server.routes = [
                r for r in fake_server.routes if "fields=description,updated" not in r[1]
            ]
            fake_server.route(
                "GET",
                "/rest/api/2/issue/RND-2534?fields=description,updated",
                response={
                    "key": "RND-2534",
                    "fields": {
                        "description": body,
                        "updated": "2026-12-08T09:58:16.000+0000",
                    },
                },
            )
        return fake_server.urlopen(req, timeout)

    fake_server.route(
        "GET",
        "/rest/api/2/issue/RND-2534?fields=updated",
        response={"key": "RND-2534", "fields": {"updated": "2026-12-08T09:58:16.000+0000"}},
    )
    fake_server.route("PUT", "/rest/api/2/issue/RND-2534", response=None)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    main_com([
        "update", "RND-2534",
        "--replace-old", "<p>v1</p>",
        "--replace-new", "<p>v2</p>",
        "--yes", "--output", "json",
    ])
    res = json.loads(capsys.readouterr().out)
    assert res["verified"] == "exact"
    assert res["updated_fields"] == ["description"]
    backup_path = tmp_path / "jira.cubrid.com" / "backups"
    backups = list(backup_path.glob("RND-2534-*-description.raw"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == orig
    assert not (tmp_path / "jira.cubrid.com" / "RND-2534.md").exists()
    assert [r.method for r in fake_server.requests] == ["GET", "GET", "PUT", "GET"]


def test_prewrite_cas_conflict_aborts_without_put_and_exits_6(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "GET",
        "/rest/api/2/issue/RND-2534?fields=description,updated",
        response={
            "key": "RND-2534",
            "fields": {
                "description": "<p>v1</p>",
                "updated": "2026-12-08T09:58:16.000+0000",
            },
        },
    )
    # Someone else updated the issue right before our PUT.
    fake_server.route(
        "GET",
        "/rest/api/2/issue/RND-2534?fields=updated",
        response={
            "key": "RND-2534",
            "fields": {"updated": "2026-12-08T10:00:00.000+0000"},
        },
    )
    with pytest.raises(SystemExit) as exc:
        main_com([
            "update", "RND-2534",
            "--replace-old", "v1",
            "--replace-new", "v2",
            "--yes", "--output", "json",
        ])
    assert exc.value.code == 6
    out = capsys.readouterr()
    payload = json.loads(out.out)
    assert payload["conflict"] is True
    assert payload["expected_updated"] == "2026-12-08T09:58:16.000+0000"
    assert payload["actual_updated"] == "2026-12-08T10:00:00.000+0000"
    assert "backup_file" in payload
    assert all(r.method == "GET" for r in fake_server.requests)


def test_expected_updated_mismatch_at_start_exits_6(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "GET",
        "/rest/api/2/issue/RND-2534?fields=description,updated",
        response={
            "key": "RND-2534",
            "fields": {
                "description": "<p>v1</p>",
                "updated": "2026-12-08T10:00:00.000+0000",
            },
        },
    )
    body = tmp_path / "b.html"
    body.write_text("<p>v2</p>", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        main_com([
            "update", "RND-2534",
            "--description-file", str(body),
            "--from", "html",
            "--expected-updated", "2026-12-08T09:58:16.000+0000",
            "--output", "json",
        ])
    assert exc.value.code == 6
    payload = json.loads(capsys.readouterr().out)
    assert payload["conflict"] is True
    assert [r.method for r in fake_server.requests] == ["GET"]


def test_postwrite_crlf_normalized_vs_strict_verify_and_mismatch(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    body = tmp_path / "b.html"
    body.write_text("<p>a</p>\n<p>b</p>", encoding="utf-8")

    fake_server.route("PUT", "/rest/api/2/issue/RND-2534", response=None)
    fake_server.route(
        "GET",
        "/rest/api/2/issue/RND-2534?fields=description,updated",
        response={
            "key": "RND-2534",
            "fields": {"description": "<p>a</p>\r\n<p>b</p>", "updated": "2026-12-08"},
        },
    )

    main_com([
        "update", "RND-2534",
        "--description-file", str(body),
        "--from", "html",
        "--yes", "--output", "json",
    ])
    cap = capsys.readouterr()
    assert json.loads(cap.out)["verified"] == "crlf_normalized"
    assert "CRLF/LF" in cap.err

    # --strict-verify rejects CRLF delta with exit 1
    with pytest.raises(SystemExit) as exc:
        main_com([
            "update", "RND-2534",
            "--description-file", str(body),
            "--from", "html",
            "--strict-verify",
            "--yes", "--output", "json",
        ])
    assert exc.value.code == 1
    assert json.loads(capsys.readouterr().out)["verified"] == "mismatch"


def test_surgical_edit_noop_skips_put(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "GET",
        "/rest/api/2/issue/RND-2534?fields=description,updated",
        response={
            "key": "RND-2534",
            "fields": {"description": "<p>same</p>", "updated": "2026-12-08"},
        },
    )
    main_com([
        "update", "RND-2534",
        "--replace-old", "same",
        "--replace-new", "same",
        "--yes", "--output", "json",
    ])
    payload = json.loads(capsys.readouterr().out)
    assert payload["no_op"] is True
    assert [r.method for r in fake_server.requests] == ["GET"]
