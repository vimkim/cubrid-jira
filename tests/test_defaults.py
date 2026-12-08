"""Tests for user-configured defaults.toml loading and create merging."""

from __future__ import annotations

import json

import pytest

from cubrid_jira.cli import main_com, main_org
from cubrid_jira.defaults import DefaultsError, load_create_defaults


def test_missing_defaults_file_returns_empty(tmp_path):
    assert load_create_defaults("com", "RND", path=tmp_path / "missing.toml") == {}


def test_invalid_toml_raises_defaults_error(tmp_path):
    bad = tmp_path / "defaults.toml"
    bad.write_text("[profiles.com\n", encoding="utf-8")
    with pytest.raises(DefaultsError):
        load_create_defaults("com", "RND", path=bad)


def test_unknown_key_raises_defaults_error(tmp_path):
    bad = tmp_path / "defaults.toml"
    bad.write_text(
        '[profiles.com.projects.RND.create]\nunknown_key = "x"\n',
        encoding="utf-8",
    )
    with pytest.raises(DefaultsError, match="unknown create default key"):
        load_create_defaults("com", "RND", path=bad)


def test_create_applies_defaults_and_cli_overrides(
    fake_server, tmp_path, monkeypatch, capsys
):
    cfg = tmp_path / "defaults.toml"
    cfg.write_text(
        """
[profiles.com.projects.RND.create]
components = ["UNCLASSIFIED"]
labels = ["infra"]
fields = { customfield_10012 = "None", customfield_10099 = "extra" }
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("CUBRID_JIRA_DEFAULTS", str(cfg))

    main_com([
        "create",
        "--project", "RND",
        "--type", "Sub-task",
        "--parent", "RND-2534",
        "--summary", "test defaults",
        "--label", "oom",
        "--field", "customfield_10099=override",
        "--no-createmeta",
        "--output", "json",
    ])

    captured = capsys.readouterr()
    assert "Note: applied default from defaults.toml:" in captured.err
    plan = json.loads(captured.out)
    fields = plan["requests"][0]["body"]["fields"]
    assert fields["components"] == [{"name": "UNCLASSIFIED"}]
    # CLI --label overrides defaults.toml labels; CLI --field overrides matching key.
    assert fields["labels"] == ["oom"]
    assert fields["customfield_10012"] == "None"
    assert fields["customfield_10099"] == "override"
    assert "defaults_applied" in plan
    assert any("customfield_10012" in item for item in plan["defaults_applied"])


def test_no_defaults_flag_disables_defaults_toml(
    fake_server, tmp_path, monkeypatch, capsys
):
    cfg = tmp_path / "defaults.toml"
    cfg.write_text(
        """
[profiles.com.projects.RND.create]
components = ["UNCLASSIFIED"]
fields = { customfield_10012 = "None" }
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("CUBRID_JIRA_DEFAULTS", str(cfg))

    main_com([
        "create",
        "--project", "RND",
        "--type", "Task",
        "--summary", "skip defaults",
        "--no-defaults",
        "--no-createmeta",
        "--output", "json",
    ])

    plan = json.loads(capsys.readouterr().out)
    fields = plan["requests"][0]["body"]["fields"]
    assert "components" not in fields
    assert "customfield_10012" not in fields
    assert "defaults_applied" not in plan


def test_defaults_cannot_bypass_planned_version_policy_on_org(
    fake_server, tmp_path, monkeypatch, capsys
):
    cfg = tmp_path / "defaults.toml"
    cfg.write_text(
        """
[profiles.org.projects.CBRD.create]
fields = { customfield_210441 = [{ name = "guava" }] }
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("CUBRID_JIRA_DEFAULTS", str(cfg))

    with pytest.raises(SystemExit) as exc:
        main_org([
            "create",
            "--project", "CBRD",
            "--type", "Task",
            "--summary", "blocked",
        ])
    assert exc.value.code == 1
    assert "Planned Version(s)" in capsys.readouterr().err
    assert fake_server.requests == []
