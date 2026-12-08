"""Tests for JEditor HTML <-> Markdown rendering, format detection, and CLI wiring."""

from __future__ import annotations

import json
import shutil

import pytest

from cubrid_jira.cli import main_com
from cubrid_jira.jeditor import (
    detect_body_format,
    html_to_markdown,
    markdown_to_jeditor_html,
    postprocess_pandoc_html_for_jeditor,
    preprocess_jeditor_html_for_pandoc,
)
from cubrid_jira.markdown import format_issue_markdown

HAS_PANDOC = shutil.which("pandoc") is not None


RND_2930_HTML = """<h2>dev2 서버 장애 관리</h2>
<blockquote>
<p><b>문서 목적</b>: 메모리 보호 데몬 아키텍처</p>
</blockquote>
<p><span class="image-wrap"><img src="http://jira.cubrid.com/secure/attachment/27467/repo-architecture.png" alt="저장소 아키텍처" style="max-width:100%; height:auto;" /></span></p>
<pre class="jeCodeBlock"><code class="language-bash"># 1. 보호 유닛 활성 확인
systemctl is-active earlyoom.service

# 2. 컨테이너 풀 상한 확인
systemctl show machine.slice -p MemoryHigh</code></pre>
<table>
<thead><tr><th>항목</th><th>값</th></tr></thead>
<tbody><tr><td>RAM</td><td><code>251 GiB</code></td></tr></tbody>
</table>
"""

RND_2931_WIKI = """h2. 요약
고정 IP {{192.168.4.3}} 을 설정했다.
"""


def test_detect_body_format_uses_rendered_fields_and_coexists():
    assert (
        detect_body_format(
            RND_2930_HTML,
            "<div class='je_rdata_container je_html'><div class='je_preview'>...</div></div>",
            read_mode="jeditor_auto",
        )
        == "html"
    )
    assert (
        detect_body_format(
            RND_2931_WIKI,
            "<div class='je_rdata_container je_wiki'><div class='je_rdata'>...</div></div>",
            read_mode="jeditor_auto",
        )
        == "jira"
    )
    # Fallback without renderedFields
    assert detect_body_format("<p>hello</p>", None, read_mode="jeditor_auto") == "html"
    assert detect_body_format("h2. hello\n{{x}}", None, read_mode="jeditor_auto") == "jira"
    assert detect_body_format("<p>hello</p>", None, read_mode="wiki") == "jira"


def test_preprocess_restores_code_language_and_unwraps_image_wrap():
    pre = preprocess_jeditor_html_for_pandoc(RND_2930_HTML)
    assert '<pre class="bash"><code>' in pre
    assert "jeCodeBlock" not in pre
    assert '<span class="image-wrap">' not in pre
    assert '<img src="http://jira.cubrid.com/secure/attachment/27467/repo-architecture.png"' in pre


@pytest.mark.skipif(not HAS_PANDOC, reason="pandoc not installed")
def test_html_to_markdown_preserves_hash_comments_inside_code_block():
    md = html_to_markdown(RND_2930_HTML)
    assert "\\<h2>" not in md
    assert "``` bash" in md or "```bash" in md
    assert "# 1. 보호 유닛 활성 확인" in md
    assert "# 2. 컨테이너 풀 상한 확인" in md
    assert "![저장소 아키텍처](http://jira.cubrid.com/secure/attachment/27467/repo-architecture.png)" in md
    assert "| 항목 | 값" in md
    assert "| RAM  | `251 GiB`" in md


@pytest.mark.skipif(not HAS_PANDOC, reason="pandoc not installed")
def test_markdown_to_jeditor_html_emits_je_code_block_and_clean_tags():
    md = """## 제목

본문 `inline_code`와 **굵게** --keep-dashes.

```bash
# 2. 셸 주석
echo "ok"
```

| A | B |
|---|---|
| 1 | 2 |
"""
    html = markdown_to_jeditor_html(md)
    assert "<h2>제목</h2>" in html
    assert "--keep-dashes" in html
    assert '<pre class="jeCodeBlock"><code class="language-bash">' in html
    assert "# 2. 셸 주석" in html
    assert 'class="header"' not in html
    assert 'class="odd"' not in html


def test_postprocess_handles_plain_pre_code():
    out = postprocess_pandoc_html_for_jeditor("<pre><code>plain</code></pre>")
    assert out == '<pre class="jeCodeBlock"><code>plain</code></pre>'


