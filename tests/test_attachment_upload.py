"""Tests for attachment-upload (multipart encoding, uploadLimit, 401/redirect, img_html) and --filter."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from conftest import make_http_error

from cubrid_jira.cli import main_com


def test_attachment_upload_dry_run_omits_binary_and_checks_meta(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    img = tmp_path / "diagram.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01\x02")

    fake_server.route(
        "GET",
        "/rest/api/2/attachment/meta",
        response={"enabled": True, "uploadLimit": 1048576},
    )
    fake_server.route(
        "GET",
        "/rest/api/2/issue/RND-2930?fields=attachment",
        response={"key": "RND-2930", "fields": {"attachment": [{"filename": "diagram.png"}]}},
    )

    main_com([
        "attachment-upload", "RND-2930",
        "--file", str(img),
        "--output", "json",
    ])
    cap = capsys.readouterr()
    assert "Warning: RND-2930 already has attachment 'diagram.png'" in cap.err
    plan = json.loads(cap.out)
    assert plan["dry_run"] is True
    req = plan["requests"][0]
    assert req["method"] == "POST"
    assert req["url"] == "http://jira.cubrid.com/rest/api/2/issue/RND-2930/attachments"
    assert req["headers"]["X-Atlassian-Token"] == "no-check"
    assert len(req["files"]) == 1
    assert req["files"][0]["filename"] == "diagram.png"
    assert req["files"][0]["size"] == 11
    assert "content" not in req["files"][0]
    assert [r.method for r in fake_server.requests] == ["GET", "GET"]


def test_attachment_upload_blocks_oversize_file_in_dry_run(
    fake_server, tmp_path, capsys
):
    big = tmp_path / "big.bin"
    big.write_bytes(b"x" * 200)
    fake_server.route(
        "GET",
        "/rest/api/2/attachment/meta",
        response={"enabled": True, "uploadLimit": 100},
    )

    with pytest.raises(SystemExit) as exc:
        main_com(["attachment-upload", "RND-2930", "--file", str(big)])
    assert exc.value.code == 1
    assert "exceeds server uploadLimit (100 bytes)" in capsys.readouterr().err
    assert [r.method for r in fake_server.requests] == ["GET"]


def test_attachment_upload_live_sends_multipart_and_returns_img_html(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    cache_dir = tmp_path / "jira.cubrid.com"
    cache_dir.mkdir()
    (cache_dir / "RND-2930.md").write_text("stale")

    img = tmp_path / "arch.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nPAYLOAD")

    fake_server.route(
        "GET",
        "/rest/api/2/attachment/meta",
        response={"enabled": True, "uploadLimit": 1048576},
    )
    fake_server.route(
        "GET",
        "/rest/api/2/issue/RND-2930?fields=attachment",
        response={"key": "RND-2930", "fields": {"attachment": []}},
    )
    fake_server.route(
        "POST",
        "/rest/api/2/issue/RND-2930/attachments",
        response=[{
            "id": "27467",
            "filename": "arch.png",
            "size": 15,
            "mimeType": "image/png",
            "content": "http://jira.cubrid.com/secure/attachment/27467/arch.png",
        }],
    )

    main_com([
        "attachment-upload", "RND-2930",
        "--file", str(img),
        "--yes", "--output", "json",
    ])
    res = json.loads(capsys.readouterr().out)
    assert res["issue"] == "RND-2930"
    assert len(res["uploaded"]) == 1
    u = res["uploaded"][0]
    assert u["id"] == "27467"
    assert u["img_html"] == (
        '<img src="http://jira.cubrid.com/secure/attachment/27467/arch.png" '
        'alt="arch.png" style="max-width:100%; height:auto;" />'
    )
    assert not (cache_dir / "RND-2930.md").exists()

    post = next(r for r in fake_server.requests if r.method == "POST")
    headers_lower = {k.lower(): v for k, v in post.headers.items()}
    assert headers_lower["x-atlassian-token"] == "no-check"
    assert headers_lower["content-type"].startswith("multipart/form-data; boundary=")
    assert b'name="file"; filename="arch.png"' in post.body
    assert b"\x89PNG\r\n\x1a\nPAYLOAD" in post.body


def test_attachment_upload_401_exits_2_without_retry(
    fake_server, tmp_path, capsys
):
    f = tmp_path / "note.txt"
    f.write_text("hi", encoding="utf-8")
    fake_server.route(
        "GET",
        "/rest/api/2/attachment/meta",
        response={"enabled": True, "uploadLimit": 1048576},
    )
    fake_server.route(
        "GET",
        "/rest/api/2/issue/RND-2930?fields=attachment",
        response={"key": "RND-2930", "fields": {"attachment": []}},
    )
    fake_server.route(
        "POST",
        "/rest/api/2/issue/RND-2930/attachments",
        raise_=make_http_error(401, "unauthorized"),
    )

    with pytest.raises(SystemExit) as exc:
        main_com(["attachment-upload", "RND-2930", "--file", str(f), "--yes"])
    assert exc.value.code == 2
    posts = [r for r in fake_server.requests if r.method == "POST"]
    assert len(posts) == 1
    assert "Do NOT retry" in capsys.readouterr().err


def test_attachment_upload_redirect_refused(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            if self.path == "/rest/api/2/attachment/meta":
                payload = json.dumps({"enabled": True, "uploadLimit": 10000}).encode()
            else:
                payload = json.dumps({"key": "RND-1", "fields": {"attachment": []}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            self.send_response(302)
            port = self.server.server_address[1]
            self.send_header("Location", f"http://127.0.0.1:{port}/redirected{self.path}")
            self.send_header("Content-Length", "0")
            self.end_headers()

    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        from cubrid_jira.cli import main

        f = tmp_path / "a.txt"
        f.write_text("hi", encoding="utf-8")
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        with pytest.raises(SystemExit) as exc:
            main([
                "attachment-upload", "RND-1",
                "--file", str(f),
                "--server", base,
                "--yes",
            ])
        assert exc.value.code == 1
        assert "was redirected" in capsys.readouterr().err
    finally:
        srv.shutdown()
        srv.server_close()


def test_attachment_download_filter_glob(fake_server, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "GET",
        "",
        response={
            "issues": [{
                "key": "RND-2930",
                "fields": {
                    "attachment": [
                        {
                            "id": "1",
                            "filename": "a.png",
                            "size": 3,
                            "mimeType": "image/png",
                            "content": "http://jira.cubrid.com/secure/attachment/1/a.png",
                        },
                        {
                            "id": "2",
                            "filename": "b.svg",
                            "size": 3,
                            "mimeType": "image/svg+xml",
                            "content": "http://jira.cubrid.com/secure/attachment/2/b.svg",
                        },
                    ]
                },
            }]
        },
    )
    main_com([
        "attachment", "RND-2930",
        "--list", "--filter", "*.png",
        "--output", "json",
    ])
    out = json.loads(capsys.readouterr().out)
    assert out["count"] == 1
    assert out["attachments"][0]["filename"] == "a.png"
