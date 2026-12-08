"""Live integration smoke tests against https://jira.cubrid.org.

Skipped by default. Run with::

    uv run pytest -m live

The read smoke test below is safe and unconditional under the ``live``
marker — no credentials, no writes, no CAPTCHA risk. CBRD-1 is the oldest
issue in the public CUBRID JIRA and is therefore the safest stable
target.

The reparent round-trip is double-gated: it only runs if both
``-m live`` is set AND the ``CUBRID_JIRA_TEST_KEY`` env var points at a
sub-task the user is willing to bounce between two parents. Set
``CUBRID_JIRA_TEST_PARENT`` to the temporary parent it should move under;
the test moves it back to the original parent at the end.
"""

from __future__ import annotations

import os

import pytest

from cubrid_jira.cli import main
from cubrid_jira.http import fetch_issue, search_issues


@pytest.mark.live
def test_fetch_issue_returns_real_data():
    data = fetch_issue("CBRD-1")
    assert data, "expected non-empty JSON for CBRD-1 from the live server"
    assert data.get("key") == "CBRD-1"
    fields = data.get("fields") or {}
    assert fields.get("summary"), "expected a summary field on CBRD-1"


@pytest.mark.live
def test_jql_search_returns_real_results():
    # Read-only: the oldest CBRD issues always exist; ask for one.
    result = search_issues("project = CBRD ORDER BY created ASC", max_results=1)
    assert result.get("total", 0) >= 1, "expected at least one CBRD issue"
    issues = result.get("issues") or []
    assert len(issues) == 1, "maxResults=1 should cap the page at one issue"
    assert issues[0].get("key", "").startswith("CBRD-")
    assert (issues[0].get("fields") or {}).get("summary")


@pytest.mark.live
def test_authenticated_read_of_nonpublic_project():
    """A login-required project (CUBRIDQA) reads only when a credential exists.

    Gated on credential availability so the suite still passes on a machine
    with no CUBRID JIRA login. CUBRIDQA-1425 is the issue from the original
    incident report (docs/authenticated-reads-for-nonpublic-projects.md).
    """
    from cubrid_jira.auth import resolve_credentials_optional

    if resolve_credentials_optional() is None:
        pytest.skip("no CUBRID JIRA credential (env or ~/.netrc) configured")

    data = fetch_issue("CUBRIDQA-1425")
    assert data.get("key") == "CUBRIDQA-1425", (
        "authenticated read of a non-public project returned nothing"
    )
    result = search_issues("key = CUBRIDQA-1425", max_results=1)
    assert result.get("total", 0) >= 1


@pytest.mark.live
def test_reparent_roundtrip_against_live_server(capsys):
    """Round-trip ``reparent`` against the real server, then move back.

    Requires:
      * ``CUBRID_JIRA_TEST_KEY``    — a sub-task you own and can move freely.
      * ``CUBRID_JIRA_TEST_PARENT`` — a temporary parent to move it under.
      * ``CUBRID_JIRA_USER`` + ``CUBRID_JIRA_PASSWORD`` (or ~/.netrc).
    """
    key = os.environ.get("CUBRID_JIRA_TEST_KEY")
    temp_parent = os.environ.get("CUBRID_JIRA_TEST_PARENT")
    if not key or not temp_parent:
        pytest.skip(
            "set CUBRID_JIRA_TEST_KEY + CUBRID_JIRA_TEST_PARENT to enable"
        )

    # Snapshot original parent so we can restore.
    before = fetch_issue(key)
    assert before, f"could not fetch {key} before reparent"
    original_parent = ((before.get("fields") or {}).get("parent") or {}).get("key")
    assert original_parent, (
        f"{key} has no parent — pick a real sub-task for CUBRID_JIRA_TEST_KEY"
    )
    assert original_parent != temp_parent, (
        f"CUBRID_JIRA_TEST_PARENT ({temp_parent}) must differ from "
        f"the current parent ({original_parent})"
    )

    # Forward: move to temp parent.
    main(["reparent", key, "--to", temp_parent, "--yes"])
    mid = fetch_issue(key)
    mid_parent = ((mid.get("fields") or {}).get("parent") or {}).get("key")
    mid_type = ((mid.get("fields") or {}).get("issuetype") or {}).get("name")
    assert mid_type == "Sub-task" and mid_parent == temp_parent

    # Restore: move back to original parent.
    main(["reparent", key, "--to", original_parent, "--yes"])
    after = fetch_issue(key)
    after_parent = ((after.get("fields") or {}).get("parent") or {}).get("key")
    after_type = ((after.get("fields") or {}).get("issuetype") or {}).get("name")
    assert after_type == "Sub-task" and after_parent == original_parent


@pytest.mark.live
def test_live_com_jeditor_html_read():
    from cubrid_jira.auth import resolve_credentials_optional
    from cubrid_jira.http import fetch_issue
    from cubrid_jira.markdown import format_issue_markdown

    server = "http://jira.cubrid.com"
    if resolve_credentials_optional(server) is None:
        pytest.skip("jira.cubrid.com credentials not configured")

    issue_2534 = fetch_issue("RND-2534", server=server)
    assert issue_2534 is not None
    md_2534 = format_issue_markdown(issue_2534, server=server)
    assert "\\<h2>" not in md_2534
    assert "RND-2534" in md_2534

    issue_2930 = fetch_issue("RND-2930", server=server)
    assert issue_2930 is not None
    md_2930 = format_issue_markdown(issue_2930, server=server)
    assert "\\<h2>" not in md_2930
    assert "```bash" in md_2930 or "``` bash" in md_2930
    assert "# 2. 컨테이너 풀 상한 및 가드 상태 확인" in md_2930


@pytest.mark.live
def test_live_com_wiki_coexistence_read():
    from cubrid_jira.auth import resolve_credentials_optional
    from cubrid_jira.http import fetch_issue
    from cubrid_jira.markdown import format_issue_markdown

    server = "http://jira.cubrid.com"
    if resolve_credentials_optional(server) is None:
        pytest.skip("jira.cubrid.com credentials not configured")

    issue_2931 = fetch_issue("RND-2931", server=server)
    assert issue_2931 is not None
    md_2931 = format_issue_markdown(issue_2931, server=server)
    assert "\\<h2>" not in md_2931
    assert "요약" in md_2931


@pytest.mark.live
def test_live_com_createmeta_and_attachment_meta_read():
    from cubrid_jira.auth import resolve_credentials_optional
    from cubrid_jira.http import JiraClient
    from cubrid_jira.meta import extract_project_meta, resolve_issue_type
    from cubrid_jira.profiles import COM_PROFILE

    server = "http://jira.cubrid.com"
    creds = resolve_credentials_optional(server)
    if creds is None:
        pytest.skip("jira.cubrid.com credentials not configured")

    client = JiraClient(server, *creds, dry_run=True)
    raw_meta = client.request(
        "GET",
        "/rest/api/2/issue/createmeta?projectKeys=RND&expand=projects.issuetypes.fields",
    )
    assert isinstance(raw_meta, dict)
    project_meta = extract_project_meta(raw_meta, "RND")
    resolved = resolve_issue_type(
        project_meta,
        "Sub-task",
        aliases=COM_PROFILE.issuetype_aliases,
    )
    assert resolved["id"] == "5"
    assert resolved["subtask"] is True

    att_meta = client.request("GET", "/rest/api/2/attachment/meta")
    assert isinstance(att_meta, dict)
    assert att_meta.get("enabled") is True