@pytest.mark.skipif(not HAS_PANDOC, reason="pandoc not installed")
def test_format_issue_markdown_handles_mixed_html_and_wiki_comments():
    data = {
        "key": "RND-2930",
        "fields": {
            "summary": "Mixed body",
            "status": {"name": "진행 중"},
            "priority": {"name": "Major"},
            "issuetype": {"name": "부작업"},
            "reporter": {"displayName": "vimkim"},
            "created": "2026-12-08T00:00:00.000+0000",
            "updated": "2026-12-08T01:00:00.000+0000",
            "description": RND_2930_HTML,
            "comment": {
                "comments": [
                    {"id": "1", "author": {"displayName": "a"}, "created": "2026-12-08", "body": "<p>HTML 댓글</p>"},
                    {"id": "2", "author": {"displayName": "b"}, "created": "2026-12-08", "body": "h3. 위키 댓글"},
                ]
            },
        },
        "renderedFields": {
            "description": "<div class='je_rdata_container je_html'><div class='je_preview'>x</div></div>",
            "comment": {
                "comments": [
                    {"id": "1", "body": "<div class='je_rdata_container je_html'>x</div>"},
                    {"id": "2", "body": "<div class='je_rdata_container je_wiki'>x</div>"},
                ]
            },
        },
    }
    md = format_issue_markdown(data, server="http://jira.cubrid.com")
    assert "\\<h2>" not in md
    assert "# 2. 컨테이너 풀 상한 확인" in md
    assert "HTML 댓글" in md
    assert "### 위키 댓글" in md


def test_search_raw_description_prints_exact_html_and_json(
    fake_server, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CUBRID_JIRA_DIR", str(tmp_path))
    fake_server.route(
        "GET",
        "/rest/api/2/issue/RND-2534?expand=renderedFields",
        response={
            "key": "RND-2534",
            "fields": {
                "description": RND_2930_HTML,
                "updated": "2026-12-08T09:58:16.000+0000",
            },
            "renderedFields": {
                "description": "<div class='je_rdata_container je_html'></div>",
            },
        },
    )
    main_com(["search", "RND-2534", "--raw-description", "--output", "json"])
    payload = json.loads(capsys.readouterr().out)
    assert payload["key"] == "RND-2534"
    assert payload["format"] == "html"
    assert payload["updated"] == "2026-12-08T09:58:16.000+0000"
    assert payload["description"] == RND_2930_HTML
    assert len(payload["sha256"]) == 64


def test_from_html_passes_through_without_spacing_guard(
    fake_server, tmp_path, capsys
):
    html_file = tmp_path / "body.html"
    raw_html = '<p>코드<code>{{x}}의</code>테스트</p>'
    html_file.write_text(raw_html, encoding="utf-8")

    main_com([
        "comment", "RND-2534",
        "--body-file", str(html_file),
        "--from", "html",
        "--output", "json",
    ])
    plan = json.loads(capsys.readouterr().out)
    assert plan["requests"][0]["body"] == {"body": raw_html}
    assert fake_server.requests == []


def test_lint_skips_html_file_and_je_html_issue(
    fake_server, tmp_path, capsys
):
    html_file = tmp_path / "body.html"
    html_file.write_text("<p>{{x}}의</p>", encoding="utf-8")
    with pytest.raises(SystemExit) as exc1:
        main_com(["lint", str(html_file), "--from", "html", "--output", "json"])
    assert exc1.value.code == 0
    res1 = json.loads(capsys.readouterr().out)
    assert res1["ok"] is True
    assert res1["skipped"] == "html target"

    fake_server.route(
        "GET",
        "/rest/api/2/issue/RND-2534?expand=renderedFields",
        response={
            "key": "RND-2534",
            "fields": {
                "description": "<p>{{x}}의</p>",
                "comment": {
                    "total": 2,
                    "comments": [
                        {"id": "1", "body": "<p>{{y}}의</p>"},
                        {"id": "2", "body": "ok {{z}} 값"},
                    ],
                },
            },
            "renderedFields": {
                "description": "<div class='je_rdata_container je_html'></div>",
                "comment": {
                    "comments": [
                        {"id": "1", "body": "<div class='je_rdata_container je_html'></div>"},
                        {"id": "2", "body": "<div class='je_rdata_container je_wiki'></div>"},
                    ]
                },
            },
        },
    )
    with pytest.raises(SystemExit) as exc2:
        main_com(["lint", "RND-2534", "--output", "json"])
    assert exc2.value.code == 0
    res2 = json.loads(capsys.readouterr().out)
    assert res2["ok"] is True
    assert res2["checked"]["description"] is False
    assert res2["checked"]["comments"] == 1
    assert res2["checked"]["skipped_html"] == 2
