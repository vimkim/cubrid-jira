from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

import cubrid_jira.markdown as markdown
from conftest import PANDOC_HAS_JIRA


def test_markdown_to_jira_body_sanitizes_and_postprocesses(monkeypatch):
    captured = {}

    def fake_run(cmd, input, capture_output, text, check, timeout):
        captured["cmd"] = cmd
        captured["input"] = input
        captured["capture_output"] = capture_output
        captured["text"] = text
        captured["check"] = check
        captured["timeout"] = timeout
        return SimpleNamespace(
            stdout="h1. Title\n{{code}}의 값\n*foo {{bar}} baz*\n"
        )

    monkeypatch.setattr(markdown.subprocess, "run", fake_run)

    body = markdown.markdown_to_jira_body(
        "소개`code`의 값\n# Title\n- item\n"
    )

    assert captured == {
        "cmd": ["pandoc", "--from", "markdown-smart-subscript", "--to", "jira"],
        "input": "소개`code`의 값\n\n# Title\n\n- item\n",
        "capture_output": True,
        "text": True,
        "check": True,
        "timeout": 10,
    }
    assert "{{code}} 의 값" in body
    # Jira renders code inside bold (<b>foo <tt>bar</tt> baz</b>); keep it.
    assert "*foo {{bar}} baz*" in body


def test_markdown_to_jira_body_restores_abutting_noformat_placeholder(
    monkeypatch,
):
    monkeypatch.setattr(
        markdown,
        "md_to_jira",
        lambda _text: "{noformat}\nCUBRIDJIRACODEBLOCK0{noformat}\n",
    )

    body = markdown.markdown_to_jira_body("```cpp\nbody\n```\n")

    assert body == "{code:cpp}\nbody\n{code}\n"


@pytest.mark.skipif(not PANDOC_HAS_JIRA, reason="pandoc lacks Jira formats")
def test_markdown_to_jira_body_recovers_canonical_fence_language():
    body = markdown.markdown_to_jira_body("```{.cpp}\nbody\n```\n")

    assert body == "{code:cpp}\nbody\n{code}\n"


@pytest.mark.parametrize(
    ("markdown_language", "jira_language"),
    [
        ("text", "none"),
        ("plaintext", "none"),
        ("mermaid", "none"),
        ("shell", "sh"),
        ("sql", "sql"),
    ],
)
@pytest.mark.skipif(not PANDOC_HAS_JIRA, reason="pandoc lacks Jira formats")
def test_markdown_to_jira_body_normalizes_code_formatter_languages(
    markdown_language, jira_language
):
    body = markdown.markdown_to_jira_body(
        f"```{markdown_language}\nbody\n```\n"
    )

    assert f"{{code:{jira_language}}}" in body
    if markdown_language != jira_language:
        assert f"{{code:{markdown_language}}}" not in body


