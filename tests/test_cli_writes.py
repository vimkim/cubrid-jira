"""End-to-end-ish CLI tests for the write subcommands.

These exercise the full argparse → handler → JiraClient → urlopen path with
a fake server, then assert on (a) the recorded HTTP requests and
(b) cache invalidation side effects.
"""

from __future__ import annotations

import io
import json

import pytest

import cubrid_jira.markdown as markdown
from conftest import PANDOC_HAS_JIRA, make_http_error
from cubrid_jira.cli import main
from cubrid_jira.markdown import MarkdownConversionError

# The CLI fetches transitions with their screen fields so it can see resolutions.
TRANSITIONS_GET_CBRD_7 = (
    "/rest/api/2/issue/CBRD-7/transitions?expand=transitions.fields"
)


@pytest.fixture(autouse=True)
def _identity_markdown_conversion(monkeypatch):
    monkeypatch.setattr("cubrid_jira.cli.markdown_to_jira_body", lambda text: text)


def test_comment_help_explains_rnd_server_selection(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["comment", "--help"])

    assert exc.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert "use http://jira.cubrid.com for RND issues" in help_text


@pytest.mark.parametrize("command", ["create", "update"])
def test_field_help_shows_json_single_select_example(command, capsys):
    with pytest.raises(SystemExit) as exc:
        main([command, "--help"])

    assert exc.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert '--field \'QA Scenario={"value":"Required"}\'' in help_text
    assert "JSON" in help_text
    assert "Not applicable; analysis ticket" not in help_text


# --------------------------------------------------------------------------- #
# create
# --------------------------------------------------------------------------- #

