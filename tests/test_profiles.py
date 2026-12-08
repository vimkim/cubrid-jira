"""Tests for server profiles, --server normalization, entry points, and auth isolation."""

from __future__ import annotations

import json

import pytest

from cubrid_jira import auth
from cubrid_jira.cli import main, main_com, main_org
from cubrid_jira.profiles import (
    COM_PROFILE,
    ORG_PROFILE,
    other_profile_for_project,
    profile_for_server,
)
from cubrid_jira.server import (
    ServerValidationError,
    normalize_server,
    resolve_server_and_profile,
)


def test_normalize_server_known_shorthands():
    assert normalize_server("jira.cubrid.com") == "http://jira.cubrid.com"
    assert normalize_server("com") == "http://jira.cubrid.com"
    assert normalize_server("jira.cubrid.org/") == "https://jira.cubrid.org"
    assert normalize_server("org") == "https://jira.cubrid.org"
    assert normalize_server("https://jira.cubrid.com/") == "https://jira.cubrid.com"


def test_normalize_server_rejects_unknown_bare_host():
    with pytest.raises(ServerValidationError) as exc:
        normalize_server("example.com")
    assert "http://" in str(exc.value)


def test_cli_rejects_unknown_bare_server_with_exit_2(fake_server, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["search", "RND-1", "--server", "example.com"])
    assert exc.value.code == 2
    assert "http://" in capsys.readouterr().err
    assert fake_server.requests == []


def test_cli_accepts_bare_jira_cubrid_com_shorthand(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "GET",
        "/rest/api/2/issue/RND-2534?expand=renderedFields",
        response={"key": "RND-2534", "fields": {"summary": "hub"}},
    )
    main(["search", "RND-2534", "--server", "jira.cubrid.com", "--no-recurse"])
    assert fake_server.requests[0].url.startswith("http://jira.cubrid.com/")
    assert "hub" in capsys.readouterr().out