def test_markdown_to_jira_body_raises_when_pandoc_is_missing(monkeypatch):
    def fail(*_args, **_kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(markdown.subprocess, "run", fail)

    with pytest.raises(
        markdown.MarkdownConversionError,
        match="pandoc is not installed",
    ):
        markdown.markdown_to_jira_body("# Title\n")


def test_markdown_to_jira_body_raises_when_pandoc_fails(monkeypatch):
    def fail(cmd, **_kwargs):
        raise subprocess.CalledProcessError(1, cmd, stderr="bad markdown")

    monkeypatch.setattr(markdown.subprocess, "run", fail)

    with pytest.raises(
        markdown.MarkdownConversionError,
        match="pandoc failed: bad markdown",
    ):
        markdown.markdown_to_jira_body("# Title\n")


def test_markdown_to_jira_body_rejects_simple_tables_before_they_can_split_cells():
    body = (
        "  ID   내용                                                                 분류\n"
        "  ---- -------------------------------------------------------------------- ------\n"
        "  N1   아주 긴 셀 내용이 대시 폭을 넘어가면 "
        "has_dealloc_prevent_flag 같은 식별자가 쪼개진다   High\n"
    )

    with pytest.raises(
        markdown.MarkdownConversionError,
        match=r"simple table.*line 2.*pipe table",
    ):
        markdown.markdown_to_jira_body(body)


def test_jira_to_markdown_converts_when_pandoc_succeeds(monkeypatch):
    captured = {}

    def fake_run(cmd, input, capture_output, text, timeout):
        captured["cmd"] = cmd
        captured["input"] = input
        return SimpleNamespace(returncode=0, stdout="## Title\n", stderr="")

    monkeypatch.setattr(markdown.subprocess, "run", fake_run)

    assert markdown.jira_to_markdown("h2. Title\n") == "## Title"
    assert captured["cmd"] == [
        "pandoc", "-f", "jira", "-t",
        "markdown-simple_tables-multiline_tables-grid_tables+pipe_tables",
        "--wrap=none",
    ]
    assert captured["input"] == "h2. Title\n"


def test_jira_to_markdown_restores_escaped_pipes_outside_verbatim(
    monkeypatch,
):
    captured = {}

    def fake_run(cmd, input, capture_output, text, timeout):
        captured["input"] = input
        return SimpleNamespace(
            returncode=0,
            stdout=(
                "| A | B |\n"
                "|---|---|\n"
                "| x | left CUBRIDJIRAESCAPEDPIPE right |\n\n"
                "    &#124;\n"
            ),
            stderr="",
        )

    monkeypatch.setattr(markdown.subprocess, "run", fake_run)

    body = markdown.jira_to_markdown(
        "||A||B||\n"
        "|x|left &#124; right|\n\n"
        "{noformat}\n"
        "&#124;\n"
        "{noformat}\n"
    )

    assert "left CUBRIDJIRAESCAPEDPIPE right" in captured["input"]
    assert "{noformat}\n&#124;\n{noformat}" in captured["input"]
    assert "left \\| right" in body
    assert "    &#124;" in body


@pytest.mark.skipif(not PANDOC_HAS_JIRA, reason="pandoc lacks Jira formats")
def test_jira_to_markdown_preserves_pipe_entity_after_literal_code_marker():
    body = markdown.jira_to_markdown(
        "{noformat}\n"
        "{code}\n"
        "&#124;\n"
        "{code}\n"
        "{noformat}\n"
    )

    assert "&#124;" in body
    assert r"\|" not in body


@pytest.mark.skipif(not PANDOC_HAS_JIRA, reason="pandoc lacks Jira formats")
def test_jira_markdown_jira_round_trip_uses_pipe_tables_and_preserves_cells():
    jira = (
        "||ID||내용||분류||\n"
        "|N1|{{has_dealloc_prevent_flag}} :10772 한글 내용|High|\n"
        "|A3|{{\\[PGBUF\\] page buffer}} 설명|Medium|\n"
    )

    body = markdown.jira_to_markdown(jira)

    assert body.startswith("| ID")
    assert "| N1" in body
    assert "has_dealloc_prevent_flag" in body
    assert ":10772" in body
    assert "| A3" in body
    assert "`[PGBUF] page buffer`" in body

    round_tripped = markdown.markdown_to_jira_body(body)
    assert "| N1 | {{has_dealloc_prevent_flag}} :10772 한글 내용 | High |" in round_tripped
    assert "| A3 | {{\\[PGBUF\\] page buffer}} 설명 | Medium |" in round_tripped


@pytest.mark.skipif(not PANDOC_HAS_JIRA, reason="pandoc lacks Jira formats")
def test_markdown_jira_markdown_round_trip_preserves_escaped_pipes_in_cells():
    body = (
        "| Name | Flags |\n"
        "|---|---|\n"
        "| DWB | (PRM_FOR_SERVER \\| PRM_USER_CHANGE \\| PRM_SIZE_UNIT) |\n"
    )

    jira = markdown.markdown_to_jira_body(body)

    assert "PRM_FOR_SERVER &#124; PRM_USER_CHANGE &#124; PRM_SIZE_UNIT" in jira
    assert "&bsol;" not in jira

    round_tripped = markdown.jira_to_markdown(jira)
    assert "PRM_FOR_SERVER \\| PRM_USER_CHANGE \\| PRM_SIZE_UNIT" in round_tripped


@pytest.mark.skipif(not PANDOC_HAS_JIRA, reason="pandoc lacks Jira formats")
def test_markdown_to_jira_body_preserves_fenced_code_content_byte_for_byte():
    body = "```diff\n\tcontext\n+ added\n context\n```\n"

    jira = markdown.markdown_to_jira_body(body)

    assert jira == "{code:none}\n\tcontext\n+ added\n context\n{code}\n"


@pytest.mark.skipif(not PANDOC_HAS_JIRA, reason="pandoc lacks Jira formats")
def test_simple_table_shaped_text_inside_longer_code_fence_is_verbatim():
    body = (
        "````text\n"
        "```\n"
        "  ID   Content\n"
        "  ---- -------\n"
        "````\n"
    )

    jira = markdown.markdown_to_jira_body(body)

    assert jira == (
        "{code:none}\n"
        "```\n"
        "  ID   Content\n"
        "  ---- -------\n"
        "{code}\n"
    )


def test_jira_to_markdown_falls_back_to_raw_when_pandoc_lacks_jira(
    monkeypatch, capsys
):
    # pandoc < 2.9.1 has no jira reader: it exits non-zero with empty stdout.
    # Returning that stdout would make every issue look description-less.
    def fake_run(*_args, **_kwargs):
        return SimpleNamespace(
            returncode=1, stdout="", stderr="Unknown reader: jira\n"
        )

    monkeypatch.setattr(markdown.subprocess, "run", fake_run)
    monkeypatch.setattr(markdown, "_pandoc_read_warned", False)

    body = "h2. Title\n\n||h||\n|cell|\n"
    assert markdown.jira_to_markdown(body) == body
    assert "Unknown reader: jira" in capsys.readouterr().err


def test_jira_to_markdown_warns_only_once(monkeypatch, capsys):
    def fake_run(*_args, **_kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="boom")

    monkeypatch.setattr(markdown.subprocess, "run", fake_run)
    monkeypatch.setattr(markdown, "_pandoc_read_warned", False)

    for _ in range(3):
        markdown.jira_to_markdown("h2. Title\n")

    assert capsys.readouterr().err.count("Warning: pandoc") == 1


def test_jira_to_markdown_falls_back_when_pandoc_is_missing(monkeypatch):
    def fail(*_args, **_kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(markdown.subprocess, "run", fail)

    assert markdown.jira_to_markdown("h2. Title\n") == "h2. Title\n"


@pytest.mark.skipif(not PANDOC_HAS_JIRA, reason="pandoc lacks Jira formats")
def test_fenced_code_with_jira_closing_marker_preserves_source():
    body = '```python\nx = f"{code}"\ny = 2\n```\n\n## End\n'

    jira = markdown.markdown_to_jira_body(body)

    assert '{noformat}\nx = f"{code}"\ny = 2\n{noformat}\n' in jira
    assert 'h2. {anchor:end}End' in jira


@pytest.mark.skipif(not PANDOC_HAS_JIRA, reason="pandoc lacks Jira formats")
def test_fenced_code_with_both_jira_closing_markers_fails_without_corruption():
    body = '```python\nx = "{code} {noformat}"\n```\n'

    with pytest.raises(markdown.MarkdownConversionError, match="code.*noformat"):
        markdown.markdown_to_jira_body(body)


@pytest.mark.skipif(not PANDOC_HAS_JIRA, reason="pandoc lacks Jira formats")
def test_unlabeled_fenced_code_with_noformat_marker_preserves_source():
    jira = markdown.markdown_to_jira_body('```\nx = "{noformat}"\n```\n')

    assert jira == '{code:none}\nx = "{noformat}"\n{code}\n'


@pytest.mark.skipif(not PANDOC_HAS_JIRA, reason="pandoc lacks Jira formats")
def test_fenced_code_marker_survives_readback_at_start_of_document():
    code = 'x = f"{code}"\ny = 2'
    jira = markdown.markdown_to_jira_body(f"```python\n{code}\n```\n")
    readback = markdown.jira_to_markdown(jira)

    parsed = subprocess.run(
        ["pandoc", "--from", "markdown", "--to", "json"],
        input=readback, capture_output=True, text=True, check=True,
    )
    block = json.loads(parsed.stdout)["blocks"][0]
    assert block["t"] == "CodeBlock"
    assert block["c"][1] == code


@pytest.mark.skipif(not PANDOC_HAS_JIRA, reason="pandoc lacks Jira formats")
@pytest.mark.parametrize(
    "source, expected",
    [
        # Backslash-escaped backticks are not a code span.
        ("quote with \\`a\\`b here", "quote with `a`b here\n"),
        # A backtick inside a double-backtick span stays inside it.
        ("``a`b``값", "{{a`b}} 값\n"),
        # Pandoc's brace form renders next to Hangul; no spacing is needed.
        ("**강조**값 and *기울임*값", "{*}강조{*}값 and {_}기울임{_}값\n"),
        ("값`x`값", "값 {{x}} 값\n"),
        # A space after the opening ** is literal text in CommonMark.
        ("x ** bold** y", "x \\*\\* bold\\*\\* y\n"),
    ],
)
def test_markdown_body_is_not_respaced_before_pandoc(source, expected):
    assert markdown.markdown_to_jira_body(source) == expected


@pytest.mark.skipif(not PANDOC_HAS_JIRA, reason="pandoc lacks Jira formats")
@pytest.mark.parametrize(
    "source, expected",
    [
        # Pandoc drops the backslash of an intraword \* or \_ because Jira would
        # not read the pair as markup. What it writes is literal text, so the
        # Jira-stage fixer must not take it for bold or emphasis and space it.
        ("값\\*굵게\\*값", "값*굵게*값\n"),
        ("사용자\\_이름\\_코드", "사용자_이름_코드\n"),
        ("사용자_이름_코드", "사용자_이름_코드\n"),
        # Intended emphasis that touches Hangul is already in pandoc's brace form.
        ("가격*수량*할인", "가격{_}수량{_}할인\n"),
        # Code still gets its space, and an escape pandoc keeps stays.
        ("값`x`값 and a \\*b\\* c", "값 {{x}} 값 and a \\*b\\* c\n"),
    ],
)
def test_a_marker_pair_in_pandoc_output_is_never_respaced_as_emphasis(source, expected):
    assert markdown.markdown_to_jira_body(source) == expected


# --------------------------------------------------------------------------- #
# Jira user mentions [~user] survive the Markdown write path (failure #8)
# --------------------------------------------------------------------------- #

def test_protect_user_mentions_skips_code_spans_links_and_escapes():
    text = (
        "[~alice] and `[~code]` and [~link](http://x) [~ref][r] "
        "[~span]{.c} \\[~escaped]\n"
        "```\n[~fenced]\n```\n"
    )

    protected, mentions = markdown._protect_user_mentions(text)

    assert [user for _token, user in mentions] == ["alice"]
    token = mentions[0][0]
    assert protected == text.replace("[~alice]", token, 1)


def test_restore_user_mentions_does_not_confuse_token_1_with_token_10():
    text = " ".join(f"[~u{i}]" for i in range(12))

    protected, mentions = markdown._protect_user_mentions(text)

    assert markdown._restore_user_mentions(protected, mentions) == text


def test_protect_user_mentions_token_avoids_existing_text_case_insensitively():
    _protected, mentions = markdown._protect_user_mentions(
        "cubridjiramention0e [~bob]"
    )

    assert mentions[0][0].startswith("CUBRIDJIRAMENTIONX")


@pytest.mark.skipif(not PANDOC_HAS_JIRA, reason="pandoc lacks Jira formats")
@pytest.mark.parametrize(
    "body, expected",
    [
        ("[~hornetmj] please check\n", "[~hornetmj] please check\n"),
        ("확인 [~kim]님, [~foo.bar] and [~user_1].\n",
         "확인 [~kim]님, [~foo.bar] and [~user_1].\n"),
        # pandoc reads `[~x]: text` as a link reference definition and drops it.
        ("[~foo]: please look\n", "[~foo]: please look\n"),
        ("- item [~a]\n- **[~b]** bold\n", "* item [~a]\n* *[~b]* bold\n"),
        ("| h | [~c] |\n|---|---|\n| [~d] | x |\n",
         "|| h || [~c] ||\n| [~d] | x |\n"),
        ("# [~foo] review\n", "h1. {anchor:foo-review}[~foo] review\n"),
    ],
)
def test_markdown_to_jira_body_preserves_user_mentions(body, expected):
    assert markdown.markdown_to_jira_body(body) == expected


@pytest.mark.skipif(not PANDOC_HAS_JIRA, reason="pandoc lacks Jira formats")
def test_markdown_to_jira_body_keeps_double_hyphen_flags_literal():
    """Smart punctuation must not turn a CLI flag's ``--`` into an en dash."""
    jira = markdown.markdown_to_jira_body(
        "[~dhkim] run cub_commdb --shutdown-reviving-server, "
        "then `cub_commdb --shutdown-reviving-server`.\n"
    )

    assert jira == (
        "[~dhkim] run cub_commdb \\-\\-shutdown-reviving-server, "
        "then {{cub_commdb \\-\\-shutdown-reviving-server}}.\n"
    )
    assert "\u2013" not in jira and "\u2014" not in jira


@pytest.mark.skipif(not PANDOC_HAS_JIRA, reason="pandoc lacks Jira formats")
@pytest.mark.parametrize(
    "body, expected",
    [
        ("a---b\n", "a\\-\\-\\-b\n"),
        ("wait...\n", "wait...\n"),
        ("it's \"quoted\"\n", "it's \"quoted\"\n"),
    ],
)
def test_markdown_to_jira_body_keeps_punctuation_literal(body, expected):
    assert markdown.markdown_to_jira_body(body) == expected


@pytest.mark.skipif(not PANDOC_HAS_JIRA, reason="pandoc lacks Jira formats")
def test_markdown_to_jira_body_keeps_mention_shaped_code_and_links_literal():
    jira = markdown.markdown_to_jira_body(
        "`[~code]` [~link](http://x)\n\n```\n[~fenced]\n```\n"
    )

    assert jira == (
        "{{\\[\\~code\\]}} [\\~link|http://x]\n\n"
        "{noformat}\n[~fenced]\n{noformat}\n"
    )


@pytest.mark.skipif(not PANDOC_HAS_JIRA, reason="pandoc lacks Jira formats")
def test_markdown_to_jira_body_keeps_tilde_ranges_and_strikeout():
    jira = markdown.markdown_to_jira_body(
        "일반 PR **~12~16초** (`-fsyntax-only` ~4초 + ~8~12초) ~~삭제~~ [~vimkim]\n"
    )

    assert "{~}" not in jira
    assert "-삭제-" in jira
    assert "[~vimkim]" in jira
