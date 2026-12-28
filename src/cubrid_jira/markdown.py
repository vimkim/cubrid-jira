"""Jira-wiki <-> Markdown rendering for Jira issue text.

Layering rule
-------------
This module must not import ``urllib``. Networking lives in
:mod:`cubrid_jira.http`; this module is pure rendering and parsing.

It does shell out to ``pandoc`` for the wiki-to-markdown conversion; if
pandoc is missing the body falls through as plain text rather than failing
the whole read command. Markdown-to-Jira conversion is used for writes and
fails hard because silently uploading raw Markdown is a user-visible mistake.
"""

from __future__ import annotations

import re
import subprocess
import sys

from cubrid_jira.jeditor import detect_body_format, html_to_markdown
from cubrid_jira.profiles import profile_for_server
from cubrid_jira.server import DEFAULT_SERVER, normalize_server
from cubrid_jira.spacing import normalize_jira_inline_spacing

MARKDOWN_FENCE_RE = re.compile(r"^\s*(```|~~~)")
MARKDOWN_FENCE_OPEN_RE = re.compile(
    r"^[ \t]*(?P<marker>`{3,}|~{3,})(?P<info>[^\r\n]*)(?:\r?\n)?$"
)
SIMPLE_TABLE_SEPARATOR_RE = re.compile(
    r"^[ \t]*-{2,}(?:[ \t]+-{2,})+[ \t]*$"
)
SIMPLE_TABLE_HEADER_RE = re.compile(r"\S[ \t]{2,}\S")
JIRA_VERBATIM_RE = re.compile(
    r"^\s*\{(?P<kind>code|noformat)(?::[^}]*)?\}\s*$"
)
JIRA_CODE_LANGUAGE_RE = re.compile(
    r"^(?P<indent>\s*)\{code:(?P<language>[^}|]+)"
    r"(?P<options>\|[^}]*)?\}(?P<trailing>\s*)$"
)

# Source-code formatter names exposed by jira.cubrid.org. Pandoc copies any
# Markdown fence label into {code:<label>}, but Jira renders a visible error
# when that label is not in this vocabulary.
JIRA_CODE_LANGUAGES = frozenset(
    {
        "actionscript", "ada", "applescript", "bash", "c", "c#", "c++",
        "cpp", "css", "erlang", "go", "groovy", "haskell", "html", "java",
        "javascript", "js", "json", "lua", "none", "nyan", "objc", "perl",
        "php", "python", "r", "rainbow", "ruby", "scala", "sh", "sql",
        "swift", "visualbasic", "xml", "yaml",
    }
)
JIRA_CODE_LANGUAGE_ALIASES = {
    "cc": "cpp",
    "console": "none",
    "csharp": "c#",
    "cxx": "cpp",
    "objective-c": "objc",
    "plaintext": "none",
    "shell": "sh",
    "shell-session": "none",
    "text": "none",
    "txt": "none",
    "yml": "yaml",
}
PANDOC_ROUND_TRIP_MARKDOWN_FORMAT = (
    "markdown-simple_tables-multiline_tables-grid_tables+pipe_tables"
)


class MarkdownConversionError(RuntimeError):
    """Markdown could not be converted to Jira wiki markup."""


_pandoc_read_warned = False


def _warn_pandoc_read_once(detail: str) -> None:
    """Explain the raw-markup fallback on stderr, at most once per process."""
    global _pandoc_read_warned
    if _pandoc_read_warned:
        return
    _pandoc_read_warned = True
    suffix = f" ({detail})" if detail else ""
    print(
        f"Warning: pandoc cannot convert Jira wiki markup{suffix}; showing it raw. "
        "The jira reader needs pandoc >= 2.9.1 — the RHEL 8 package is 2.0.6.",
        file=sys.stderr,
    )


