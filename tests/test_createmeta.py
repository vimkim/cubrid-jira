"""Tests for createmeta caching, issue-type resolution, and dry-run field validation."""

from __future__ import annotations

import json

import pytest

from cubrid_jira.cli import main, main_com, main_org
from cubrid_jira.meta import (
    CreateMetaError,
    extract_project_meta,
    load_createmeta_cache,
    resolve_issue_type,
    save_createmeta_cache,
)

RND_CREATEMETA = {
    "projects": [
        {
            "key": "RND",
            "name": "연구소",
            "issuetypes": [
                {
                    "id": "5",
                    "name": "부작업",
                    "subtask": True,
                    "fields": {
                        "summary": {"required": True, "name": "요약", "defaultValue": None, "schema": {"type": "string"}},
                        "issuetype": {"required": True, "name": "이슈 유형", "defaultValue": None, "schema": {"type": "issuetype"}},
                        "project": {"required": True, "name": "프로젝트", "defaultValue": None, "schema": {"type": "project"}},
                        "parent": {"required": True, "name": "상위", "defaultValue": None, "schema": {"type": "issuelink"}},
                        "components": {
                            "required": True,
                            "name": "구성 요소",
                            "defaultValue": None,
                            "schema": {"type": "array"},
                            "allowedValues": [
                                {"id": "10702", "name": "CAS"},
                                {"id": "10000", "name": "UNCLASSIFIED"},
                            ],
                        },
                        "labels": {"required": True, "name": "레이블", "defaultValue": None, "schema": {"type": "array"}},
                        "customfield_10012": {
                            "required": True,
                            "name": "CUBRID",
                            "defaultValue": None,
                            "schema": {"type": "string"},
                        },
                        "assignee": {
                            "required": True,
                            "name": "담당자",
                            "hasDefaultValue": True,
                            "defaultValue": None,
                            "schema": {"type": "user"},
                        },
                        "priority": {
                            "required": False,
                            "name": "우선순위",
                            "hasDefaultValue": True,
                            "defaultValue": None,
                            "schema": {"type": "priority"},
                            "allowedValues": [
                                {"id": "1", "name": "Blocker"},
                                {"id": "3", "name": "Major"},
                                {"id": "5", "name": "Trivial"},
                            ],
                        },
                    },
                },
                {
                    "id": "10506",
                    "name": "사내인프라",
                    "subtask": False,
                    "fields": {
                        "summary": {"required": True, "name": "요약", "defaultValue": None, "schema": {"type": "string"}},
                        "issuetype": {"required": True, "name": "이슈 유형", "defaultValue": None, "schema": {"type": "issuetype"}},
                        "project": {"required": True, "name": "프로젝트", "defaultValue": None, "schema": {"type": "project"}},
                        "components": {
                            "required": True,
                            "name": "구성 요소",
                            "defaultValue": None,
                            "schema": {"type": "array"},
                            "allowedValues": [{"id": "10000", "name": "UNCLASSIFIED"}],
                        },
                        "labels": {"required": True, "name": "레이블", "defaultValue": None, "schema": {"type": "array"}},
                        "customfield_10012": {
                            "required": True,
                            "name": "CUBRID",
                            "defaultValue": None,
                            "schema": {"type": "string"},
                        },
                    },
                },
                {
                    "id": "10521",
                    "name": "Sub-Template",
                    "subtask": True,
                    "fields": {
                        "summary": {"required": True, "name": "요약", "defaultValue": None, "schema": {"type": "string"}},
                        "parent": {"required": True, "name": "상위", "defaultValue": None, "schema": {"type": "issuelink"}},
                    },
                },
            ],
        }
    ]
}

CBRD_CREATEMETA = {
    "projects": [
        {
            "key": "CBRD",
            "name": "CUBRID",
            "issuetypes": [
                {
                    "id": "40",
                    "name": "Correct Error",
                    "subtask": False,
                    "fields": {
                        "summary": {"required": True, "name": "Summary", "defaultValue": None, "schema": {"type": "string"}},
                        "issuetype": {"required": True, "name": "Issue Type", "defaultValue": None, "schema": {"type": "issuetype"}},
                        "project": {"required": True, "name": "Project", "defaultValue": None, "schema": {"type": "project"}},
                        "customfield_210565": {
                            "required": True,
                            "name": "QA Scenario",
                            "hasDefaultValue": True,
                            "defaultValue": None,
                            "schema": {"type": "option"},
                            "allowedValues": [
                                {"id": "1", "value": "Not Required"},
                                {"id": "2", "value": "Required"},
                            ],
                        },
                    },
                }
            ],
        }
    ]
}


def test_createmeta_cache_ttl(tmp_path):
    p = tmp_path / "createmeta-RND.json"
    proj = extract_project_meta(RND_CREATEMETA, "RND")
    save_createmeta_cache(p, proj, now=1000.0)
    assert load_createmeta_cache(p, now=2000.0) == proj
    assert load_createmeta_cache(p, now=1000.0 + 25 * 3600) is None


def test_resolve_issue_type_by_id_name_and_alias():
    proj = extract_project_meta(RND_CREATEMETA, "RND")
    aliases = {"sub-task": "부작업", "부작업": "Sub-task"}
    assert resolve_issue_type(proj, "5", aliases=aliases)["id"] == "5"
    assert resolve_issue_type(proj, "부작업", aliases=aliases)["id"] == "5"
    assert resolve_issue_type(proj, "Sub-task", aliases=aliases)["id"] == "5"
    assert resolve_issue_type(proj, "사내인프라", aliases=aliases)["id"] == "10506"

    with pytest.raises(CreateMetaError, match="Allowed:"):
        resolve_issue_type(proj, "NonExistent", aliases=aliases)


