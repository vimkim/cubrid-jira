"""CLI tests for ``unlink``: resolve one issue link by a read-only GET, then DELETE it.

The fake server records every request; a dry run must show only the GET.
"""

from __future__ import annotations

import json

import pytest

from conftest import make_http_error
from cubrid_jira.cli import main

LINKS_GET_CBRD_1 = "/rest/api/2/issue/CBRD-1?fields=issuelinks"

RELATES = {"id": "1", "name": "Relates", "inward": "relates to", "outward": "relates to"}
BLOCKS = {"id": "2", "name": "Blocks", "inward": "is blocked by", "outward": "blocks"}


def _outward(link_id: str, link_type: dict, key: str) -> dict:
    return {"id": link_id, "type": link_type, "outwardIssue": {"key": key}}


def _inward(link_id: str, link_type: dict, key: str) -> dict:
    return {"id": link_id, "type": link_type, "inwardIssue": {"key": key}}


def _route_links(fake_server, *links: dict) -> None:
    fake_server.route(
        "GET", LINKS_GET_CBRD_1,
        response={"key": "CBRD-1", "fields": {"issuelinks": list(links)}},
    )


def _methods(fake_server) -> list[str]:
    return [r.method for r in fake_server.requests]


def test_unlink_live_deletes_resolved_link_and_invalidates_both(
    fake_server, tmp_path, monkeypatch, capsys,
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "CBRD-1.md").write_text("a")
    (tmp_path / "CBRD-2.md").write_text("b")
    (tmp_path / "CBRD-3.md").write_text("untouched")
    _route_links(
        fake_server,
        _outward("100", RELATES, "CBRD-2"),
        _outward("101", RELATES, "CBRD-3"),
    )
    fake_server.route("DELETE", "/rest/api/2/issueLink/100", response=None)

    main(["unlink", "CBRD-1", "--to", "CBRD-2", "--yes"])

    assert _methods(fake_server) == ["GET", "DELETE"]
    assert fake_server.requests[1].url.endswith("/rest/api/2/issueLink/100")
    assert not (tmp_path / "CBRD-1.md").exists()
    assert not (tmp_path / "CBRD-2.md").exists()
    assert (tmp_path / "CBRD-3.md").exists()
    err = capsys.readouterr().err
    assert "About to DELETE link 100" in err
    assert "Deleted link 100" in err


def test_unlink_matches_inward_direction(fake_server, tmp_path, monkeypatch):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    _route_links(fake_server, _inward("200", BLOCKS, "CBRD-2"))
    fake_server.route("DELETE", "/rest/api/2/issueLink/200", response=None)

    main(["unlink", "CBRD-1", "--to", "CBRD-2", "--yes"])

    assert fake_server.requests[-1].url.endswith("/rest/api/2/issueLink/200")


def test_unlink_dry_run_text_prints_resolution_and_delete_only(
    fake_server, tmp_path, monkeypatch, capsys,
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "CBRD-1.md").write_text("still here")
    _route_links(fake_server, _inward("200", BLOCKS, "CBRD-2"))

    main(["unlink", "CBRD-1", "--to", "CBRD-2", "--type", "blocks"])

    assert _methods(fake_server) == ["GET"]
    assert (tmp_path / "CBRD-1.md").exists()
    err = capsys.readouterr().err
    assert "Resolved link 200: CBRD-1 is blocked by CBRD-2" in err
    assert "type Blocks, inward from CBRD-1" in err
    assert "DRY RUN" in err
    assert "DELETE https://jira.cubrid.org/rest/api/2/issueLink/200" in err
    assert "About to DELETE" not in err


def test_unlink_dry_run_json_carries_link_and_request(fake_server, capsys):
    _route_links(fake_server, _outward("100", RELATES, "CBRD-2"))

    main(["unlink", "CBRD-1", "--to", "CBRD-2", "--output", "json"])

    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1
    plan = json.loads(out[0])
    assert plan["dry_run"] is True
    assert plan["requests"] == [{
        "method": "DELETE",
        "url": "https://jira.cubrid.org/rest/api/2/issueLink/100",
        "body": None,
    }]
    assert plan["link"] == {
        "id": "100", "type": "Relates", "direction": "outward",
        "issue": "CBRD-1", "other": "CBRD-2",
    }