def _protect_jira_escaped_pipes(text: str) -> tuple[str, str]:
    """Hide Jira pipe entities outside verbatim blocks from Pandoc."""
    token = "CUBRIDJIRAESCAPEDPIPE"
    while token in text:
        token += "X"

    protected = _fix_jira_lines_outside_verbatim_blocks(
        text,
        lambda line: line.replace("&#124;", token),
    )
    return protected, token


def jira_to_markdown(text: str) -> str:
    """Convert Jira wiki markup to markdown via pandoc. Raw-markup fallback.

    Falls back to the input whenever pandoc cannot do the conversion: no binary,
    a timeout, or a pandoc built without the ``jira`` reader. That last case exits
    non-zero with empty stdout, so returning stdout unconditionally would render
    every issue as though it had no description — a silent, plausible-looking
    wrong answer rather than a visible failure.
    """
    protected_text, escaped_pipe_token = _protect_jira_escaped_pipes(text)

    try:
        result = subprocess.run(
            [
                "pandoc", "-f", "jira",
                "-t", PANDOC_ROUND_TRIP_MARKDOWN_FORMAT,
                "--wrap=none",
            ],
            input=protected_text,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception:
        return text

    if result.returncode != 0:
        stderr = (result.stderr or "").strip()
        _warn_pandoc_read_once(stderr.splitlines()[0] if stderr else "")
        return text

    return result.stdout.replace(escaped_pipe_token, r"\|").strip("\n")


def sanitize_markdown(text: str) -> str:
    """Ensure blank lines before headings, lists, and fenced code blocks."""
    lines = text.split("\n")
    out: list[str] = []
    fence_marker = ""
    for i, line in enumerate(lines):
        fence_match = MARKDOWN_FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if fence_marker == marker:
                fence_marker = ""
                out.append(line)
                continue
            if not fence_marker:
                fence_marker = marker

        if fence_marker and not fence_match:
            out.append(line)
            continue

        if i > 0 and out and out[-1].strip() != "":
            needs_blank = False
            if re.match(r"^#{1,6}\s", line):
                needs_blank = True
            elif re.match(r"^[-*+]\s", line):
                needs_blank = not re.match(r"^[-*+]\s", out[-1])
            elif re.match(r"^\d+\.\s", line):
                needs_blank = not re.match(r"^\d+\.\s", out[-1])
            elif fence_match:
                needs_blank = True
            if needs_blank:
                out.append("")
        out.append(line)
    return "\n".join(out)


def _find_simple_table_separator(text: str) -> int | None:
    """Return the 1-based line of an unsafe simple-table ruler, if any."""
    lines = text.splitlines()
    previous_line = ""
    line_index = 0

    while line_index < len(lines):
        line = lines[line_index]
        opener = MARKDOWN_FENCE_OPEN_RE.match(line)
        if opener:
            marker = opener.group("marker")
            closing_re = re.compile(
                rf"^[ \t]*{re.escape(marker[0])}{{{len(marker)},}}[ \t]*$"
            )
            line_index += 1
            while line_index < len(lines):
                if closing_re.match(lines[line_index]):
                    line_index += 1
                    break
                line_index += 1
            previous_line = ""
            continue

        if (
            SIMPLE_TABLE_SEPARATOR_RE.match(line)
            and SIMPLE_TABLE_HEADER_RE.search(previous_line)
        ):
            return line_index + 1

        previous_line = line
        line_index += 1

    return None


def _protect_escaped_pipes(text: str) -> tuple[str, str]:
    """Hide Markdown-escaped pipes from Pandoc's Jira table writer."""
    token = "CUBRIDJIRAESCAPEDPIPE"
    while token in text:
        token += "X"

    result: list[str] = []
    fence_marker = ""

    for line in text.splitlines(keepends=True):
        fence_match = MARKDOWN_FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if not fence_marker:
                fence_marker = marker
            elif marker == fence_marker:
                fence_marker = ""
            result.append(line)
            continue

        if fence_marker:
            result.append(line)
            continue

        protected_line: list[str] = []
        for char in line:
            if char == "|":
                preceding_backslashes = 0
                for previous in reversed(protected_line):
                    if previous != "\\":
                        break
                    preceding_backslashes += 1
                if preceding_backslashes % 2:
                    protected_line.pop()
                    protected_line.append(token)
                    continue
            protected_line.append(char)
        result.extend(protected_line)

    return "".join(result), token


def _normalize_jira_code_language(language: str) -> str:
    language = language.strip().lower()
    language = JIRA_CODE_LANGUAGE_ALIASES.get(language, language)
    if language not in JIRA_CODE_LANGUAGES:
        return "none"
    return language


def _markdown_fence_jira_language(info: str) -> str | None:
    """Return the normalized Jira language encoded by a fence info string."""
    info = info.strip()
    if not info:
        return None

    if info.startswith("{"):
        class_match = re.search(r"(?:^|[{ \t])\.([^\s}]+)", info)
        if not class_match:
            return None
        language = class_match.group(1)
    else:
        language = info.split(maxsplit=1)[0]

    return _normalize_jira_code_language(language)


def _protect_fenced_code_contents(
    text: str,
) -> tuple[str, list[tuple[str, str, str | None]]]:
    """Replace closed fenced-code payloads with tokens Pandoc cannot alter."""
    lines = text.splitlines(keepends=True)
    result: list[str] = []
    replacements: list[tuple[str, str, str | None]] = []
    line_index = 0

    while line_index < len(lines):
        opener = MARKDOWN_FENCE_OPEN_RE.match(lines[line_index])
        if not opener:
            result.append(lines[line_index])
            line_index += 1
            continue

        marker = opener.group("marker")
        closing_re = re.compile(
            rf"^[ \t]*{re.escape(marker[0])}{{{len(marker)},}}[ \t]*(?:\r?\n)?$"
        )
        closing_index = line_index + 1
        while closing_index < len(lines):
            if closing_re.match(lines[closing_index]):
                break
            closing_index += 1

        if closing_index == len(lines):
            result.extend(lines[line_index:])
            break

        token = f"CUBRIDJIRACODEBLOCK{len(replacements)}"
        while token in text:
            token += "X"
        opener_newline = "\r\n" if lines[line_index].endswith("\r\n") else "\n"
        content = "".join(lines[line_index + 1:closing_index])
        language = _markdown_fence_jira_language(opener.group("info"))

        result.append(lines[line_index])
        result.append(token + opener_newline)
        result.append(lines[closing_index])
        replacements.append((token, content, language))
        line_index = closing_index + 1

    return "".join(result), replacements


def _normalize_fenced_code_placeholders(
    jira_text: str,
    replacements: list[tuple[str, str, str | None]],
) -> str:
    """Separate Pandoc placeholders and recover source fence languages."""
    for token, content, language in replacements:
        block_re = re.compile(
            r"(?P<open>\{(?:code(?::[^}\r\n]*)?|noformat)\}[ \t]*\r?\n)"
            rf"{re.escape(token)}"
            r"(?:\r?\n)?"
            r"(?P<close>\{(?:code|noformat)\}[ \t]*(?:\r?\n|$))"
        )
        match = block_re.search(jira_text)
        if match is None:
            raise MarkdownConversionError(
                "pandoc did not preserve a fenced code block placeholder"
            )

        if "{code}" in content:
            if "{noformat}" in content:
                raise MarkdownConversionError(
                    "fenced code contains both {code} and {noformat} markers; "
                    "Jira cannot render it safely as one block"
                )
            opening = closing = "{noformat}\n"
        elif language is None and "{noformat}" not in content:
            opening = match.group("open")
            closing = match.group("close")
        else:
            opening = f"{{code:{language or 'none'}}}\n"
            closing = "{code}\n"

        normalized = opening + token + "\n" + closing
        jira_text = jira_text[:match.start()] + normalized + jira_text[match.end():]

    return jira_text


def _restore_fenced_code_contents(
    jira_text: str, replacements: list[tuple[str, str, str | None]]
) -> str:
    for token, content, _language in replacements:
        placeholder_line = token + "\n"
        if placeholder_line not in jira_text:
            raise MarkdownConversionError(
                "pandoc did not preserve a fenced code block placeholder"
            )
        jira_text = jira_text.replace(placeholder_line, content, 1)
    return jira_text


def _fix_jira_lines_outside_verbatim_blocks(text: str, fix_line) -> str:
    result: list[str] = []
    verbatim_kind: str | None = None

    for line in text.splitlines(keepends=True):
        content = line.rstrip("\r\n")
        newline = line[len(content):]
        marker = JIRA_VERBATIM_RE.match(content)

        if marker and verbatim_kind is None:
            verbatim_kind = marker.group("kind")
            result.append(line)
            continue

        if marker and marker.group("kind") == verbatim_kind:
            verbatim_kind = None
            result.append(line)
            continue

        if verbatim_kind is not None:
            result.append(line)
        else:
            result.append(fix_line(content) + newline)

    return "".join(result)


def normalize_jira_code_languages(text: str) -> str:
    """Prevent unsupported Jira source-code formatter labels.

    Known aliases are canonicalized. Any other label outside this Jira
    instance's supported vocabulary becomes ``none``, preserving the verbatim
    block without exposing a renderer error in the published issue.
    """
    result: list[str] = []

    for line in text.splitlines(keepends=True):
        content = line.rstrip("\r\n")
        newline = line[len(content):]
        match = JIRA_CODE_LANGUAGE_RE.match(content)
        if not match:
            result.append(line)
            continue

        language = _normalize_jira_code_language(match.group("language"))

        options = match.group("options") or ""
        result.append(
            f'{match.group("indent")}{{code:{language}{options}}}'
            f'{match.group("trailing")}{newline}'
        )

    return "".join(result)


# Pandoc's Markdown reader enables ``smart`` and ``subscript`` by default:
# - ``smart`` turns ``--`` into an en dash, ``---`` into an em dash, ``...`` into
#   an ellipsis, and straight quotes into curly ones (breaking quoted CLI flags
#   like ``cub_commdb --shutdown-reviving-server``).
# - ``subscript`` turns Korean approximation/range tokens like ``~12~16초`` into
#   ``{~}12{~}16초`` in Jira wiki (``~~strikeout~~`` stays enabled separately).
MARKDOWN_READER = "markdown-smart-subscript"


def md_to_jira(md_text: str) -> str:
    """Convert Markdown to Jira wiki markup via pandoc."""
    try:
        result = subprocess.run(
            ["pandoc", "--from", MARKDOWN_READER, "--to", "jira"],
            input=md_text,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        return result.stdout
    except FileNotFoundError as e:
        raise MarkdownConversionError("pandoc is not installed") from e
    except subprocess.TimeoutExpired as e:
        raise MarkdownConversionError("pandoc timed out") from e
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or "").strip()
        message = "pandoc failed"
        if detail:
            message = f"{message}: {detail}"
        raise MarkdownConversionError(message) from e


# Jira user mention `[~username]`. Pandoc's Markdown reader treats it as text and
# its Jira writer escapes it to `\[\~username\]`, which Jira renders literally
# and does not notify. A Markdown link `[~x](url)`, reference link `[~x][ref]`,
# or bracketed span `[~x]{.cls}` is not a mention. `[~x]: text` is a mention:
# pandoc would read it as a link reference definition and drop the line.
MARKDOWN_USER_MENTION_RE = re.compile(
    r"(?<!\\)\[~(?P<user>[\w.@+-]+)\](?![(\[{])"
)
MARKDOWN_CODE_SPAN_RE = re.compile(r"(?P<ticks>`+).+?(?<!`)(?P=ticks)(?!`)")


def _protect_user_mentions(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Hide Jira user mentions from Pandoc outside fenced code and code spans.

    Returns the protected text and ``(token, username)`` pairs for
    :func:`_restore_user_mentions`.
    """
    base = "CUBRIDJIRAMENTION"
    while base.lower() in text.lower():
        base += "X"

    mentions: list[tuple[str, str]] = []

    def protect(match: re.Match) -> str:
        # The trailing "E" keeps token 1 from matching inside token 10.
        token = f"{base}{len(mentions)}E"
        mentions.append((token, match.group("user")))
        return token

    def protect_prose(segment: str) -> str:
        return MARKDOWN_USER_MENTION_RE.sub(protect, segment)

    result: list[str] = []
    fence_marker = ""
    for line in text.splitlines(keepends=True):
        fence_match = MARKDOWN_FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if not fence_marker:
                fence_marker = marker
            elif marker == fence_marker:
                fence_marker = ""
            result.append(line)
            continue
        if fence_marker or "[~" not in line:
            result.append(line)
            continue

        position = 0
        for span in MARKDOWN_CODE_SPAN_RE.finditer(line):
            result.append(protect_prose(line[position:span.start()]))
            result.append(span.group(0))
            position = span.end()
        result.append(protect_prose(line[position:]))

    return "".join(result), mentions


def _restore_user_mentions(
    jira_text: str, mentions: list[tuple[str, str]]
) -> str:
    for token, user in mentions:
        jira_text = jira_text.replace(token, f"[~{user}]")
        # Pandoc copies heading text, lowercased, into {anchor:...}.
        jira_text = jira_text.replace(token.lower(), user.lower())
    return jira_text


def markdown_to_jira_body(md_text: str) -> str:
    """Render local Markdown as Jira wiki markup suitable for writes."""
    simple_table_line = _find_simple_table_separator(md_text)
    if simple_table_line is not None:
        raise MarkdownConversionError(
            "unsafe Pandoc simple table at line "
            f"{simple_table_line}; convert it to a pipe table before uploading"
        )

    protected_markdown, code_replacements = _protect_fenced_code_contents(md_text)
    protected_markdown, escaped_pipe_token = _protect_escaped_pipes(
        protected_markdown
    )
    protected_markdown, mentions = _protect_user_mentions(protected_markdown)
    jira_text = md_to_jira(sanitize_markdown(protected_markdown))
    jira_text = jira_text.replace(escaped_pipe_token, "&#124;")
    jira_text = _restore_user_mentions(jira_text, mentions)
    jira_text = normalize_jira_code_languages(jira_text)
    jira_text = _normalize_fenced_code_placeholders(jira_text, code_replacements)
    # Pandoc already wrote any intended bold or emphasis in a form Jira reads.
    jira_text = normalize_jira_inline_spacing(jira_text, emphasis=False)
    return _restore_fenced_code_contents(jira_text, code_replacements)


def extract_related_keys(data: dict) -> list[tuple[str, str]]:
    """Return list of (relationship, key) tuples for every related issue."""
    related: list[tuple[str, str]] = []
    fields = data.get("fields", {})

    parent = fields.get("parent")
    if parent:
        related.append(("parent", parent["key"]))

    for sub in fields.get("subtasks", []):
        related.append(("subtask", sub["key"]))

    for link in fields.get("issuelinks", []):
        link_type = link["type"]["name"]
        if "inwardIssue" in link:
            related.append((f"{link_type} (inward)", link["inwardIssue"]["key"]))
        if "outwardIssue" in link:
            related.append((f"{link_type} (outward)", link["outwardIssue"]["key"]))

    return related


def _md_cell(value: object) -> str:
    """Make a server-controlled value safe inside a markdown table cell.

    Escapes ``|`` and flattens newlines so a stray pipe or multi-line field
    can't break the table layout.
    """
    return (
        str(value)
        .replace("|", "\\|")
        .replace("\r\n", " ")
        .replace("\n", " ")
        .replace("\r", " ")
        .strip()
    )


def format_search_results_markdown(
    result: dict, *, server: str = DEFAULT_SERVER
) -> str:
    """Render a ``/rest/api/2/search`` response as a compact markdown table.

    Pure rendering, like :func:`format_issue_markdown` — no network import.
    One row per issue: key (linked) · status · type · assignee · updated ·
    summary. Every server-controlled cell is escaped (see :func:`_md_cell`)
    so pipes or newlines can't corrupt the table.
    """
    issues = result.get("issues", [])
    total = result.get("total", len(issues))
    if not issues:
        return f"# JQL search — 0 of {total} matching issues"

    lines = [
        f"# JQL search — {len(issues)} of {total} matching issues",
        "",
        "| Key | Status | Type | Assignee | Updated | Summary |",
        "|---|---|---|---|---|---|",
    ]
    for issue in issues:
        key = issue.get("key", "?")
        fields = issue.get("fields", {})
        status = _md_cell((fields.get("status") or {}).get("name", "?"))
        issue_type = _md_cell((fields.get("issuetype") or {}).get("name", "?"))
        assignee = _md_cell((fields.get("assignee") or {}).get("displayName", "Unassigned"))
        updated = _md_cell((fields.get("updated") or "")[:10])
        summary = _md_cell(fields.get("summary") or "")
        link = f"{normalize_server(server)}/browse/{key}"
        lines.append(
            f"| [{key}]({link}) | {status} | {issue_type} | "
            f"{assignee} | {updated} | {summary} |"
        )
    return "\n".join(lines)


AFFECTS_LATER_VERSIONS_CHAIN = ("10.2", "11.0", "11.2", "11.3", "11.4", "guava")


def format_affects_versions_compact(versions: list[dict] | None) -> str:
    """Format Affects Version/s, collapsing full maintained suffix chains to ``<start>+``."""
    names = [
        str(v["name"])
        for v in (versions or [])
        if isinstance(v, dict) and v.get("name")
    ]
    if not names:
        return "-"
    if len(names) >= 2:
        name_set = set(names)
        for i in range(len(AFFECTS_LATER_VERSIONS_CHAIN) - 1):
            suffix = AFFECTS_LATER_VERSIONS_CHAIN[i:]
            if len(name_set) == len(suffix) and name_set == set(suffix):
                return f"{AFFECTS_LATER_VERSIONS_CHAIN[i]}+"
    return ", ".join(names)


def format_kanban_markdown(
    groups: list[tuple[str, list[dict]]], *, server: str = DEFAULT_SERVER,
) -> str:
    """Render status groups with counts and compact linked ticket tables."""
    total = sum(len(issues) for _, issues in groups)
    lines = [f"# My active JIRA tickets ({total})"]
    if not groups:
        return lines[0] + "\n\nNo active tickets assigned to you."

    base = normalize_server(server)
    for status, issues in groups:
        lines.extend([
            "", f"## {_md_cell(status)} ({len(issues)})", "",
            "| Key | Type | Affects | Updated | Summary |",
            "|---|---|---|---|---|",
        ])
        for issue in issues:
            key = issue["key"]
            fields = issue.get("fields", {})
            issue_type = _md_cell((fields.get("issuetype") or {}).get("name", "?"))
            affects = _md_cell(format_affects_versions_compact(fields.get("versions")))
            updated = _md_cell((fields.get("updated") or "")[:10])
            summary = _md_cell(fields.get("summary") or "")
            lines.append(
                f"| [{key}]({base}/browse/{key}) | {issue_type} | {affects} | {updated} | {summary} |"
            )
    return "\n".join(lines)


def format_issue_markdown(data: dict, *, server: str = DEFAULT_SERVER) -> str:
    """Format an issue dict as a human-readable markdown document."""
    if not data:
        return "(no data)"

    key = data.get("key", "?")
    fields = data.get("fields", {})

    lines: list[str] = []
    summary = fields.get("summary", "(no summary)")
    lines.append(f"# [{key}] {summary}")
    base = normalize_server(server)
    lines.append(f"\n<{base}/browse/{key}>")

    lines.append("\n## Metadata\n")
    lines.append("| Field | Value |")
    lines.append("|---|---|")

    status = fields.get("status", {}).get("name", "?")
    lines.append(f"| Status | {status} |")

    priority = fields.get("priority", {}).get("name", "?")
    lines.append(f"| Priority | {priority} |")

    issue_type = fields.get("issuetype", {}).get("name", "?")
    lines.append(f"| Type | {issue_type} |")

    assignee = (fields.get("assignee") or {}).get("displayName", "Unassigned")
    lines.append(f"| Assignee | {assignee} |")

    reporter = (fields.get("reporter") or {}).get("displayName", "?")
    lines.append(f"| Reporter | {reporter} |")

    resolution = (fields.get("resolution") or {}).get("name", "Unresolved")
    lines.append(f"| Resolution | {resolution} |")

    components = [c["name"] for c in fields.get("components", [])]
    if components:
        lines.append(f"| Components | {', '.join(components)} |")

    affects_versions = [
        v["name"]
        for v in fields.get("versions", []) or []
        if isinstance(v, dict) and v.get("name")
    ]
    if affects_versions:
        lines.append(f"| Affects Version | {', '.join(affects_versions)} |")

    profile = profile_for_server(server)
    if profile.cbrd_policies:
        affects_later = [
            str(opt["value"])
            for opt in fields.get("customfield_214134", []) or []
            if isinstance(opt, dict) and opt.get("value")
        ]
        if affects_later:
            lines.append(f"| Affects Later Versions | {', '.join(affects_later)} |")

    fix_versions = [v["name"] for v in fields.get("fixVersions", [])]
    if fix_versions:
        lines.append(f"| Fix Version | {', '.join(fix_versions)} |")

    if profile.cbrd_policies:
        planned_versions = [v["name"] for v in fields.get("customfield_210441", []) or []]
        if planned_versions:
            lines.append(f"| Planned Version | {', '.join(planned_versions)} |")

    created = (fields.get("created") or "")[:10]
    updated = (fields.get("updated") or "")[:10]
    lines.append(f"| Created | {created} |")
    lines.append(f"| Updated | {updated} |")

    rendered_fields = data.get("renderedFields") or {}

    desc = fields.get("description") or ""
    if desc:
        desc_fmt = detect_body_format(
            desc,
            rendered_fields.get("description"),
            read_mode=profile.read_body_mode,
        )
        lines.append("\n## Description\n")
        lines.append(html_to_markdown(desc) if desc_fmt == "html" else jira_to_markdown(desc))

    comments = fields.get("comment", {}).get("comments", [])
    rendered_comments = ((rendered_fields.get("comment") or {}).get("comments")) or []
    rendered_by_id = {
        str(rc["id"]): rc.get("body")
        for rc in rendered_comments
        if isinstance(rc, dict) and rc.get("id") is not None
    }
    if comments:
        lines.append(f"\n## Comments ({len(comments)} total)\n")
        for idx, c in enumerate(comments):
            author = (c.get("author") or {}).get("displayName", "?")
            date = (c.get("created") or "")[:10]
            raw_cbody = c.get("body") or ""
            cid = c.get("id")
            rendered_cbody = rendered_by_id.get(str(cid)) if cid is not None else None
            if rendered_cbody is None and idx < len(rendered_comments):
                rc = rendered_comments[idx]
                if isinstance(rc, dict):
                    rendered_cbody = rc.get("body")
            c_fmt = detect_body_format(
                raw_cbody,
                rendered_cbody,
                read_mode=profile.read_body_mode,
            )
            body = (
                html_to_markdown(raw_cbody)
                if c_fmt == "html"
                else jira_to_markdown(raw_cbody)
            )
            lines.append(f"### {author} — {date}\n")
            lines.append(body)
            lines.append("")

    related = extract_related_keys(data)
    if related:
        lines.append("\n## Related Issues\n")
        for rel, rkey in related:
            rlink = f"{base}/browse/{rkey}"
            lines.append(f"- **{rel}**: [{rkey}]({rlink})")

    return "\n".join(lines)