def test_rnd_create_resolves_subtask_by_id_and_sends_priority_inline(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "GET",
        "/rest/api/2/issue/createmeta?projectKeys=RND&expand=projects.issuetypes.fields",
        response=RND_CREATEMETA,
    )

    main_com([
        "create",
        "--project", "RND",
        "--type", "Sub-task",
        "--parent", "RND-2534",
        "--summary", "RND child",
        "--component", "UNCLASSIFIED",
        "--label", "infra",
        "--priority", "Major",
        "--field", "customfield_10012=None",
        "--output", "json",
    ])
    cap = capsys.readouterr()
    assert "Note: 'assignee'" in cap.err  # hasDefaultValue=True -> warn only
    plan = json.loads(cap.out)
    assert plan["resolved_issuetype"] == {"id": "5", "name": "부작업", "subtask": True}
    # Priority is on RND create screen -> inline in POST, no follow-up PUT!
    assert [r["method"] for r in plan["requests"]] == ["POST"]
    fields = plan["requests"][0]["body"]["fields"]
    assert fields["issuetype"] == {"id": "5"}
    assert fields["priority"] == {"name": "Major"}
    assert fields["customfield_10012"] == "None"
    assert (tmp_path / "jira.cubrid.com" / "createmeta-RND.json").exists()

    # Second call uses cached createmeta without hitting GET again.
    main_com([
        "create",
        "--project", "RND",
        "--type", "부작업",
        "--parent", "RND-2534",
        "--summary", "RND child 2",
        "--component", "CAS",
        "--label", "infra",
        "--field", "customfield_10012=None",
        "--output", "json",
    ])
    capsys.readouterr()
    assert len(fake_server.requests) == 1

    # --refresh-meta forces a fresh GET.
    main_com([
        "create",
        "--project", "RND",
        "--type", "5",
        "--parent", "RND-2534",
        "--summary", "RND child 3",
        "--component", "CAS",
        "--label", "infra",
        "--field", "customfield_10012=None",
        "--refresh-meta",
        "--output", "json",
    ])
    capsys.readouterr()
    assert len(fake_server.requests) == 2


def test_rnd_create_catches_all_missing_required_fields_in_dry_run(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "GET",
        "/rest/api/2/issue/createmeta?projectKeys=RND&expand=projects.issuetypes.fields",
        response=RND_CREATEMETA,
    )

    with pytest.raises(SystemExit) as exc:
        main_com([
            "create",
            "--project", "RND",
            "--type", "5",
            "--summary", "missing everything",
        ])
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "--parent KEY" in err
    assert "--component NAME" in err
    assert "--label LABEL" in err
    assert "--field customfield_10012=VALUE" in err
    # No POST sent.
    assert [r.method for r in fake_server.requests] == ["GET"]


def test_rnd_create_with_defaults_toml_passes_createmeta_dry_run(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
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
    fake_server.route(
        "GET",
        "/rest/api/2/issue/createmeta?projectKeys=RND&expand=projects.issuetypes.fields",
        response=RND_CREATEMETA,
    )

    main_com([
        "create",
        "--project", "RND",
        "--type", "사내인프라",
        "--summary", "hub task",
        "--label", "infra",
        "--output", "json",
    ])
    plan = json.loads(capsys.readouterr().out)
    assert "defaults_applied" in plan
    fields = plan["requests"][0]["body"]["fields"]
    assert fields["issuetype"] == {"id": "10506"}
    assert fields["components"] == [{"name": "UNCLASSIFIED"}]
    assert fields["customfield_10012"] == "None"


def test_cbrd_createmeta_blocks_missing_qa_scenario_despite_has_default_value(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "GET",
        "/rest/api/2/issue/createmeta?projectKeys=CBRD&expand=projects.issuetypes.fields",
        response=CBRD_CREATEMETA,
    )

    with pytest.raises(SystemExit) as exc:
        main_org([
            "create",
            "--project", "CBRD",
            "--type", "Correct Error",
            "--summary", "bug without qa scenario",
            "--affects-version", "guava",
        ])
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "customfield_210565" in err
    assert "QA Scenario" in err

    # With QA Scenario provided + priority -> priority is NOT on CBRD create screen -> follow-up PUT!
    main_org([
        "create",
        "--project", "CBRD",
        "--type", "Correct Error",
        "--summary", "bug with qa scenario",
        "--affects-version", "guava",
        "--priority", "Major",
        "--field", 'customfield_210565={"value":"Not Required"}',
        "--output", "json",
    ])
    plan = json.loads(capsys.readouterr().out)
    assert [(r["method"], r["url"]) for r in plan["requests"]] == [
        ("POST", "https://jira.cubrid.org/rest/api/2/issue"),
        ("PUT", "https://jira.cubrid.org/rest/api/2/issue/<new-issue-key>"),
    ]
    assert plan["requests"][0]["body"]["fields"]["issuetype"] == {"id": "40"}
    assert "priority" not in plan["requests"][0]["body"]["fields"]


def test_custom_subtask_type_sub_template_enforces_parent(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "GET",
        "/rest/api/2/issue/createmeta?projectKeys=RND&expand=projects.issuetypes.fields",
        response=RND_CREATEMETA,
    )
    with pytest.raises(SystemExit) as exc:
        main([
            "create",
            "--project", "RND",
            "--type", "Sub-Template",
            "--summary", "sub template without parent",
            "--server", "jira.cubrid.com",
        ])
    assert exc.value.code == 1
    assert "--parent KEY" in capsys.readouterr().err