def test_unlink_live_json_shape(fake_server, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    _route_links(fake_server, _inward("200", BLOCKS, "CBRD-2"))
    fake_server.route("DELETE", "/rest/api/2/issueLink/200", response=None)

    main(["unlink", "CBRD-1", "--to", "CBRD-2", "--yes", "--output", "json"])

    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1
    assert json.loads(out[0]) == {
        "deleted": True,
        "link": {
            "id": "200", "type": "Blocks", "direction": "inward",
            "issue": "CBRD-1", "other": "CBRD-2",
        },
    }


def test_unlink_ambiguous_both_directions_lists_candidates(fake_server, capsys):
    _route_links(
        fake_server,
        _outward("100", RELATES, "CBRD-2"),
        _inward("101", RELATES, "CBRD-2"),
    )

    with pytest.raises(SystemExit) as exc:
        main(["unlink", "CBRD-1", "--to", "CBRD-2", "--yes"])

    assert exc.value.code == 1
    assert _methods(fake_server) == ["GET"]
    err = capsys.readouterr().err
    assert "2 links on CBRD-1 match" in err
    assert "id=100  type=Relates  direction=outward" in err
    assert "id=101  type=Relates  direction=inward" in err


def test_unlink_ambiguous_types_resolved_by_type(fake_server, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    links = (_outward("100", RELATES, "CBRD-2"), _outward("300", BLOCKS, "CBRD-2"))
    _route_links(fake_server, *links)

    with pytest.raises(SystemExit) as exc:
        main(["unlink", "CBRD-1", "--to", "CBRD-2"])
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "id=100  type=Relates" in err and "id=300  type=Blocks" in err

    fake_server.route("DELETE", "/rest/api/2/issueLink/300", response=None)
    main(["unlink", "CBRD-1", "--to", "CBRD-2", "--type", "Blocks", "--yes"])
    assert fake_server.requests[-1].method == "DELETE"
    assert fake_server.requests[-1].url.endswith("/rest/api/2/issueLink/300")


def test_unlink_no_match_exits_1_and_lists_links(fake_server, capsys):
    _route_links(fake_server, _outward("100", RELATES, "CBRD-3"))

    with pytest.raises(SystemExit) as exc:
        main(["unlink", "CBRD-1", "--to", "CBRD-2", "--yes"])

    assert exc.value.code == 1
    assert _methods(fake_server) == ["GET"]
    err = capsys.readouterr().err
    assert "no link on CBRD-1 matches to CBRD-2" in err
    assert "id=100" in err


def test_unlink_type_mismatch_is_no_match(fake_server, capsys):
    _route_links(fake_server, _outward("100", RELATES, "CBRD-2"))

    with pytest.raises(SystemExit) as exc:
        main(["unlink", "CBRD-1", "--to", "CBRD-2", "--type", "Blocks", "--yes"])

    assert exc.value.code == 1
    assert _methods(fake_server) == ["GET"]


def test_unlink_by_link_id(fake_server, tmp_path, monkeypatch):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    (tmp_path / "CBRD-2.md").write_text("b")
    _route_links(
        fake_server,
        _outward("100", RELATES, "CBRD-2"),
        _inward("101", RELATES, "CBRD-2"),
    )
    fake_server.route("DELETE", "/rest/api/2/issueLink/101", response=None)

    main(["unlink", "CBRD-1", "--link-id", "101", "--yes"])

    assert _methods(fake_server) == ["GET", "DELETE"]
    assert fake_server.requests[1].url.endswith("/rest/api/2/issueLink/101")
    assert not (tmp_path / "CBRD-2.md").exists()


def test_unlink_link_id_not_on_issue_exits_1(fake_server, capsys):
    _route_links(fake_server, _outward("100", RELATES, "CBRD-2"))

    with pytest.raises(SystemExit) as exc:
        main(["unlink", "CBRD-1", "--link-id", "999", "--yes"])

    assert exc.value.code == 1
    assert _methods(fake_server) == ["GET"]
    assert "no link on CBRD-1 matches id 999" in capsys.readouterr().err


def test_unlink_requires_to_or_link_id_before_any_request(fake_server, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["unlink", "CBRD-1", "--yes"])

    assert exc.value.code == 1
    assert fake_server.requests == []
    assert "--to KEY or --link-id ID" in capsys.readouterr().err


def test_unlink_missing_issue_exits_4(fake_server):
    fake_server.route("GET", LINKS_GET_CBRD_1, raise_=make_http_error(404))

    with pytest.raises(SystemExit) as exc:
        main(["unlink", "CBRD-1", "--to", "CBRD-2"])

    assert exc.value.code == 4
