"""JEditor HTML <-> Markdown rendering and format detection for jira.cubrid.com.

Layering rule
-------------
This module must not import ``urllib``. Networking lives in
:mod:`cubrid_jira.http`; this module is pure rendering and parsing (plus
``pandoc`` subprocess calls, mirroring :mod:`cubrid_jira.markdown`).
"""

from __future__ import annotations

import re
import subprocess
import sys

_JE_HTML_RE = re.compile(r"class=['\"][^'\"]*\bje_html\b", re.IGNORECASE)
_JE_WIKI_RE = re.compile(r"class=['\"][^'\"]*\bje_wiki\b", re.IGNORECASE)
_BLOCK_HTML_RE = re.compile(
    r"<(?:p|h[1-6]|div|table|pre|ul|ol|blockquote|br)\b[^>]*>",
    re.IGNORECASE,
)

# JEditor emits <pre class="jeCodeBlock"><code class="language-bash">...</code></pre>
_JE_CODEBLOCK_LANG_RE = re.compile(
    r'<pre\b[^>]*\bclass=["\'][^"\']*\bjeCodeBlock\b[^"\']*["\'][^>]*>'
    r'\s*<code\b[^>]*\bclass=["\'][^"\']*\blanguage-([a-zA-Z0-9_+#.-]+)[^"\']*["\'][^>]*>',
    re.IGNORECASE,
)
_JE_CODEBLOCK_PLAIN_RE = re.compile(
    r'<pre\b[^>]*\bclass=["\'][^"\']*\bjeCodeBlock\b[^"\']*["\'][^>]*>\s*<code\b[^>]*>',
    re.IGNORECASE,
)
_IMAGE_WRAP_SPAN_RE = re.compile(
    r'<span\b[^>]*\bclass=["\'][^"\']*\bimage-wrap\b[^"\']*["\'][^>]*>(.*?)</span>',
    re.IGNORECASE | re.DOTALL,
)

# Pandoc html5 output normalization to JEditor conventions.
_PANDOC_PRE_LANG_RE = re.compile(
    r'<pre\s+class="([^"]+)"\s*>\s*<code>',
    re.IGNORECASE,
)
_PANDOC_PRE_PLAIN_RE = re.compile(r"<pre>\s*<code>", re.IGNORECASE)
_HEADING_ID_RE = re.compile(r"<(h[1-6])\s+id=\"[^\"]*\"\s*>", re.IGNORECASE)
_TABLE_TR_CLASS_RE = re.compile(
    r'<tr\s+class="(?:header|odd|even)"\s*>',
    re.IGNORECASE,
)
_FENCE_RE = re.compile(r"^\s*(```|~~~)")

_pandoc_html_read_warned = False


class JeditorConversionError(RuntimeError):
    """Markdown could not be converted to JEditor HTML."""


def _warn_pandoc_html_read_once(detail: str) -> None:
    """Explain the raw-HTML fallback on stderr, at most once per process."""
    global _pandoc_html_read_warned
    if _pandoc_html_read_warned:
        return
    _pandoc_html_read_warned = True
    suffix = f" ({detail})" if detail else ""
    print(
        f"Warning: pandoc cannot convert JEditor HTML{suffix}; showing it raw.",
        file=sys.stderr,
    )


def detect_body_format(
    raw_body: str,
    rendered_body: str | None = None,
    *,
    read_mode: str = "jeditor_auto",
) -> str:
    """Return ``'html'`` or ``'jira'`` for one issue description or comment.

    Uses ``renderedFields`` wrapper classes (``je_html`` vs ``je_wiki``) when
    available so both formats can coexist cleanly in the same project/issue.
    """
    if rendered_body:
        if _JE_HTML_RE.search(rendered_body):
            return "html"
        if _JE_WIKI_RE.search(rendered_body):
            return "jira"
    if read_mode != "jeditor_auto":
        return "jira"
    if raw_body and _BLOCK_HTML_RE.search(raw_body):
        return "html"
    return "jira"


def preprocess_jeditor_html_for_pandoc(html: str) -> str:
    """Normalize JEditor HTML wrappers before passing to ``pandoc -f html -t gfm``."""
    out = _JE_CODEBLOCK_LANG_RE.sub(r'<pre class="\1"><code>', html)
    out = _JE_CODEBLOCK_PLAIN_RE.sub("<pre><code>", out)
    out = _IMAGE_WRAP_SPAN_RE.sub(r"\1", out)
    return out


def html_to_markdown(html: str) -> str:
    """Convert JEditor HTML to GitHub-Flavored Markdown via pandoc.

    Falls back to raw HTML with a one-time warning if pandoc is missing or fails.
    """
    if not html:
        return ""
    prepared = preprocess_jeditor_html_for_pandoc(html)
    try:
        result = subprocess.run(
            ["pandoc", "-f", "html", "-t", "gfm", "--wrap=none"],
            input=prepared,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception as e:
        _warn_pandoc_html_read_once(str(e))
        return html

    if result.returncode != 0:
        stderr = (result.stderr or "").strip()
        _warn_pandoc_html_read_once(stderr.splitlines()[0] if stderr else "")
        return html

    return result.stdout.strip("\n")


def _sanitize_markdown_for_html(text: str) -> str:
    """Ensure blank lines before headings, lists, and fenced code blocks."""
    lines = text.split("\n")
    out: list[str] = []
    fence_marker = ""
    for i, line in enumerate(lines):
        fence_match = _FENCE_RE.match(line)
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


def postprocess_pandoc_html_for_jeditor(html: str) -> str:
    """Shape pandoc html5 output into clean JEditor-compatible HTML."""
    out = _PANDOC_PRE_LANG_RE.sub(
        lambda m: (
            '<pre class="jeCodeBlock"><code class="language-'
            f'{m.group(1).split()[0]}">'
        ),
        html,
    )
    out = _PANDOC_PRE_PLAIN_RE.sub('<pre class="jeCodeBlock"><code>', out)
    out = _HEADING_ID_RE.sub(r"<\1>", out)
    out = _TABLE_TR_CLASS_RE.sub("<tr>", out)
    return out.strip("\n")


def markdown_to_jeditor_html(md_text: str) -> str:
    """Convert Markdown to JEditor HTML via pandoc (``gfm-smart`` -> ``html5``)."""
    cleaned = _sanitize_markdown_for_html(md_text)
    try:
        result = subprocess.run(
            [
                "pandoc",
                "--from",
                "gfm-smart",
                "--to",
                "html5",
                "--no-highlight",
                "--wrap=none",
            ],
            input=cleaned,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
    except FileNotFoundError as e:
        raise JeditorConversionError("pandoc is not installed") from e
    except subprocess.TimeoutExpired as e:
        raise JeditorConversionError("pandoc timed out") from e
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or "").strip()
        msg = "pandoc failed"
        if detail:
            msg = f"{msg}: {detail}"
        raise JeditorConversionError(msg) from e

    return postprocess_pandoc_html_for_jeditor(result.stdout)