def test_main_com_and_main_org_pin_servers(fake_server, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route("GET", "", response={"total": 0, "issues": []})

    main_com(["jql", "project = RND", "--output", "json"])
    assert fake_server.requests[-1].url.startswith("http://jira.cubrid.com/")

    main_org(["jql", "project = CBRD", "--output", "json"])
    assert fake_server.requests[-1].url.startswith("https://jira.cubrid.org/")
    capsys.readouterr()


def test_pinned_entry_points_reject_conflicting_server_or_url_with_exit_2(
    fake_server, capsys
):
    with pytest.raises(SystemExit) as exc1:
        main_com(["search", "CBRD-1", "--server", "https://jira.cubrid.org"])
    assert exc1.value.code == 2
    assert "conflicts with cubrid-jira-com" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc2:
        main_com(["search", "https://jira.cubrid.org/browse/CBRD-1"])
    assert exc2.value.code == 2
    assert "conflicts with cubrid-jira-com" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc3:
        main_org(["search", "RND-1", "--server", "jira.cubrid.com"])
    assert exc3.value.code == 2
    assert "conflicts with cubrid-jira-org" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc4:
        main_com(["jql", "project = RND", "--profile", "org"])
    assert exc4.value.code == 2
    assert "not allowed on cubrid-jira-com" in capsys.readouterr().err
    assert fake_server.requests == []


def test_opposing_project_prefix_warns_to_stderr(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "GET",
        "/rest/api/2/issue/CBRD-1?expand=renderedFields",
        response={"key": "CBRD-1", "fields": {"summary": "test"}},
    )
    main_com(["search", "CBRD-1", "--no-recurse"])
    err = capsys.readouterr().err
    assert "Warning: project 'CBRD' is typically hosted on https://jira.cubrid.org" in err


def test_com_profile_ignores_global_env_unless_allowed(monkeypatch):
    auth.resolve_credentials_optional.cache_clear()
    monkeypatch.delenv("CUBRID_JIRA_COM_USER", raising=False)
    monkeypatch.delenv("CUBRID_JIRA_COM_PASSWORD", raising=False)
    monkeypatch.delenv("CUBRID_JIRA_ALLOW_GLOBAL_ENV", raising=False)
    monkeypatch.setenv("CUBRID_JIRA_USER", "org_only_user")
    monkeypatch.setenv("CUBRID_JIRA_PASSWORD", "org_only_pw")

    class _EmptyNetrc:
        def authenticators(self, _host):
            return None

    monkeypatch.setattr(auth.netrc, "netrc", _EmptyNetrc)
    assert auth.resolve_credentials_optional("http://jira.cubrid.com") is None

    auth.resolve_credentials_optional.cache_clear()
    monkeypatch.setenv("CUBRID_JIRA_ALLOW_GLOBAL_ENV", "1")
    assert auth.resolve_credentials_optional("http://jira.cubrid.com") == (
        "org_only_user",
        "org_only_pw",
    )


def test_com_profile_prefers_com_env_over_netrc(monkeypatch):
    auth.resolve_credentials_optional.cache_clear()
    monkeypatch.setenv("CUBRID_JIRA_COM_USER", "com_user")
    monkeypatch.setenv("CUBRID_JIRA_COM_PASSWORD", "com_pw")

    class _FailNetrc:
        def __init__(self):
            raise AssertionError("netrc should not be consulted when COM env is set")

    monkeypatch.setattr(auth.netrc, "netrc", _FailNetrc)
    assert auth.resolve_credentials_optional("http://jira.cubrid.com") == (
        "com_user",
        "com_pw",
    )


def test_com_read_fails_without_credentials_before_anonymous_get(
    fake_server, monkeypatch, capsys
):
    auth.resolve_credentials_optional.cache_clear()
    monkeypatch.delenv("CUBRID_JIRA_COM_USER", raising=False)
    monkeypatch.delenv("CUBRID_JIRA_COM_PASSWORD", raising=False)
    monkeypatch.delenv("CUBRID_JIRA_ALLOW_GLOBAL_ENV", raising=False)

    class _EmptyNetrc:
        def authenticators(self, _host):
            return None

    monkeypatch.setattr(auth.netrc, "netrc", _EmptyNetrc)
    with pytest.raises(SystemExit) as exc:
        main_com(["search", "RND-2534"])
    assert exc.value.code == 1
    assert "CUBRID_JIRA_COM_USER" in capsys.readouterr().err
    assert fake_server.requests == []


def test_cbrd_policies_do_not_leak_to_com_profile(fake_server, capsys):
    # On jira.cubrid.com, Planned Version(s) / 11.5 alias / Correct Error CBRD rules
    # are org/CBRD-specific policies and must not leak.
    main_com([
        "create",
        "--project", "RND",
        "--type", "Correct Error",
        "--summary", "RND bug",
        "--no-createmeta",
        "--output", "json",
    ])
    plan = json.loads(capsys.readouterr().out)
    assert plan["dry_run"] is True
    assert fake_server.requests == []


def test_com_link_allows_git_code_review(fake_server, capsys):
    main_com([
        "link", "RND-1", "--type", "Git Code Review", "--to", "RND-2",
        "--output", "json",
    ])
    plan = json.loads(capsys.readouterr().out)
    assert plan["requests"][0]["body"]["type"]["name"] == "Git Code Review"


def test_profile_helpers():
    assert profile_for_server("https://jira.cubrid.org") is ORG_PROFILE
    assert profile_for_server("http://jira.cubrid.com") is COM_PROFILE
    custom = profile_for_server("https://jira.example.com")
    assert custom.name == "custom"
    assert other_profile_for_project("CBRD", COM_PROFILE) is ORG_PROFILE
    assert other_profile_for_project("RND", ORG_PROFILE) is COM_PROFILE
    assert other_profile_for_project("RND", COM_PROFILE) is None
    srv, prof = resolve_server_and_profile("", None, explicit_profile="com")
    assert srv == "http://jira.cubrid.com"
    assert prof is COM_PROFILE