def test_create_dry_run_does_not_send(fake_server, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    # No routes registered — any request would assertion-fail.
    main([
        "create",
        "--project", "CBRD",
        "--type", "Bug",
        "--summary", "the title",
        "--priority", "Major",
        "--no-createmeta",
    ])
    assert fake_server.requests == []
    out = capsys.readouterr()
    decoder, text, bodies = json.JSONDecoder(), out.out.strip(), []
    while text:
        obj, end = decoder.raw_decode(text)
        bodies.append(obj)
        text = text[end:].lstrip()
    post_body, put_body = bodies
    assert post_body == {
        "fields": {
            "project": {"key": "CBRD"},
            "summary": "the title",
            "issuetype": {"name": "Bug"},
        }
    }
    assert put_body == {"fields": {"priority": {"name": "Major"}}}
    assert "PUT https://jira.cubrid.org/rest/api/2/issue/<new-issue-key>" in out.err


def test_create_priority_dry_run_json_plans_post_then_put(fake_server, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    main([
        "create", "--project", "CBRD", "--type", "Task", "--summary", "t",
        "--priority", "Minor", "--link-relates", "CBRD-1", "--no-createmeta", "--output", "json",
    ])
    assert fake_server.requests == []
    reqs = json.loads(capsys.readouterr().out)["requests"]
    assert [(r["method"], r["url"]) for r in reqs] == [
        ("POST", "https://jira.cubrid.org/rest/api/2/issue"),
        ("PUT", "https://jira.cubrid.org/rest/api/2/issue/<new-issue-key>"),
        ("POST", "https://jira.cubrid.org/rest/api/2/issueLink"),
    ]
    assert "priority" not in reqs[0]["body"]["fields"]
    assert reqs[1]["body"] == {"fields": {"priority": {"name": "Minor"}}}


def test_create_priority_live_posts_without_priority_then_puts(
    fake_server, tmp_path, capsys, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("POST", "/rest/api/2/issue", response={"id": "1", "key": "CBRD-999"})
    fake_server.route("PUT", "/rest/api/2/issue/CBRD-999", response={})
    fake_server.route(
        "GET", "/rest/api/2/issue/CBRD-999?expand=renderedFields",
        response={"key": "CBRD-999", "fields": {"summary": "t"}},
    )
    main([
        "create", "--project", "CBRD", "--type", "Task", "--summary", "t",
        "--priority", "Minor", "--no-createmeta", "--yes", "--output", "json",
    ])
    reqs = fake_server.requests
    assert [r.method for r in reqs[:2]] == ["POST", "PUT"]
    assert "priority" not in json.loads(reqs[0].body)["fields"]
    assert reqs[1].url == "https://jira.cubrid.org/rest/api/2/issue/CBRD-999"
    assert json.loads(reqs[1].body) == {"fields": {"priority": {"name": "Minor"}}}
    result = json.loads(capsys.readouterr().out)
    assert result["key"] == "CBRD-999"
    assert "priority_error" not in result


def test_create_priority_put_failure_keeps_key_and_exits_nonzero(
    fake_server, tmp_path, capsys, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("POST", "/rest/api/2/issue", response={"id": "1", "key": "CBRD-999"})
    fake_server.route("PUT", "/rest/api/2/issue/CBRD-999", raise_=make_http_error(400))
    with pytest.raises(SystemExit) as exc:
        main([
            "create", "--project", "CBRD", "--type", "Task", "--summary", "t",
            "--priority", "Minor", "--link-relates", "CBRD-1",
            "--no-createmeta", "--yes", "--output", "json",
        ])
    assert exc.value.code == 5
    out = capsys.readouterr()
    result = json.loads(out.out)
    assert result["key"] == "CBRD-999"
    assert "priority_error" in result
    assert "CBRD-999" in out.err
    # Stopped after the PUT: no link request, no retry.
    assert [r.method for r in fake_server.requests] == ["POST", "PUT"]


def test_create_first_link_failure_reports_key_and_repair_commands(
    fake_server, tmp_path, capsys, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("POST", "/rest/api/2/issue", response={"id": "1", "key": "CBRD-999"})
    fake_server.route("POST", "/rest/api/2/issueLink", raise_=make_http_error(400))
    with pytest.raises(SystemExit) as exc:
        main([
            "create", "--project", "CBRD", "--type", "Task", "--summary", "t",
            "--link-relates", "CBRD-1", "--link-blocks", "CBRD-2", "--no-createmeta", "--yes",
        ])
    assert exc.value.code == 5
    err = capsys.readouterr().err
    assert "CBRD-999" in err
    assert "https://jira.cubrid.org/browse/CBRD-999" in err
    assert "cubrid-jira link CBRD-999 --type Relates --to CBRD-1 --yes" in err
    assert "cubrid-jira link CBRD-999 --type Blocks --to CBRD-2 --yes" in err
    assert [(r.method, r.url.rsplit("/", 1)[-1]) for r in fake_server.requests] == [
        ("POST", "issue"), ("POST", "issueLink"),
    ]


def test_create_second_link_failure_json_keeps_key_and_lists_links(
    fake_server, tmp_path, capsys, monkeypatch
):
    import urllib.request

    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("POST", "/rest/api/2/issue", response={"id": "1", "key": "CBRD-999"})
    fake_server.route("POST", "/rest/api/2/issueLink", response={})

    def urlopen(req, timeout=None):
        resp = fake_server.urlopen(req, timeout)
        if req.full_url.endswith("/issueLink") and b"CBRD-2" in req.data:
            raise make_http_error(400)
        return resp

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(SystemExit) as exc:
        main([
            "create", "--project", "CBRD", "--type", "Task", "--summary", "t",
            "--link-relates", "CBRD-1", "--link-blocks", "CBRD-2", "--link-blocks", "CBRD-3",
            "--no-createmeta", "--yes", "--output", "json",
        ])
    assert exc.value.code == 5
    out = capsys.readouterr()
    result = json.loads(out.out)
    assert result["key"] == "CBRD-999"
    assert result["url"] == "https://jira.cubrid.org/browse/CBRD-999"
    assert "link_error" in result
    assert result["links_created"] == [{"type": "Relates", "to": "CBRD-1"}]
    assert result["links_unsent"] == [
        {"type": "Blocks", "to": "CBRD-2"}, {"type": "Blocks", "to": "CBRD-3"},
    ]
    assert "cubrid-jira link CBRD-999 --type Relates --to CBRD-1" not in out.err
    assert "cubrid-jira link CBRD-999 --type Blocks --to CBRD-2 --yes" in out.err
    assert "cubrid-jira link CBRD-999 --type Blocks --to CBRD-3 --yes" in out.err
    assert [(r.method, r.url.rsplit("/", 1)[-1]) for r in fake_server.requests] == [
        ("POST", "issue"), ("POST", "issueLink"), ("POST", "issueLink"),
    ]


def test_create_without_priority_sends_no_put(fake_server, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    main([
        "create", "--project", "CBRD", "--type", "Task", "--summary", "t",
        "--no-createmeta", "--output", "json",
    ])
    reqs = json.loads(capsys.readouterr().out)["requests"]
    assert [r["method"] for r in reqs] == ["POST"]


@pytest.mark.parametrize("write_flags", [[], ["--yes", "--dry-run"]])
def test_create_subtask_dry_run_records_parent_without_field_lookup(
    fake_server, tmp_path, capsys, monkeypatch, write_flags
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    parent_cache = tmp_path / "CBRD-27193.md"
    parent_cache.write_text("cached parent")

    main([
        "create", "--project", "CBRD", "--type", "Sub-task",
        "--parent", "CBRD-27193", "--summary", "CLI parent dry-run reproduction",
        "--no-createmeta", "--output", "json", *write_flags,
    ])

    assert json.loads(capsys.readouterr().out) == {
        "dry_run": True,
        "requests": [{
            "method": "POST",
            "url": "https://jira.cubrid.org/rest/api/2/issue",
            "body": {"fields": {
                "project": {"key": "CBRD"},
                "issuetype": {"name": "Sub-task"},
                "summary": "CLI parent dry-run reproduction",
                "parent": {"key": "CBRD-27193"},
            }},
        }],
    }
    assert fake_server.requests == []
    assert parent_cache.read_text() == "cached parent"


@pytest.mark.parametrize("write_flags", [[], ["--yes"]])
@pytest.mark.parametrize("parent_args", [
    [], ["--parent", ""], ["--parent", "bad-key"],
    ["--parent", "CBRD-27193junk"], ["--parent", '{"key":"CBRD-27193"}'],
])
def test_create_subtask_requires_valid_parent_before_any_request(
    fake_server, tmp_path, capsys, monkeypatch, parent_args, write_flags
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    with pytest.raises(SystemExit) as exc:
        main([
            "create", "--project", "CBRD", "--type", "Sub-task",
            "--summary", "x", "--field", 'QA Scenario={"value":"Required"}',
            "--output", "json", *parent_args, *write_flags,
        ])

    assert exc.value.code == 1
    out = capsys.readouterr()
    assert out.out == ""
    assert "--parent" in out.err
    assert "CBRD-27193" in out.err
    assert fake_server.requests == []


@pytest.mark.parametrize("write_flags", [[], ["--yes"]])
def test_create_subtask_rejects_conflicting_field_parent_without_mutation(
    fake_server, tmp_path, capsys, monkeypatch, write_flags
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "CBRD-1.md").write_text("first parent")
    (tmp_path / "CBRD-2.md").write_text("second parent")
    fake_server.route("GET", "/rest/api/2/field", response=[{
        "id": "parent", "name": "Parent", "custom": False,
    }])

    with pytest.raises(SystemExit) as exc:
        main([
            "create", "--project", "CBRD", "--type", "Sub-task",
            "--parent", "CBRD-1", "--summary", "x",
            "--field", 'Parent={"key":"CBRD-2"}', "--no-createmeta", "--output", "json", *write_flags,
        ])

    assert exc.value.code == 1
    out = capsys.readouterr()
    assert out.out == ""
    assert "--parent" in out.err and "--field" in out.err
    assert "conflict" in out.err.lower()
    assert [r.method for r in fake_server.requests] == ["GET"]
    assert (tmp_path / "CBRD-1.md").read_text() == "first parent"
    assert (tmp_path / "CBRD-2.md").read_text() == "second parent"


def test_create_subtask_live_posts_parent_and_invalidates_selected_server_cache(
    fake_server, tmp_path, capsys, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    server_cache = tmp_path / "jira.cubrid.com"
    server_cache.mkdir()
    parent_cache = server_cache / "RND-27193.md"
    parent_cache.write_text("stale children")
    (server_cache / "RND-27193-old.json").write_text("{}")
    (server_cache / "RND-271930.md").write_text("unrelated issue")
    (tmp_path / "RND-27193.md").write_text("other server parent")
    fake_server.route("GET", "/rest/api/2/field", response=[{
        "id": "customfield_210565", "name": "QA Scenario", "custom": True,
    }])
    fake_server.route("POST", "/rest/api/2/issue", response={
        "id": "999", "key": "RND-999",
        "self": "http://jira.cubrid.com/rest/api/2/issue/999",
    })
    fake_server.route(
        "GET", "/rest/api/2/issue/RND-999?expand=renderedFields",
        response={"key": "RND-999", "fields": {
            "summary": "child", "parent": {"key": "RND-27193"},
        }},
    )

    argv = [
        "create", "--project", "RND", "--type", "Sub-task",
        "--parent", "RND-27193", "--summary", "child",
        "--field", 'QA Scenario={"value":"Required"}',
        "--server", "http://jira.cubrid.com", "--no-createmeta", "--output", "json",
    ]
    main(argv)
    plan = json.loads(capsys.readouterr().out)
    assert parent_cache.read_text() == "stale children"

    main([*argv, "--yes"])
    result = json.loads(capsys.readouterr().out)
    post = next(r for r in fake_server.requests if r.method == "POST")
    fields = json.loads(post.body)["fields"]
    assert fields == plan["requests"][0]["body"]["fields"]
    assert fields["parent"] == {"key": "RND-27193"}
    assert fields["issuetype"] == {"name": "Sub-task"}
    assert fields["customfield_210565"] == {"value": "Required"}
    assert result == {
        "key": "RND-999", "id": "999",
        "self": "http://jira.cubrid.com/rest/api/2/issue/999",
        "url": "http://jira.cubrid.com/browse/RND-999",
    }
    assert all(r.url.startswith("http://jira.cubrid.com/") for r in fake_server.requests)
    assert len([r for r in fake_server.requests if r.url.endswith("/field")]) == 1
    assert (server_cache / "RND-999.md").exists()
    assert not parent_cache.exists()
    assert not (server_cache / "RND-27193-old.json").exists()
    assert (server_cache / "RND-271930.md").read_text() == "unrelated issue"
    assert (tmp_path / "RND-27193.md").read_text() == "other server parent"


def test_create_subtask_rejected_post_keeps_parent_cache(
    fake_server, tmp_path, capsys, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    parent_cache = tmp_path / "CBRD-27193.md"
    parent_cache.write_text("cached parent")
    fake_server.route("POST", "/rest/api/2/issue", raise_=make_http_error(400))

    with pytest.raises(SystemExit) as exc:
        main([
            "create", "--project", "CBRD", "--type", "Sub-task",
            "--parent", "CBRD-27193", "--summary", "x", "--no-createmeta", "--yes", "--output", "json",
        ])

    assert exc.value.code == 5
    assert capsys.readouterr().out == ""
    assert parent_cache.read_text() == "cached parent"
    assert len(fake_server.requests) == 1


@pytest.mark.parametrize("failure", ["missing-key", "refresh", "link"])
def test_create_subtask_success_invalidates_parent_despite_followup_failure(
    fake_server, tmp_path, capsys, monkeypatch, failure
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    parent_cache = tmp_path / "CBRD-27193.md"
    parent_cache.write_text("stale children")
    response = {} if failure == "missing-key" else {"key": "CBRD-999"}
    fake_server.route("POST", "/rest/api/2/issue", response=response)
    argv = [
        "create", "--project", "CBRD", "--type", "Sub-task",
        "--parent", "CBRD-27193", "--summary", "x", "--no-createmeta", "--yes", "--output", "json",
    ]
    if failure == "link":
        fake_server.route("POST", "/rest/api/2/issueLink", raise_=make_http_error(400))
        with pytest.raises(SystemExit) as exc:
            main([*argv, "--link-relates", "CBRD-1"])
        assert exc.value.code == 5
        out = capsys.readouterr()
        assert json.loads(out.out)["key"] == "CBRD-999"
        assert "CBRD-999" in out.err
    else:
        if failure == "refresh":
            fake_server.route(
                "GET", "/rest/api/2/issue/CBRD-999?expand=renderedFields",
                raise_=make_http_error(500),
            )
        main(argv)
        result = json.loads(capsys.readouterr().out)
        if failure == "refresh":
            assert result["key"] == "CBRD-999"
            assert len(fake_server.requests) == 2

    assert not parent_cache.exists()


def test_create_live_posts_and_caches(fake_server, tmp_path, monkeypatch):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    # The create POST returns the new key.
    fake_server.route("POST", "/rest/api/2/issue", response={"id": "1", "key": "CBRD-999"})
    # After create we re-fetch via fetcher.fetch_issue (separate code path
    # using urllib too — also via our fake server).
    fake_server.route(
        "GET", "/rest/api/2/issue/CBRD-999?expand=renderedFields",
        response={"key": "CBRD-999", "fields": {"summary": "hello"}},
    )
    main([
        "create",
        "--project", "CBRD", "--type", "Bug", "--summary", "hello",
        "--no-createmeta", "--yes",
    ])
    # POST then GET.
    methods_paths = [(r.method, r.url) for r in fake_server.requests]
    assert ("POST", "https://jira.cubrid.org/rest/api/2/issue") in methods_paths
    assert any(
        m == "GET" and "/rest/api/2/issue/CBRD-999" in u
        for m, u in methods_paths
    )
    # Cache file was written.
    assert (tmp_path / "CBRD-999.md").exists()


def test_create_refreshes_selected_server_and_isolates_its_cache(
    fake_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "POST", "/rest/api/2/issue", response={"id": "1", "key": "RND-999"}
    )
    fake_server.route(
        "GET", "/rest/api/2/issue/RND-999?expand=renderedFields",
        response={"key": "RND-999", "fields": {"summary": "hello"}},
    )

    main([
        "create", "--project", "RND", "--type", "Bug", "--summary", "hello",
        "--server", "http://jira.cubrid.com", "--no-createmeta", "--yes",
    ])

    assert all(
        request.url.startswith("http://jira.cubrid.com/")
        for request in fake_server.requests
    )
    cached = tmp_path / "jira.cubrid.com" / "RND-999.md"
    assert cached.exists()
    assert "http://jira.cubrid.com/browse/RND-999" in cached.read_text()


def test_create_description_spaces_jira_markup_next_to_korean(
    fake_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("POST", "/rest/api/2/issue", response={"id": "1", "key": "CBRD-999"})
    fake_server.route(
        "GET", "/rest/api/2/issue/CBRD-999?expand=renderedFields",
        response={"key": "CBRD-999", "fields": {"summary": "hello"}},
    )
    body_file = tmp_path / "body.txt"
    body_file.write_text("주 회귀: {{xlocator_fetch_all}}의 값")

    main([
        "create",
        "--project", "CBRD", "--type", "Bug", "--summary", "hello",
        "--description-file", str(body_file),
        "--from", "jira",
        "--no-createmeta",
        "--yes",
    ])

    rec = fake_server.requests[0]
    assert json.loads(rec.body.decode())["fields"]["description"] == (
        "주 회귀: {{xlocator_fetch_all}} 의 값"
    )


def test_create_description_defaults_to_markdown_conversion(
    fake_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("POST", "/rest/api/2/issue", response={"id": "1", "key": "CBRD-999"})
    fake_server.route(
        "GET", "/rest/api/2/issue/CBRD-999?expand=renderedFields",
        response={"key": "CBRD-999", "fields": {"summary": "hello"}},
    )
    seen = {}

    def convert(text: str) -> str:
        seen["text"] = text
        return "h1. Title\n{{code}}\n"

    monkeypatch.setattr("cubrid_jira.cli.markdown_to_jira_body", convert)
    body_file = tmp_path / "body.md"
    body_file.write_text("# Title\n\n`code`\n")

    main([
        "create",
        "--project", "CBRD", "--type", "Bug", "--summary", "hello",
        "--description-file", str(body_file),
        "--no-createmeta",
        "--yes",
    ])

    assert seen["text"] == "# Title\n\n`code`\n"
    rec = fake_server.requests[0]
    assert json.loads(rec.body.decode())["fields"]["description"] == (
        "h1. Title\n{{code}}\n"
    )


def test_create_with_links_dry_run_uses_placeholder(fake_server, capsys, tmp_path, monkeypatch):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    main([
        "create",
        "--project", "CBRD", "--type", "Bug", "--summary", "x",
        "--link-relates", "CBRD-1",
        "--link-blocks", "CBRD-2",
        "--no-createmeta",
    ])
    out = capsys.readouterr()
    # All three bodies print to stdout in dry-run mode.
    assert out.out.count("DRY RUN") == 0  # banner is on stderr
    assert out.err.count("DRY RUN") == 3
    assert "<new-issue-key>" in out.out
    assert '"key": "CBRD-1"' in out.out
    assert '"key": "CBRD-2"' in out.out
    assert '"name": "Relates"' in out.out
    assert '"name": "Blocks"' in out.out


# --------------------------------------------------------------------------- #
# comment
# --------------------------------------------------------------------------- #

def test_comment_invalidates_cache_after_live_post(fake_server, tmp_path, monkeypatch):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "CBRD-5.md").write_text("stale cache")
    fake_server.route("POST", "/rest/api/2/issue/CBRD-5/comment", response={"id": "1"})

    body_file = tmp_path / "note.md"
    body_file.write_text("a comment body")

    main(["comment", "CBRD-5", "--body-file", str(body_file), "--yes"])

    assert not (tmp_path / "CBRD-5.md").exists()
    rec = fake_server.requests[0]
    assert rec.method == "POST"
    assert rec.url.endswith("/rest/api/2/issue/CBRD-5/comment")
    assert json.loads(rec.body.decode()) == {"body": "a comment body"}


def test_comment_defaults_to_markdown_conversion(fake_server, tmp_path, monkeypatch):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("POST", "/rest/api/2/issue/CBRD-5/comment", response={"id": "1"})
    seen = {}

    def convert(text: str) -> str:
        seen["text"] = text
        return "h1. Title\n{{code}}\n{noformat}\nx\n{noformat}\n"

    monkeypatch.setattr("cubrid_jira.cli.markdown_to_jira_body", convert)
    body_file = tmp_path / "note.md"
    body_file.write_text("# Title\n\n`code`\n\n```text\nx\n```\n")

    main(["comment", "CBRD-5", "--body-file", str(body_file), "--yes"])

    assert seen["text"] == "# Title\n\n`code`\n\n```text\nx\n```\n"
    rec = fake_server.requests[0]
    assert json.loads(rec.body.decode()) == {
        "body": "h1. Title\n{{code}}\n{noformat}\nx\n{noformat}\n"
    }


def test_comment_markdown_conversion_error_exits_before_send(
    fake_server, tmp_path, monkeypatch, capsys
):
    def fail(_text: str) -> str:
        raise MarkdownConversionError("pandoc is not installed")

    monkeypatch.setattr("cubrid_jira.cli.markdown_to_jira_body", fail)
    body_file = tmp_path / "note.md"
    body_file.write_text("# Title\n")

    with pytest.raises(SystemExit) as exc:
        main(["comment", "CBRD-5", "--body-file", str(body_file), "--yes"])

    assert exc.value.code == 1
    assert "pandoc is not installed" in capsys.readouterr().err
    assert fake_server.requests == []


@pytest.mark.parametrize(
    "command",
    ("create", "comment", "comment-update", "update"),
)
def test_all_markdown_body_writes_reject_simple_tables_before_send(
    command, fake_server, tmp_path, monkeypatch, capsys
):
    body_file = tmp_path / "unsafe.md"
    body_file.write_text(
        "  ID   Content\n"
        "  ---- -------\n"
        "  N1   a cell that grew beyond its ruler\n",
        encoding="utf-8",
    )
    commands = {
        "create": [
            "create", "--project", "CBRD", "--type", "Bug",
            "--summary", "unsafe body", "--description-file", str(body_file),
            "--yes",
        ],
        "comment": [
            "comment", "CBRD-5", "--body-file", str(body_file), "--yes",
        ],
        "comment-update": [
            "comment-update", "CBRD-5", "--id", "1001",
            "--body-file", str(body_file), "--yes",
        ],
        "update": [
            "update", "CBRD-5", "--description-file", str(body_file),
            "--yes",
        ],
    }
    monkeypatch.setattr(
        "cubrid_jira.cli.markdown_to_jira_body",
        markdown.markdown_to_jira_body,
    )

    with pytest.raises(SystemExit) as exc:
        main(commands[command])

    assert exc.value.code == 1
    assert "unsafe Pandoc simple table at line 2" in capsys.readouterr().err
    assert fake_server.requests == []


@pytest.mark.skipif(not PANDOC_HAS_JIRA, reason="pandoc lacks Jira formats")
def test_update_preserves_code_block_crlf_bytes_from_body_file(
    fake_server, tmp_path, monkeypatch
):
    body_file = tmp_path / "patch.md"
    body_file.write_bytes(
        b"```cpp\r\n\tcontext\r\n+ added\r\n```\r\n"
    )
    expected_desc = (
        "{code:cpp}\n"
        "\tcontext\r\n"
        "+ added\r\n"
        "{code}\n"
    )
    fake_server.route("PUT", "/rest/api/2/issue/CBRD-5", response=None)
    fake_server.route(
        "GET",
        "/rest/api/2/issue/CBRD-5?fields=description,updated",
        response={"key": "CBRD-5", "fields": {"description": expected_desc, "updated": "2026-12-08T00:00:00.000+0000"}},
    )
    monkeypatch.setattr(
        "cubrid_jira.cli.markdown_to_jira_body",
        markdown.markdown_to_jira_body,
    )

    main([
        "update", "CBRD-5", "--description-file", str(body_file), "--yes",
    ])

    payload = json.loads(fake_server.requests[0].body.decode("utf-8"))
    assert payload["fields"]["description"] == expected_desc


def test_comment_spaces_jira_markup_next_to_korean(fake_server, tmp_path, monkeypatch):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("POST", "/rest/api/2/issue/CBRD-5/comment", response={"id": "1"})

    body_file = tmp_path / "note.txt"
    body_file.write_text("주 회귀: {{xlocator_fetch_all}}의 값과 한국*강조*값")

    main([
        "comment", "CBRD-5",
        "--body-file", str(body_file),
        "--from", "jira",
        "--yes",
    ])

    rec = fake_server.requests[0]
    assert json.loads(rec.body.decode()) == {
        "body": "주 회귀: {{xlocator_fetch_all}} 의 값과 한국 *강조* 값"
    }


def test_comment_dry_run_keeps_cache(fake_server, tmp_path, monkeypatch):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "CBRD-5.md").write_text("still here")
    body_file = tmp_path / "note.md"
    body_file.write_text("note")
    main(["comment", "CBRD-5", "--body-file", str(body_file)])
    assert (tmp_path / "CBRD-5.md").exists()
    assert fake_server.requests == []


# --------------------------------------------------------------------------- #
# comment-list / comment-update / comment-delete
# --------------------------------------------------------------------------- #

def _make_comments(n: int) -> list[dict]:
    return [
        {
            "id": str(1000 + i),
            "author": {"displayName": f"user{i}"},
            "created": f"2025-01-0{i + 1}T00:00:00.000+0000",
            "body": f"body number {i}",
        }
        for i in range(n)
    ]


def test_comment_list_returns_text_lines(fake_server, capsys):
    fake_server.route(
        "GET", "/rest/api/2/issue/CBRD-5/comment",
        response={"comments": _make_comments(3), "total": 3},
    )
    main(["comment-list", "CBRD-5"])
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.strip()]
    assert len(lines) == 3
    for i, line in enumerate(lines):
        assert str(1000 + i) in line
        assert f"body number {i}" in line


def test_comment_list_text_truncates_long_body(fake_server, capsys):
    long_body = "x" * 200
    fake_server.route(
        "GET", "/rest/api/2/issue/CBRD-5/comment",
        response={"comments": [{
            "id": "1001",
            "author": {"displayName": "u"},
            "created": "2025-01-01T00:00:00.000+0000",
            "body": long_body,
        }], "total": 1},
    )
    main(["comment-list", "CBRD-5"])
    out = capsys.readouterr().out
    assert "..." in out
    # The truncated chunk plus the ellipsis means the full 200-char body is NOT on the line.
    assert long_body not in out


def test_comment_list_json_shape(fake_server, capsys):
    fake_server.route(
        "GET", "/rest/api/2/issue/CBRD-5/comment",
        response={"comments": _make_comments(3), "total": 3},
    )
    main(["comment-list", "CBRD-5", "--output", "json"])
    out = capsys.readouterr().out.strip()
    body = json.loads(out)
    assert body["issue"] == "CBRD-5"
    assert body["total"] == 3
    assert len(body["comments"]) == 3
    # Full bodies preserved in JSON mode — agents need them.
    assert body["comments"][0]["body"] == "body number 0"
    assert body["comments"][0]["id"] == "1000"
    assert body["comments"][0]["author"] == "user0"
    assert body["comments"][0]["created"].startswith("2025-")


def test_comment_list_limit_keeps_most_recent(fake_server, capsys):
    fake_server.route(
        "GET", "/rest/api/2/issue/CBRD-5/comment",
        response={"comments": _make_comments(5), "total": 5},
    )
    main(["comment-list", "CBRD-5", "--limit", "2", "--output", "json"])
    body = json.loads(capsys.readouterr().out.strip())
    # Oldest-first input -> last 2 are the most recent.
    assert [c["id"] for c in body["comments"]] == ["1003", "1004"]
    # total is the server-reported total, NOT the limited count.
    assert body["total"] == 5


def test_comment_update_invalidates_cache_after_live_put(
    fake_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "CBRD-5.md").write_text("stale cache")
    fake_server.route(
        "PUT", "/rest/api/2/issue/CBRD-5/comment/1001",
        response={"id": "1001", "body": "updated"},
    )

    body_file = tmp_path / "newbody.md"
    body_file.write_text("edited comment body")

    main([
        "comment-update", "CBRD-5",
        "--id", "1001",
        "--body-file", str(body_file),
        "--yes",
    ])

    assert not (tmp_path / "CBRD-5.md").exists()
    rec = fake_server.requests[0]
    assert rec.method == "PUT"
    assert rec.url.endswith("/rest/api/2/issue/CBRD-5/comment/1001")
    assert json.loads(rec.body.decode()) == {"body": "edited comment body"}


def test_comment_update_defaults_to_markdown_conversion_from_stdin(
    fake_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "PUT", "/rest/api/2/issue/CBRD-5/comment/1001",
        response={"id": "1001", "body": "updated"},
    )
    seen = {}

    def convert(text: str) -> str:
        seen["text"] = text
        return "h1. Edited\n"

    monkeypatch.setattr("cubrid_jira.cli.markdown_to_jira_body", convert)
    monkeypatch.setattr("sys.stdin", io.StringIO("# Edited\n"))

    main([
        "comment-update", "CBRD-5",
        "--id", "1001",
        "--body-file", "-",
        "--yes",
    ])

    assert seen["text"] == "# Edited\n"
    rec = fake_server.requests[0]
    assert json.loads(rec.body.decode()) == {"body": "h1. Edited\n"}


def test_comment_update_spaces_jira_markup_next_to_korean(
    fake_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "PUT", "/rest/api/2/issue/CBRD-5/comment/1001",
        response={"id": "1001", "body": "updated"},
    )
    body_file = tmp_path / "newbody.txt"
    body_file.write_text("전체 {{X'..'}}로 출력")

    main([
        "comment-update", "CBRD-5",
        "--id", "1001",
        "--body-file", str(body_file),
        "--from", "jira",
        "--yes",
    ])

    rec = fake_server.requests[0]
    assert json.loads(rec.body.decode()) == {"body": "전체 {{X'..'}} 로 출력"}


def test_comment_update_dry_run_keeps_cache(fake_server, tmp_path, monkeypatch):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "CBRD-5.md").write_text("still here")
    body_file = tmp_path / "newbody.md"
    body_file.write_text("dry-run edit")
    main([
        "comment-update", "CBRD-5",
        "--id", "1001",
        "--body-file", str(body_file),
    ])
    assert (tmp_path / "CBRD-5.md").exists()
    assert fake_server.requests == []


def test_comment_delete_invalidates_cache_after_live(
    fake_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "CBRD-5.md").write_text("stale cache")
    fake_server.route(
        "DELETE", "/rest/api/2/issue/CBRD-5/comment/1001",
        response=None,  # 204 No Content
    )

    main([
        "comment-delete", "CBRD-5",
        "--id", "1001",
        "--yes",
    ])

    assert not (tmp_path / "CBRD-5.md").exists()
    rec = fake_server.requests[0]
    assert rec.method == "DELETE"
    assert rec.url.endswith("/rest/api/2/issue/CBRD-5/comment/1001")


def test_comment_delete_dry_run_does_not_send(fake_server, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "CBRD-5.md").write_text("still here")
    main(["comment-delete", "CBRD-5", "--id", "1001"])
    assert fake_server.requests == []
    assert (tmp_path / "CBRD-5.md").exists()
    err = capsys.readouterr().err
    assert "DRY RUN" in err


def test_comment_delete_prints_warning_before_yes(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "DELETE", "/rest/api/2/issue/CBRD-5/comment/1001",
        response=None,
    )
    main(["comment-delete", "CBRD-5", "--id", "1001", "--yes"])
    err = capsys.readouterr().err
    assert "About to DELETE comment 1001 on CBRD-5" in err


# --------------------------------------------------------------------------- #
# link
# --------------------------------------------------------------------------- #

def test_link_invalidates_both_sides(fake_server, tmp_path, monkeypatch):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "CBRD-1.md").write_text("a")
    (tmp_path / "CBRD-2.md").write_text("b")
    fake_server.route("POST", "/rest/api/2/issueLink", response={})

    main(["link", "CBRD-1", "--type", "Relates", "--to", "CBRD-2", "--yes"])

    assert not (tmp_path / "CBRD-1.md").exists()
    assert not (tmp_path / "CBRD-2.md").exists()
    rec = fake_server.requests[0]
    assert json.loads(rec.body.decode()) == {
        "type": {"name": "Relates"},
        "inwardIssue": {"key": "CBRD-1"},
        "outwardIssue": {"key": "CBRD-2"},
    }


def test_link_rejects_unknown_type(fake_server, capsys):
    with pytest.raises(SystemExit):
        main(["link", "CBRD-1", "--type", "Bogus", "--to", "CBRD-2", "--yes"])
    err = capsys.readouterr().err
    assert "Blocks" in err and "Relates" in err


# --------------------------------------------------------------------------- #
# transition
# --------------------------------------------------------------------------- #

def test_transition_resolves_by_name_then_posts(fake_server, tmp_path, monkeypatch):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "CBRD-7.md").write_text("stale")
    fake_server.route(
        "GET", TRANSITIONS_GET_CBRD_7,
        response={"transitions": [
            {"id": "11", "name": "Open"},
            {"id": "21", "name": "In Progress"},
        ]},
    )
    fake_server.route("POST", "/rest/api/2/issue/CBRD-7/transitions", response={})

    main(["transition", "CBRD-7", "--to", "in progress", "--yes"])

    # First call was the GET, second the POST with the resolved id.
    assert fake_server.requests[0].method == "GET"
    post = fake_server.requests[1]
    assert post.method == "POST"
    assert json.loads(post.body.decode()) == {"transition": {"id": "21"}}
    assert not (tmp_path / "CBRD-7.md").exists()


def test_transition_listing_when_no_to(fake_server, capsys):
    fake_server.route(
        "GET", TRANSITIONS_GET_CBRD_7,
        response={"transitions": [{"id": "11", "name": "Open"}]},
    )
    main(["transition", "CBRD-7"])
    out = capsys.readouterr().out
    assert "11: Open" in out


def test_transition_unknown_name_exits(fake_server, capsys):
    fake_server.route(
        "GET", TRANSITIONS_GET_CBRD_7,
        response={"transitions": [{"id": "11", "name": "Open"}]},
    )
    with pytest.raises(SystemExit):
        main(["transition", "CBRD-7", "--to", "Frobnicate", "--yes"])
    err = capsys.readouterr().err
    assert "No transition" in err


def _resolving_transitions() -> dict:
    """Open issue: a plain transition plus 'Bug Invalid' carrying a resolution."""
    return {"transitions": [
        {"id": "701", "name": "To Triage", "fields": {}},
        {"id": "721", "name": "Bug Invalid", "fields": {
            "resolution": {
                "required": True,
                "allowedValues": [
                    {"id": "1", "name": "Fixed"},
                    {"id": "7", "name": "Not a bug"},
                    {"id": "10", "name": "Won't Fix"},
                    {"id": "2", "name": "Won't Fix_Bug"},
                ],
            },
        }},
    ]}


def test_transition_sends_chosen_resolution_by_id(fake_server, tmp_path, monkeypatch):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("GET", TRANSITIONS_GET_CBRD_7, response=_resolving_transitions())
    fake_server.route("POST", "/rest/api/2/issue/CBRD-7/transitions", response={})

    main([
        "transition", "CBRD-7", "--to", "bug invalid",
        "--resolution", "NOT A BUG", "--yes",
    ])

    assert fake_server.requests[0].url.endswith("?expand=transitions.fields")
    post = fake_server.requests[1]
    assert json.loads(post.body.decode()) == {
        "transition": {"id": "721"},
        "fields": {"resolution": {"id": "7"}},
    }


def test_transition_resolution_match_is_exact_not_prefix(fake_server, tmp_path, monkeypatch):
    # "Won't Fix" must not match "Won't Fix_Bug" (id 2).
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("GET", TRANSITIONS_GET_CBRD_7, response=_resolving_transitions())
    fake_server.route("POST", "/rest/api/2/issue/CBRD-7/transitions", response={})

    main([
        "transition", "CBRD-7", "--to", "Bug Invalid",
        "--resolution", "Won't Fix", "--yes",
    ])

    body = json.loads(fake_server.requests[1].body.decode())
    assert body["fields"] == {"resolution": {"id": "10"}}


def test_transition_missing_resolution_exits_in_dry_run(fake_server, capsys):
    fake_server.route("GET", TRANSITIONS_GET_CBRD_7, response=_resolving_transitions())

    with pytest.raises(SystemExit) as exc:
        main(["transition", "CBRD-7", "--to", "Bug Invalid"])  # dry-run default

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "--resolution" in err
    assert "'Not a bug'" in err and "'Fixed'" in err
    assert [r.method for r in fake_server.requests] == ["GET"]  # nothing POSTed


def test_transition_optional_resolution_field_still_requires_flag(fake_server, capsys):
    transitions = _resolving_transitions()
    transitions["transitions"][1]["fields"]["resolution"]["required"] = False
    fake_server.route("GET", TRANSITIONS_GET_CBRD_7, response=transitions)

    with pytest.raises(SystemExit) as exc:
        main(["transition", "CBRD-7", "--to", "Bug Invalid", "--yes"])

    assert exc.value.code == 1
    assert [r.method for r in fake_server.requests] == ["GET"]


def test_transition_unknown_resolution_exits_with_allowed_names(fake_server, capsys):
    fake_server.route("GET", TRANSITIONS_GET_CBRD_7, response=_resolving_transitions())

    with pytest.raises(SystemExit) as exc:
        main([
            "transition", "CBRD-7", "--to", "Bug Invalid",
            "--resolution", "Bogus", "--yes",
        ])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "'Bogus'" in err and "'Not a bug'" in err
    assert [r.method for r in fake_server.requests] == ["GET"]


def test_transition_resolution_on_transition_without_field_exits(fake_server, capsys):
    fake_server.route("GET", TRANSITIONS_GET_CBRD_7, response=_resolving_transitions())

    with pytest.raises(SystemExit) as exc:
        main([
            "transition", "CBRD-7", "--to", "To Triage",
            "--resolution", "Fixed", "--yes",
        ])

    assert exc.value.code == 1
    assert "no resolution field" in capsys.readouterr().err
    assert [r.method for r in fake_server.requests] == ["GET"]


def test_transition_resolution_without_to_exits(fake_server, capsys):
    fake_server.route("GET", TRANSITIONS_GET_CBRD_7, response=_resolving_transitions())

    with pytest.raises(SystemExit) as exc:
        main(["transition", "CBRD-7", "--resolution", "Fixed"])

    assert exc.value.code == 1
    assert "--to" in capsys.readouterr().err


def test_transition_dry_run_text_shows_resolution(fake_server, capsys):
    fake_server.route("GET", TRANSITIONS_GET_CBRD_7, response=_resolving_transitions())

    main(["transition", "CBRD-7", "--to", "Bug Invalid", "--resolution", "Not a bug"])

    captured = capsys.readouterr()
    assert "Resolution: Not a bug (id 7)" in captured.err
    assert json.loads(captured.out) == {
        "transition": {"id": "721"},
        "fields": {"resolution": {"id": "7"}},
    }
    assert [r.method for r in fake_server.requests] == ["GET"]  # dry-run: no POST


def test_transition_listing_shows_resolution_names(fake_server, capsys):
    fake_server.route("GET", TRANSITIONS_GET_CBRD_7, response=_resolving_transitions())

    main(["transition", "CBRD-7"])

    out = capsys.readouterr().out
    assert "701: To Triage" in out and "701: To Triage  [" not in out
    bug_invalid = next(line for line in out.splitlines() if "721: Bug Invalid" in line)
    assert "resolution (required)" in bug_invalid
    assert "'Not a bug'" in bug_invalid


# --------------------------------------------------------------------------- #
# assign
# --------------------------------------------------------------------------- #

def test_assign_user(fake_server, tmp_path, monkeypatch):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "CBRD-3.md").write_text("a")
    fake_server.route("PUT", "/rest/api/2/issue/CBRD-3/assignee", response=None)
    main(["assign", "CBRD-3", "--to", "vimkim", "--yes"])
    rec = fake_server.requests[0]
    assert rec.method == "PUT"
    assert json.loads(rec.body.decode()) == {"name": "vimkim"}
    assert not (tmp_path / "CBRD-3.md").exists()


def test_assign_unassign_sends_null(fake_server, tmp_path, monkeypatch):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("PUT", "/rest/api/2/issue/CBRD-3/assignee", response=None)
    main(["assign", "CBRD-3", "--to", "", "--yes"])
    rec = fake_server.requests[0]
    assert json.loads(rec.body.decode()) == {"name": None}


# --------------------------------------------------------------------------- #
# update
# --------------------------------------------------------------------------- #

def test_update_description_invalidates_cache_after_live_put(
    fake_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "CBRD-9.md").write_text("stale cache")
    fake_server.route("PUT", "/rest/api/2/issue/CBRD-9", response=None)
    fake_server.route(
        "GET",
        "/rest/api/2/issue/CBRD-9?fields=description,updated",
        response={"key": "CBRD-9", "fields": {"description": "new description body", "updated": "2026-12-08"}},
    )

    body_file = tmp_path / "body.md"
    body_file.write_text("new description body")

    main(["update", "CBRD-9", "--description-file", str(body_file), "--yes"])

    assert not (tmp_path / "CBRD-9.md").exists()
    rec = fake_server.requests[0]
    assert rec.method == "PUT"
    assert rec.url.endswith("/rest/api/2/issue/CBRD-9")
    assert json.loads(rec.body.decode()) == {
        "fields": {"description": "new description body"}
    }


def test_update_description_defaults_to_markdown_conversion(
    fake_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("PUT", "/rest/api/2/issue/CBRD-9", response=None)
    fake_server.route(
        "GET",
        "/rest/api/2/issue/CBRD-9?fields=description,updated",
        response={"key": "CBRD-9", "fields": {"description": "h1. New body\n", "updated": "2026-12-08"}},
    )
    seen = {}

    def convert(text: str) -> str:
        seen["text"] = text
        return "h1. New body\n"

    monkeypatch.setattr("cubrid_jira.cli.markdown_to_jira_body", convert)
    body_file = tmp_path / "body.md"
    body_file.write_text("# New body\n")

    main(["update", "CBRD-9", "--description-file", str(body_file), "--yes"])

    assert seen["text"] == "# New body\n"
    rec = fake_server.requests[0]
    assert json.loads(rec.body.decode()) == {
        "fields": {"description": "h1. New body\n"}
    }


def test_update_description_spaces_jira_markup_next_to_korean(
    fake_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("PUT", "/rest/api/2/issue/CBRD-9", response=None)
    fake_server.route(
        "GET",
        "/rest/api/2/issue/CBRD-9?fields=description,updated",
        response={"key": "CBRD-9", "fields": {"description": "후속 항목 {{heap_next}} 의 처리", "updated": "2026-12-08"}},
    )
    body_file = tmp_path / "body.txt"
    body_file.write_text("후속 항목 {{heap_next}}의 처리")

    main([
        "update", "CBRD-9",
        "--description-file", str(body_file),
        "--from", "jira",
        "--yes",
    ])

    rec = fake_server.requests[0]
    assert json.loads(rec.body.decode()) == {
        "fields": {"description": "후속 항목 {{heap_next}} 의 처리"}
    }


def test_update_dry_run_keeps_cache(fake_server, tmp_path, monkeypatch):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "CBRD-9.md").write_text("still here")
    body_file = tmp_path / "body.md"
    body_file.write_text("x")
    main(["update", "CBRD-9", "--description-file", str(body_file)])
    assert (tmp_path / "CBRD-9.md").exists()
    assert fake_server.requests == []


def test_update_with_no_fields_exits_1(fake_server, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["update", "CBRD-9", "--yes"])
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "nothing to update" in err
    assert fake_server.requests == []


def test_update_summary_and_description_together(
    fake_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("PUT", "/rest/api/2/issue/CBRD-9", response=None)
    fake_server.route(
        "GET",
        "/rest/api/2/issue/CBRD-9?fields=description,updated",
        response={"key": "CBRD-9", "fields": {"description": "new body", "updated": "2026-12-08"}},
    )
    body_file = tmp_path / "body.md"
    body_file.write_text("new body")
    main([
        "update", "CBRD-9",
        "--summary", "fresh title",
        "--description-file", str(body_file),
        "--yes",
    ])
    rec = fake_server.requests[0]
    assert json.loads(rec.body.decode()) == {
        "fields": {"summary": "fresh title", "description": "new body"}
    }


def test_update_labels_replace_semantics(fake_server, tmp_path, monkeypatch):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("PUT", "/rest/api/2/issue/CBRD-9", response=None)
    main([
        "update", "CBRD-9",
        "--label", "alpha", "--label", "beta",
        "--yes",
    ])
    rec = fake_server.requests[0]
    assert json.loads(rec.body.decode()) == {
        "fields": {"labels": ["alpha", "beta"]}
    }


# --------------------------------------------------------------------------- #
# --field FIELD=VALUE (custom-field support)
# --------------------------------------------------------------------------- #

def test_create_with_raw_customfield_id_skips_lookup(
    fake_server, tmp_path, monkeypatch, capsys
):
    """Passing a raw customfield_NNN id must NOT trigger /rest/api/2/field."""
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    main([
        "create",
        "--project", "CBRD", "--type", "Bug", "--summary", "x",
        "--field", "customfield_210565=N/A",
        "--no-createmeta",
    ])
    # No requests at all in dry-run.
    assert fake_server.requests == []
    # Field map cache file must not have been created — no lookup happened.
    assert not (tmp_path / "field-map.json").exists()
    body = json.loads(capsys.readouterr().out)
    assert body["fields"]["customfield_210565"] == "N/A"


def test_create_with_field_name_fetches_and_caches_map(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "GET", "/rest/api/2/field",
        response=[
            {"id": "customfield_210565", "name": "QA Scenario", "custom": True},
            {"id": "customfield_210566", "name": "Other Field", "custom": True},
            {"id": "summary", "name": "Summary", "custom": False},
        ],
    )
    main([
        "create",
        "--project", "CBRD", "--type", "Bug", "--summary", "x",
        "--field", "QA Scenario=Not applicable; analysis ticket",
        "--no-createmeta",
    ])
    # GET happened (always-execute even in dry-run); no POST yet.
    methods = [r.method for r in fake_server.requests]
    assert methods == ["GET"]

    # Cache file written and round-trips.
    map_file = tmp_path / "field-map.json"
    assert map_file.exists()
    cached = json.loads(map_file.read_text())
    assert cached["QA Scenario"] == ["customfield_210565"]

    # Dry-run body printed to stdout contains the resolved id.
    body = json.loads(capsys.readouterr().out)
    assert body["fields"]["customfield_210565"] == "Not applicable; analysis ticket"


def test_create_with_field_name_isolates_alternate_server_map(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "GET", "/rest/api/2/field",
        response=[
            {"id": "customfield_999", "name": "QA Scenario", "custom": True},
        ],
    )

    main([
        "create", "--project", "RND", "--type", "Bug", "--summary", "x",
        "--field", "QA Scenario=alternate",
        "--server", "http://jira.cubrid.com",
        "--no-createmeta",
    ])

    assert fake_server.requests[0].url == "http://jira.cubrid.com/rest/api/2/field"
    map_file = tmp_path / "jira.cubrid.com" / "field-map.json"
    assert json.loads(map_file.read_text())["QA Scenario"] == ["customfield_999"]
    assert not (tmp_path / "field-map.json").exists()
    assert json.loads(capsys.readouterr().out)["fields"]["customfield_999"] == (
        "alternate"
    )


def test_create_with_field_name_uses_cache_on_second_call(
    fake_server, tmp_path, monkeypatch
):
    """A cached name->id map must short-circuit /rest/api/2/field."""
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "field-map.json").write_text(json.dumps({
        "QA Scenario": ["customfield_210565"],
    }))
    main([
        "create",
        "--project", "CBRD", "--type", "Bug", "--summary", "x",
        "--field", "QA Scenario=cached value",
        "--no-createmeta",
    ])
    # No /rest/api/2/field GET because the cache hit covered every name.
    assert fake_server.requests == []


def test_create_field_ambiguous_name_errors(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "GET", "/rest/api/2/field",
        response=[
            {"id": "customfield_1", "name": "QA Scenario", "custom": True},
            {"id": "customfield_2", "name": "QA Scenario", "custom": True},
        ],
    )
    with pytest.raises(SystemExit) as exc:
        main([
            "create",
            "--project", "CBRD", "--type", "Bug", "--summary", "x",
            "--field", "QA Scenario=val",
            "--no-createmeta",
        ])
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "ambiguous" in err
    assert "customfield_1" in err  # both ids surfaced in the hint


def test_create_field_unknown_name_errors(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "GET", "/rest/api/2/field",
        response=[{"id": "customfield_1", "name": "Something Else"}],
    )
    with pytest.raises(SystemExit) as exc:
        main([
            "create",
            "--project", "CBRD", "--type", "Bug", "--summary", "x",
            "--field", "QA Scenario=val",
            "--no-createmeta",
        ])
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "unknown" in err.lower()
    assert "QA Scenario" in err


def test_create_field_malformed_spec_errors(fake_server, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    with pytest.raises(SystemExit):
        main([
            "create",
            "--project", "CBRD", "--type", "Bug", "--summary", "x",
            "--field", "no-equals-sign-here",
        ])
    err = capsys.readouterr().err
    assert "FIELD=VALUE" in err


def test_create_field_repeatable(fake_server, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    main([
        "create",
        "--project", "CBRD", "--type", "Bug", "--summary", "x",
        "--field", "customfield_1=a",
        "--field", "customfield_2=b",
        "--no-createmeta",
    ])
    body = json.loads(capsys.readouterr().out)
    assert body["fields"]["customfield_1"] == "a"
    assert body["fields"]["customfield_2"] == "b"


def test_create_live_with_field_sends_resolved_payload(
    fake_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "field-map.json").write_text(json.dumps({
        "QA Scenario": ["customfield_210565"],
    }))
    fake_server.route(
        "POST", "/rest/api/2/issue",
        response={"id": "1", "key": "CBRD-999"},
    )
    fake_server.route(
        "GET", "/rest/api/2/issue/CBRD-999?expand=renderedFields",
        response={"key": "CBRD-999", "fields": {"summary": "x"}},
    )
    main([
        "create",
        "--project", "CBRD", "--type", "Bug", "--summary", "x",
        "--field", "QA Scenario=actual qa text",
        "--no-createmeta",
        "--yes",
    ])
    post = next(r for r in fake_server.requests if r.method == "POST")
    body = json.loads(post.body.decode())
    assert body["fields"]["customfield_210565"] == "actual qa text"


def test_update_with_field_only_succeeds(fake_server, tmp_path, monkeypatch):
    """`--field` alone is a valid update payload — no other field flags needed."""
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("PUT", "/rest/api/2/issue/CBRD-9", response=None)
    main([
        "update", "CBRD-9",
        "--field", "customfield_210565=updated",
        "--yes",
    ])
    rec = next(r for r in fake_server.requests if r.method == "PUT")
    assert json.loads(rec.body.decode()) == {
        "fields": {"customfield_210565": "updated"}
    }


def test_update_field_and_standard_together(fake_server, tmp_path, monkeypatch):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("PUT", "/rest/api/2/issue/CBRD-9", response=None)
    main([
        "update", "CBRD-9",
        "--summary", "new title",
        "--field", "customfield_1=v",
        "--yes",
    ])
    rec = next(r for r in fake_server.requests if r.method == "PUT")
    assert json.loads(rec.body.decode()) == {
        "fields": {"summary": "new title", "customfield_1": "v"}
    }


def test_update_error_message_mentions_field(fake_server, capsys):
    """The 'nothing to update' hint should advertise --field too."""
    with pytest.raises(SystemExit):
        main(["update", "CBRD-9", "--yes"])
    err = capsys.readouterr().err
    assert "--field" in err


def test_create_field_json_value_is_decoded_for_select(
    fake_server, tmp_path, monkeypatch
):
    """Single-select fields (e.g. CUBRID's QA Scenario) need {"value": "..."}.

    Verifies the JSON-decode path: --field 'X={"value":"Y"}' must serialise
    as {"X": {"value": "Y"}} in the POST body, not the literal string.
    """
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "field-map.json").write_text(json.dumps({
        "QA Scenario": ["customfield_210565"],
    }))
    fake_server.route(
        "POST", "/rest/api/2/issue",
        response={"id": "1", "key": "CBRD-999"},
    )
    fake_server.route(
        "GET", "/rest/api/2/issue/CBRD-999?expand=renderedFields",
        response={"key": "CBRD-999", "fields": {"summary": "x"}},
    )
    main([
        "create",
        "--project", "CBRD", "--type", "Task", "--summary", "x",
        "--field", 'QA Scenario={"value":"Not Required"}',
        "--no-createmeta",
        "--yes",
    ])
    post = next(r for r in fake_server.requests if r.method == "POST")
    body = json.loads(post.body.decode())
    assert body["fields"]["customfield_210565"] == {"value": "Not Required"}


def test_create_field_malformed_json_value_errors(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    with pytest.raises(SystemExit):
        main([
            "create",
            "--project", "CBRD", "--type", "Bug", "--summary", "x",
            "--field", 'customfield_1={"value": broken',
        ])
    err = capsys.readouterr().err
    assert "JSON" in err


@pytest.mark.parametrize("live", [True, False])
def test_write_refuses_body_whose_markup_still_touches_korean(
    fake_server, tmp_path, monkeypatch, capsys, live
):
    # Simulate a normalizer gap: the converted body keeps "}}" against Hangul.
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    monkeypatch.setattr(
        "cubrid_jira.cli.markdown_to_jira_body",
        lambda text: "정상\n* *{{REC_HOME}}이 아닌 행.*\n",
    )
    body_file = tmp_path / "body.md"
    body_file.write_text("ignored")

    with pytest.raises(SystemExit) as exc:
        main([
            "comment-update", "CBRD-5", "--id", "1001",
            "--body-file", str(body_file),
            *(["--yes"] if live else []),
        ])

    assert exc.value.code == 1
    assert fake_server.requests == []
    err = capsys.readouterr().err
    assert "line 2, col 14: * *{{REC_HOME}}이 아닌 행.*" in err
    assert "Refusing to send" in err


# --------------------------------------------------------------------------- #
# --affects-version (Correct Error rule & 11.5 -> guava normalization)
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("live", [False, True])
def test_create_correct_error_requires_affects_version_for_cbrd(
    fake_server, tmp_path, monkeypatch, capsys, live
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    with pytest.raises(SystemExit) as exc:
        main([
            "create",
            "--project", "CBRD",
            "--type", "Correct Error",
            "--summary", "missing affects version",
            "--no-createmeta",
            *(["--yes"] if live else []),
        ])
    assert exc.value.code == 1
    assert fake_server.requests == []
    err = capsys.readouterr().err
    assert "Affects Version/s is required for Correct Error issues in CBRD" in err
    assert "--affects-version guava" in err


@pytest.mark.parametrize("project", ["APIS", "TOOLS"])
def test_create_correct_error_exempts_apis_and_tools_from_affects_version(
    fake_server, tmp_path, monkeypatch, capsys, project
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    main([
        "create",
        "--project", project,
        "--type", "Correct Error",
        "--summary", "latest release only",
        "--no-createmeta",
    ])
    body = json.loads(capsys.readouterr().out)
    assert "versions" not in body["fields"]


def test_create_task_without_affects_version_succeeds(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    main([
        "create",
        "--project", "CBRD",
        "--type", "Task",
        "--summary", "non-bug task",
        "--no-createmeta",
    ])
    body = json.loads(capsys.readouterr().out)
    assert "versions" not in body["fields"]


def test_create_correct_error_normalizes_11_5_to_guava(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    main([
        "create",
        "--project", "CBRD",
        "--type", "Correct Error",
        "--summary", "11.5 crash",
        "--affects-version", "11.5",
        "--affects-version", "guava",
        "--no-createmeta",
    ])
    out = capsys.readouterr()
    assert "normalized Affects Version '11.5' -> 'guava'" in out.err
    body = json.loads(out.out)
    assert body["fields"]["versions"] == [{"name": "guava"}]


def test_create_correct_error_accepts_field_affects_versions_and_rejects_conflict(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "field-map.json").write_text(json.dumps({
        "Affects Version/s": ["versions"],
    }))
    main([
        "create",
        "--project", "CBRD",
        "--type", "Correct Error",
        "--summary", "via --field",
        "--field", 'Affects Version/s=[{"name":"guava"}]',
        "--no-createmeta",
    ])
    body = json.loads(capsys.readouterr().out)
    assert body["fields"]["versions"] == [{"name": "guava"}]

    with pytest.raises(SystemExit) as exc:
        main([
            "create",
            "--project", "CBRD",
            "--type", "Correct Error",
            "--summary", "conflict",
            "--affects-version", "guava",
            "--field", 'Affects Version/s=[{"name":"guava"}]',
            "--no-createmeta",
        ])
    assert exc.value.code == 1
    assert "conflicts with --affects-version" in capsys.readouterr().err


def test_update_affects_version_sends_versions_payload(
    fake_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("PUT", "/rest/api/2/issue/CBRD-9", response=None)
    main([
        "update", "CBRD-9",
        "--affects-version", "11.5",
        "--affects-version", "11.4 Patch 7",
        "--yes",
    ])
    rec = next(r for r in fake_server.requests if r.method == "PUT")
    assert json.loads(rec.body.decode()) == {
        "fields": {"versions": [{"name": "guava"}, {"name": "11.4 Patch 7"}]}
    }


def test_transition_with_affects_version_sets_versions_when_supported(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "GET", TRANSITIONS_GET_CBRD_7,
        response={"transitions": [{
            "id": "801",
            "name": "Triage",
            "fields": {
                "versions": {"required": False, "allowedValues": [{"name": "guava"}]},
            },
        }]},
    )
    fake_server.route("POST", "/rest/api/2/issue/CBRD-7/transitions", response={})

    main([
        "transition", "CBRD-7",
        "--to", "Triage",
        "--affects-version", "11.5",
        "--yes",
        "--output", "json",
    ])
    post = next(r for r in fake_server.requests if r.method == "POST")
    assert json.loads(post.body.decode()) == {
        "transition": {"id": "801"},
        "fields": {"versions": [{"name": "guava"}]},
    }
    res = json.loads(capsys.readouterr().out)
    assert res["affects_versions"] == ["guava"]


def test_transition_with_affects_version_errors_when_screen_lacks_field(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "GET", TRANSITIONS_GET_CBRD_7,
        response={"transitions": [{"id": "801", "name": "Start Develop", "fields": {}}]},
    )
    with pytest.raises(SystemExit) as exc:
        main([
            "transition", "CBRD-7",
            "--to", "Start Develop",
            "--affects-version", "guava",
        ])
    assert exc.value.code == 1
    assert "has no Affects Version/s field" in capsys.readouterr().err
    assert [r.method for r in fake_server.requests] == ["GET"]


def test_format_issue_markdown_renders_affects_version():
    rendered = markdown.format_issue_markdown({
        "key": "CBRD-1",
        "fields": {
            "summary": "bug",
            "status": {"name": "Open"},
            "priority": {"name": "Major"},
            "issuetype": {"name": "Correct Error"},
            "versions": [{"name": "guava"}, {"name": "11.4 Patch 7"}],
            "fixVersions": [],
            "customfield_214134": [{"value": "Yes", "id": "214521"}],
            "created": "2026-11-27T00:00:00.000+0900",
            "updated": "2026-11-27T00:00:00.000+0900",
        },
    })
    assert "| Affects Version | guava, 11.4 Patch 7 |" in rendered
    assert "| Affects Later Versions | Yes |" in rendered

    without_later = markdown.format_issue_markdown({
        "key": "CBRD-2",
        "fields": {
            "summary": "bug2",
            "status": {"name": "Open"},
            "issuetype": {"name": "Correct Error"},
            "versions": [{"name": "guava"}],
            "customfield_214134": None,
        },
    })
    assert "Affects Later Versions" not in without_later


# --------------------------------------------------------------------------- #
# Affects Later Versions (customfield_214134)
# --------------------------------------------------------------------------- #

def test_create_affects_later_versions_valid_cbrd(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    main([
        "create",
        "--project", "CBRD",
        "--type", "Correct Error",
        "--summary", "since 11.3",
        "--affects-version", "11.3",
        "--affects-later-versions",
        "--no-createmeta",
    ])
    out = capsys.readouterr()
    assert "auto-expand Affects Version/s on save to: 11.3, 11.4, guava" in out.err
    body = json.loads(out.out)
    assert body["fields"]["versions"] == [{"name": "11.3"}]
    assert body["fields"]["customfield_214134"] == [{"value": "Yes"}]


@pytest.mark.parametrize("project", ["APIS", "TOOLS"])
def test_create_affects_later_versions_rejects_non_cbrd(
    fake_server, tmp_path, monkeypatch, capsys, project
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    with pytest.raises(SystemExit) as exc:
        main([
            "create",
            "--project", project,
            "--type", "Correct Error",
            "--summary", "non-cbrd",
            "--affects-version", "11.3",
            "--affects-later-versions",
            "--no-createmeta",
        ])
    assert exc.value.code == 1
    assert fake_server.requests == []
    assert "only supported in CBRD" in capsys.readouterr().err


@pytest.mark.parametrize("version", ["guava", "11.4 Patch 7", "10.1", "11.1"])
def test_create_affects_later_versions_rejects_invalid_starting_versions(
    fake_server, tmp_path, monkeypatch, capsys, version
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    with pytest.raises(SystemExit) as exc:
        main([
            "create",
            "--project", "CBRD",
            "--type", "Correct Error",
            "--summary", "bad start",
            "--affects-version", version,
            "--affects-later-versions",
            "--no-createmeta",
        ])
    assert exc.value.code == 1
    assert fake_server.requests == []
    assert "starting major version" in capsys.readouterr().err


def test_create_affects_later_versions_rejects_field_conflict(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    with pytest.raises(SystemExit) as exc:
        main([
            "create",
            "--project", "CBRD",
            "--type", "Correct Error",
            "--summary", "conflict",
            "--affects-version", "11.3",
            "--affects-later-versions",
            "--field", 'customfield_214134=[{"value":"Yes"}]',
            "--no-createmeta",
        ])
    assert exc.value.code == 1
    assert "conflicts with --affects-later-versions" in capsys.readouterr().err


def test_update_affects_later_versions_set_clear_and_validation(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))

    # Dry run without --affects-version makes zero GET requests and sends checkbox
    main(["update", "CBRD-9", "--affects-later-versions"])
    assert fake_server.requests == []
    assert json.loads(capsys.readouterr().out) == {
        "fields": {"customfield_214134": [{"value": "Yes"}]}
    }

    # With --affects-version major start, prints expansion note
    main(["update", "CBRD-9", "--affects-version", "10.2", "--affects-later-versions"])
    out = capsys.readouterr()
    assert "10.2, 11.0, 11.2, 11.3, 11.4, guava" in out.err
    assert json.loads(out.out) == {
        "fields": {
            "versions": [{"name": "10.2"}],
            "customfield_214134": [{"value": "Yes"}],
        }
    }

    # With --affects-version patch-only, fails in dry-run
    with pytest.raises(SystemExit) as exc:
        main(["update", "CBRD-9", "--affects-version", "11.4 Patch 7", "--affects-later-versions"])
    assert exc.value.code == 1
    assert "starting major version" in capsys.readouterr().err

    # Unchecking prints additive-only reminder when --affects-version omitted
    fake_server.route("PUT", "/rest/api/2/issue/CBRD-9", response=None)
    main(["update", "CBRD-9", "--no-affects-later-versions", "--yes"])
    err = capsys.readouterr().err
    assert "does not remove previously auto-added versions" in err
    put = next(r for r in fake_server.requests if r.method == "PUT")
    assert json.loads(put.body.decode()) == {"fields": {"customfield_214134": []}}

    # Rejects non-CBRD key
    with pytest.raises(SystemExit) as exc:
        main(["update", "APIS-1", "--affects-later-versions"])
    assert exc.value.code == 1
    assert "only supported in CBRD" in capsys.readouterr().err


def test_transition_affects_later_versions_supported_listed_and_validated(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "GET", TRANSITIONS_GET_CBRD_7,
        response={"transitions": [
            {
                "id": "801",
                "name": "Triage",
                "to": {"id": "10001", "name": "Confirmed"},
                "fields": {
                    "versions": {"required": False, "allowedValues": [{"name": "11.3"}]},
                    "customfield_214134": {"required": False, "allowedValues": [{"value": "Yes"}]},
                },
            },
            {
                "id": "802",
                "name": "Start Develop",
                "to": {"id": "3", "name": "Develop"},
                "fields": {},
            },
        ]},
    )

    # Listing exposes affectsLaterVersions metadata
    main(["transition", "CBRD-7", "--output", "json"])
    listed = json.loads(capsys.readouterr().out)
    assert listed["transitions"][0]["affectsLaterVersions"] == {"required": False}
    assert "affectsLaterVersions" not in listed["transitions"][1]

    # Without --to rejects --affects-later-versions
    with pytest.raises(SystemExit) as exc:
        main(["transition", "CBRD-7", "--affects-later-versions"])
    assert exc.value.code == 1
    assert "--affects-later-versions requires --to" in capsys.readouterr().err

    # Screen without customfield_214134 points to update
    with pytest.raises(SystemExit) as exc:
        main(["transition", "CBRD-7", "--to", "Start Develop", "--affects-later-versions"])
    assert exc.value.code == 1
    assert "cubrid-jira update CBRD-7 --affects-later-versions" in capsys.readouterr().err

    # Valid Triage transition
    fake_server.route("POST", "/rest/api/2/issue/CBRD-7/transitions", response={})
    main([
        "transition", "CBRD-7",
        "--to", "Triage",
        "--affects-version", "11.3",
        "--affects-later-versions",
        "--yes",
        "--output", "json",
    ])
    post = next(r for r in fake_server.requests if r.method == "POST")
    assert json.loads(post.body.decode()) == {
        "transition": {"id": "801"},
        "fields": {
            "versions": [{"name": "11.3"}],
            "customfield_214134": [{"value": "Yes"}],
        },
    }
    res = json.loads(capsys.readouterr().out)
    assert res["affects_versions"] == ["11.3"]
    assert res["affects_later_versions"] is True


# --------------------------------------------------------------------------- #
# --fix-version (Check in fix needs Fix Version/s; failure #9)
# --------------------------------------------------------------------------- #

ISSUE_FIX_VERSIONS_GET_CBRD_7 = "/rest/api/2/issue/CBRD-7?fields=fixVersions"


def _check_in_fix_transitions() -> dict:
    """Handover issue, as on jira.cubrid.org: the screen marks fixVersions
    optional, but a workflow validator rejects the transition without it."""
    return {"transitions": [
        {"id": "361", "name": " Check in fix", "fields": {
            "resolution": {"required": True, "allowedValues": [
                {"id": "1", "name": "Fixed"},
                {"id": "7", "name": "Not a bug"},
            ]},
            "fixVersions": {"required": False, "allowedValues": [
                {"id": "268572", "name": "guava"},
                {"id": "100", "name": "11.4 Patch 7"},
            ]},
        }},
        {"id": "631", "name": "Need Develop", "fields": {}},
    ]}


def test_transition_check_in_fix_without_fix_version_exits_in_dry_run(
    fake_server, capsys
):
    fake_server.route("GET", TRANSITIONS_GET_CBRD_7, response=_check_in_fix_transitions())
    fake_server.route(
        "GET", ISSUE_FIX_VERSIONS_GET_CBRD_7, response={"fields": {"fixVersions": []}},
    )

    with pytest.raises(SystemExit) as exc:
        main(["transition", "CBRD-7", "--to", "Check in fix", "--resolution", "Fixed"])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "requires Fix Version/s" in err and "--fix-version" in err
    assert [r.method for r in fake_server.requests] == ["GET", "GET"]  # no POST


def test_transition_check_in_fix_passes_when_issue_already_has_fix_version(
    fake_server, capsys
):
    fake_server.route("GET", TRANSITIONS_GET_CBRD_7, response=_check_in_fix_transitions())
    fake_server.route(
        "GET", ISSUE_FIX_VERSIONS_GET_CBRD_7,
        response={"fields": {"fixVersions": [{"id": "268572", "name": "guava"}]}},
    )

    main(["transition", "CBRD-7", "--to", "check in fix", "--resolution", "Fixed"])

    assert json.loads(capsys.readouterr().out) == {
        "transition": {"id": "361"}, "fields": {"resolution": {"id": "1"}},
    }


def test_transition_check_in_fix_sends_fix_version_with_jira_spelling(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("GET", TRANSITIONS_GET_CBRD_7, response=_check_in_fix_transitions())
    fake_server.route("POST", "/rest/api/2/issue/CBRD-7/transitions", response={})

    main([
        "transition", "CBRD-7", "--to", "Check in fix", "--resolution", "Fixed",
        "--fix-version", "GUAVA", "--yes", "--output", "json",
    ])

    # --fix-version given: no extra read of the issue's current fixVersions.
    assert [r.method for r in fake_server.requests] == ["GET", "POST"]
    assert json.loads(fake_server.requests[1].body.decode()) == {
        "transition": {"id": "361"},
        "fields": {"resolution": {"id": "1"}, "fixVersions": [{"name": "guava"}]},
    }
    assert json.loads(capsys.readouterr().out)["fix_versions"] == ["guava"]


def test_transition_unknown_fix_version_exits_with_close_matches(fake_server, capsys):
    fake_server.route("GET", TRANSITIONS_GET_CBRD_7, response=_check_in_fix_transitions())

    with pytest.raises(SystemExit) as exc:
        main([
            "transition", "CBRD-7", "--to", "Check in fix", "--resolution", "Fixed",
            "--fix-version", "guavaa",
        ])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "'guavaa' is not allowed" in err and "'guava'" in err
    assert [r.method for r in fake_server.requests] == ["GET"]


def test_transition_fix_version_on_screen_without_field_points_to_update(
    fake_server, capsys
):
    fake_server.route("GET", TRANSITIONS_GET_CBRD_7, response=_check_in_fix_transitions())

    with pytest.raises(SystemExit) as exc:
        main(["transition", "CBRD-7", "--to", "Need Develop", "--fix-version", "guava"])

    assert exc.value.code == 1
    assert "cubrid-jira update CBRD-7 --fix-version guava" in capsys.readouterr().err


def test_transition_fix_version_without_to_exits(fake_server, capsys):
    fake_server.route("GET", TRANSITIONS_GET_CBRD_7, response=_check_in_fix_transitions())

    with pytest.raises(SystemExit) as exc:
        main(["transition", "CBRD-7", "--fix-version", "guava"])

    assert exc.value.code == 1
    assert "--fix-version requires --to" in capsys.readouterr().err


def test_transition_listing_marks_check_in_fix_fix_version_required(fake_server, capsys):
    fake_server.route("GET", TRANSITIONS_GET_CBRD_7, response=_check_in_fix_transitions())

    main(["transition", "CBRD-7"])
    out = capsys.readouterr().out
    line = next(l for l in out.splitlines() if "Check in fix" in l)
    assert "[fixVersions (required) via --fix-version]" in line
    assert "fixVersions" not in next(l for l in out.splitlines() if "Need Develop" in l)

    main(["transition", "CBRD-7", "--output", "json"])
    listed = json.loads(capsys.readouterr().out)["transitions"]
    assert listed[0]["fixVersions"] == {"required": True}
    assert "fixVersions" not in listed[1]


def test_update_fix_version_sends_fix_versions_payload(fake_server, capsys):
    main([
        "update", "CBRD-9", "--fix-version", "guava", "--fix-version", " guava ",
    ])

    assert json.loads(capsys.readouterr().out) == {
        "fields": {"fixVersions": [{"name": "guava"}]},
    }
    assert fake_server.requests == []  # dry-run, no field lookup needed


@pytest.mark.parametrize("field_name", ["fixVersions", "Fix Version/s"])
def test_update_field_accepts_fix_versions_id_or_name_and_wraps_string(
    fake_server, tmp_path, monkeypatch, capsys, field_name
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "field-map.json").write_text(json.dumps({
        "Fix Version/s": ["fixVersions"],
    }))

    main(["update", "CBRD-9", "--field", f"{field_name}=guava"])

    assert json.loads(capsys.readouterr().out) == {
        "fields": {"fixVersions": [{"name": "guava"}]},
    }
    assert fake_server.requests == []  # resolved from the cached field map


def test_update_field_system_id_cache_miss_refreshes_field_listing(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("GET", "/rest/api/2/field", response=[
        {"id": "fixVersions", "name": "Fix Version/s"},
    ])

    main(["update", "CBRD-9", "--field", 'fixVersions=[{"name":"guava"}]'])

    assert json.loads(capsys.readouterr().out) == {
        "fields": {"fixVersions": [{"name": "guava"}]},
    }
    assert [r.method for r in fake_server.requests] == ["GET"]


def test_update_fix_version_conflicts_with_field(fake_server, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "field-map.json").write_text(json.dumps({
        "Fix Version/s": ["fixVersions"],
    }))

    with pytest.raises(SystemExit) as exc:
        main([
            "update", "CBRD-9", "--fix-version", "guava",
            "--field", "Fix Version/s=guava",
        ])

    assert exc.value.code == 1
    assert "conflicts with --fix-version" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# Planned Version(s) (customfield_210441) policy enforcement
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize("field_spec", [
    'customfield_210441=[{"name":"guava"}]',
    "Planned Version(s)=guava",
    "Planned Version=guava",
    "Target Version=guava",
])
def test_create_rejects_planned_version_fields(
    fake_server, tmp_path, monkeypatch, capsys, field_spec, live
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    with pytest.raises(SystemExit) as exc:
        main([
            "create",
            "--project", "CBRD",
            "--type", "Task",
            "--summary", "blocked planned version",
            "--field", field_spec,
            *(["--yes"] if live else []),
        ])
    assert exc.value.code == 1
    assert fake_server.requests == []
    err = capsys.readouterr().err
    assert "Planned Version(s)" in err
    assert "--affects-version" in err


@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize("field_spec", [
    'customfield_210441=[{"name":"guava"}]',
    "customfield_210441=[]",
    "Planned Version(s)=guava",
])
def test_update_rejects_planned_version_fields(
    fake_server, tmp_path, monkeypatch, capsys, field_spec, live
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    with pytest.raises(SystemExit) as exc:
        main([
            "update", "CBRD-9",
            "--field", field_spec,
            *(["--yes"] if live else []),
        ])
    assert exc.value.code == 1
    assert fake_server.requests == []
    err = capsys.readouterr().err
    assert "Planned Version(s)" in err
    assert "--affects-version" in err


def test_update_rejects_alias_resolved_to_planned_version_field(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("GET", "/rest/api/2/field", response=[
        {"id": "customfield_210441", "name": "Release Plan"},
    ])
    with pytest.raises(SystemExit) as exc:
        main([
            "update", "CBRD-9",
            "--field", 'Release Plan=[{"name":"guava"}]',
            "--yes",
        ])
    assert exc.value.code == 1
    assert [r.method for r in fake_server.requests] == ["GET"]
    assert "Planned Version(s)" in capsys.readouterr().err


@pytest.mark.parametrize("live", [False, True])
def test_update_rejects_planned_version_flag_without_opt_in(
    fake_server, tmp_path, monkeypatch, capsys, live
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    with pytest.raises(SystemExit) as exc:
        main([
            "update", "CBRD-9",
            "--planned-version", "guava",
            *(["--yes"] if live else []),
        ])
    assert exc.value.code == 1
    assert fake_server.requests == []
    err = capsys.readouterr().err
    assert "Planned Version(s)" in err
    assert "--allow-planned-version" in err


@pytest.mark.parametrize("live", [False, True])
def test_update_allows_planned_version_flag_with_opt_in(
    fake_server, tmp_path, monkeypatch, capsys, live
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("PUT", "/rest/api/2/issue/CBRD-9", status=204, response=b"")
    main([
        "update", "CBRD-9",
        "--allow-planned-version",
        "--planned-version", "guava",
        "--output", "json",
        *(["--yes"] if live else []),
    ])
    out = json.loads(capsys.readouterr().out)
    if live:
        assert [r.method for r in fake_server.requests] == ["PUT"]
        assert json.loads(fake_server.requests[0].body) == {
            "fields": {"customfield_210441": [{"name": "guava"}]},
        }
        assert out["issue"] == "CBRD-9"
    else:
        assert fake_server.requests == []
        assert out["dry_run"] is True
        assert out["requests"][0]["body"] == {
            "fields": {"customfield_210441": [{"name": "guava"}]},
        }


def test_update_planned_version_normalizes_11_5_to_guava_and_dedups(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    main([
        "update", "CBRD-9",
        "--allow-planned-version",
        "--planned-version", "11.5",
        "--planned-version", "guava",
        "--output", "json",
    ])
    captured = capsys.readouterr()
    out = json.loads(captured.out)
    assert out["requests"][0]["body"] == {
        "fields": {"customfield_210441": [{"name": "guava"}]},
    }
    assert "normalized Planned Version '11.5' -> 'guava'" in captured.err


def test_update_combined_affects_fix_planned_versions_payload(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("PUT", "/rest/api/2/issue/CBRD-9", status=204, response=b"")
    main([
        "update", "CBRD-9",
        "--allow-planned-version",
        "--affects-version", "11.4",
        "--affects-version", "guava",
        "--fix-version", "guava",
        "--planned-version", "guava",
        "--output", "json",
        "--yes",
    ])
    assert [r.method for r in fake_server.requests] == ["PUT"]
    assert json.loads(fake_server.requests[0].body) == {
        "fields": {
            "versions": [{"name": "11.4"}, {"name": "guava"}],
            "fixVersions": [{"name": "guava"}],
            "customfield_210441": [{"name": "guava"}],
        }
    }


@pytest.mark.parametrize("field_spec,expected", [
    ("customfield_210441=guava", [{"name": "guava"}]),
    ('customfield_210441=[{"name":"guava"}]', [{"name": "guava"}]),
    ("Planned Version(s)=guava", [{"name": "guava"}]),
])
def test_update_allows_raw_planned_version_field_with_opt_in(
    fake_server, tmp_path, monkeypatch, capsys, field_spec, expected
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("GET", "/rest/api/2/field", response=[
        {"id": "customfield_210441", "name": "Planned Version(s)"},
    ])
    main([
        "update", "CBRD-9",
        "--allow-planned-version",
        "--field", field_spec,
        "--output", "json",
    ])
    out = json.loads(capsys.readouterr().out)
    assert out["dry_run"] is True
    assert out["requests"][0]["body"] == {
        "fields": {"customfield_210441": expected},
    }


def test_update_rejects_conflicting_planned_version_flag_and_field(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    with pytest.raises(SystemExit) as exc:
        main([
            "update", "CBRD-9",
            "--allow-planned-version",
            "--planned-version", "guava",
            "--field", "customfield_210441=guava",
        ])
    assert exc.value.code == 1
    assert "conflicts with --planned-version" in capsys.readouterr().err


def test_create_does_not_accept_planned_version_flags(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    with pytest.raises(SystemExit) as exc:
        main([
            "create",
            "--project", "CBRD",
            "--type", "Task",
            "--summary", "still blocked",
            "--allow-planned-version",
        ])
    assert exc.value.code == 2
    assert fake_server.requests == []


def test_format_issue_markdown_renders_planned_version_label():
    rendered = markdown.format_issue_markdown({
        "key": "CBRD-1",
        "fields": {
            "summary": "task",
            "status": {"name": "Confirmed"},
            "priority": {"name": "Major"},
            "issuetype": {"name": "Task"},
            "versions": [],
            "fixVersions": [],
            "customfield_210441": [{"name": "guava"}],
            "created": "2026-11-27T00:00:00.000+0900",
            "updated": "2026-11-27T00:00:00.000+0900",
        },
    })
    assert "| Planned Version | guava |" in rendered
    assert "| Target Version |" not in rendered


# --------------------------------------------------------------------------- #
# Planned Version comment guard (assignment scope + AI marker)
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize("body", [
    "minor 이슈이지만 Planned Version 을 guava 로 요청드립니다.",
    "Planned Version을 guava로 요청드립니다.",
])
def test_comment_rejects_ambiguous_planned_version_body(
    fake_server, tmp_path, monkeypatch, capsys, body, live
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    body_file = tmp_path / "note.md"
    body_file.write_text(body, encoding="utf-8")

    with pytest.raises(SystemExit) as exc:
        main([
            "comment", "CBRD-9", "--body-file", str(body_file),
            *(["--yes"] if live else []),
        ])

    assert exc.value.code == 1
    assert fake_server.requests == []
    err = capsys.readouterr().err
    assert "assignment scope" in err
    assert "AI-authored marker" in err


def test_comment_rejects_planned_version_without_ai_marker(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    body_file = tmp_path / "note.md"
    body_file.write_text(
        "[트리아지 참고] Planned Version은 guava 후보로 참고 부탁드립니다. "
        "(담당자는 트리아지에서 별도 배정 부탁드립니다.)",
        encoding="utf-8",
    )

    with pytest.raises(SystemExit) as exc:
        main(["comment", "CBRD-9", "--body-file", str(body_file)])

    assert exc.value.code == 1
    assert fake_server.requests == []
    err = capsys.readouterr().err
    assert "AI-authored marker" in err
    assert "assignment scope" not in err


def test_comment_rejects_planned_version_without_scope(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    body_file = tmp_path / "note.md"
    body_file.write_text(
        "[AI 작성] minor 이슈이지만 Planned Version 을 guava 로 요청드립니다.",
        encoding="utf-8",
    )

    with pytest.raises(SystemExit) as exc:
        main(["comment", "CBRD-9", "--body-file", str(body_file)])

    assert exc.value.code == 1
    assert fake_server.requests == []
    err = capsys.readouterr().err
    assert "assignment scope" in err
    assert "AI-authored marker" not in err


@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize("body", [
    (
        "[AI 작성 / 트리아지 참고 - 담당자 별도 배정 요청] "
        "Priority는 Minor이지만 develop CI의 flaky TC이므로 "
        "Planned Version은 guava 후보로 참고 부탁드립니다. "
        "(담당자는 트리아지에서 별도 배정 부탁드립니다.)"
    ),
    (
        "[AI 작성 / 담당 진행 예정] 제가 맡아 진행할 예정입니다. "
        "Planned Version을 guava로 설정 부탁드립니다."
    ),
])
def test_comment_accepts_compliant_planned_version_templates(
    fake_server, tmp_path, monkeypatch, body, live
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    body_file = tmp_path / "note.md"
    body_file.write_text(body, encoding="utf-8")
    if live:
        fake_server.route(
            "POST", "/rest/api/2/issue/CBRD-9/comment", response={"id": "77"},
        )

    main([
        "comment", "CBRD-9", "--body-file", str(body_file),
        *(["--yes"] if live else []),
    ])

    if live:
        assert [r.method for r in fake_server.requests] == ["POST"]
    else:
        assert fake_server.requests == []


def test_comment_update_enforces_planned_version_guard(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    bad_file = tmp_path / "bad.md"
    bad_file.write_text(
        "minor 이슈이지만 Planned Version 을 guava 로 요청드립니다.",
        encoding="utf-8",
    )

    with pytest.raises(SystemExit) as exc:
        main([
            "comment-update", "CBRD-9", "--id", "1001",
            "--body-file", str(bad_file), "--yes",
        ])

    assert exc.value.code == 1
    assert fake_server.requests == []
    assert "assignment scope" in capsys.readouterr().err

    good_file = tmp_path / "good.md"
    good_file.write_text(
        "[AI 작성 / 트리아지 참고 - 담당자 별도 배정 요청] "
        "Planned Version은 guava 후보로 참고 부탁드립니다. "
        "(담당자는 트리아지에서 별도 배정 부탁드립니다.)",
        encoding="utf-8",
    )
    fake_server.route("PUT", "/rest/api/2/issue/CBRD-9/comment/1001", response={})

    main([
        "comment-update", "CBRD-9", "--id", "1001",
        "--body-file", str(good_file), "--yes",
    ])
    assert [r.method for r in fake_server.requests] == ["PUT"]


def test_allow_planned_version_comment_bypasses_guard(
    fake_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    body_file = tmp_path / "note.md"
    body_file.write_text(
        "Planned Version이 guava로 설정된 상태입니다.",
        encoding="utf-8",
    )
    fake_server.route(
        "POST", "/rest/api/2/issue/CBRD-9/comment", response={"id": "88"},
    )
    fake_server.route(
        "PUT", "/rest/api/2/issue/CBRD-9/comment/88", response={},
    )

    main([
        "comment", "CBRD-9", "--body-file", str(body_file),
        "--allow-planned-version-comment", "--yes",
    ])
    main([
        "comment-update", "CBRD-9", "--id", "88",
        "--body-file", str(body_file),
        "--allow-planned-version-comment", "--yes",
    ])
    assert [r.method for r in fake_server.requests] == ["POST", "PUT"]


def test_comment_on_com_profile_skips_planned_version_guard(
    fake_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    body_file = tmp_path / "note.md"
    body_file.write_text(
        "Planned Version 을 guava 로 요청드립니다.",
        encoding="utf-8",
    )

    main([
        "comment", "RND-1", "--profile", "com",
        "--body-file", str(body_file),
    ])
    assert fake_server.requests == []


def test_comment_without_planned_version_passes_unchanged(
    fake_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    body_file = tmp_path / "note.md"
    body_file.write_text("PR #9000 CI 확인 완료했습니다.", encoding="utf-8")

    main(["comment", "CBRD-9", "--body-file", str(body_file)])
    assert fake_server.requests == []
