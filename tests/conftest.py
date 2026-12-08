"""Shared fixtures for cubrid-jira-fetcher tests."""

from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass, field

import pytest

from cubrid_jira.auth import resolve_credentials_optional


def _pandoc_has_jira_reader_and_writer() -> bool:
    if shutil.which("pandoc") is None:
        return False
    try:
        for flag in ("--list-input-formats", "--list-output-formats"):
            result = subprocess.run(
                ["pandoc", flag],
                capture_output=True,
                text=True,
                check=True,
                timeout=5,
            )
            if "jira" not in result.stdout.splitlines():
                return False
    except (OSError, subprocess.SubprocessError):
        return False
    return True


PANDOC_HAS_JIRA = _pandoc_has_jira_reader_and_writer()


def _pandoc_version() -> str | None:
    """The local pandoc's version, or None without a pandoc that reads Jira."""
    if not PANDOC_HAS_JIRA:
        return None
    try:
        first_line = subprocess.run(
            ["pandoc", "--version"],
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        ).stdout.splitlines()[0]
    except (OSError, IndexError, subprocess.SubprocessError):
        return None
    match = re.match(r"pandoc(?:\.exe)? (\S+)", first_line)
    return match.group(1) if match else None


PANDOC_VERSION = _pandoc_version()


def _skip_reason(report) -> str:
    longrepr = report.longrepr
    message = longrepr[2] if isinstance(longrepr, tuple) else str(longrepr)
    return message.removeprefix("Skipped: ")


def pytest_terminal_summary(terminalreporter) -> None:
    """Say so when the render oracle skipped its Markdown cases.

    The repo's ``-q`` addopts hides pytest's skip summary, and a skipped
    oracle is a weaker oracle, so this prints one line with the count and the
    reason, which names both pandoc versions.
    """
    import render_snapshot  # it imports this module, so not at the top

    reason = render_snapshot.markdown_skip_reason(
        PANDOC_VERSION, render_snapshot.load_snapshot().pandoc
    )
    if reason is None:
        return
    skipped = sum(
        _skip_reason(report) == reason
        for report in terminalreporter.stats.get("skipped", [])
    )
    if skipped:
        hint = (
            " Run `just render-snapshot --adopt-pandoc` to record this pandoc."
            if PANDOC_VERSION
            else ""
        )
        terminalreporter.write_line(
            f"render oracle: {skipped} Markdown tests skipped, {reason}.{hint}",
            yellow=True,
        )


@pytest.fixture(autouse=True)
def _stub_credentials(monkeypatch, request, tmp_path_factory):
    """Make sure auth.resolve_credentials() never touches the user's real netrc.

    resolve_credentials_optional is memoized per process (one netrc parse per
    run), so the cache must be reset around every test or the first test's
    credentials would leak into the rest of the suite.

    Live tests keep the user's real credentials: the fake ones would reach
    jira.cubrid.org and count as failed logins toward the CAPTCHA lockout.
    """
    resolve_credentials_optional.cache_clear()
    if request.node.get_closest_marker("live") is None:
        monkeypatch.setenv("CUBRID_JIRA_USER", "testuser")
        monkeypatch.setenv("CUBRID_JIRA_PASSWORD", "testpw")
        monkeypatch.setenv("CUBRID_JIRA_COM_USER", "testuser_com")
        monkeypatch.setenv("CUBRID_JIRA_COM_PASSWORD", "testpw_com")
        monkeypatch.setenv(
            "CUBRID_JIRA_DEFAULTS",
            str(tmp_path_factory.mktemp("defaults") / "nonexistent.toml"),
        )
    yield
    resolve_credentials_optional.cache_clear()


@pytest.fixture(autouse=True)
def _fast_retries(monkeypatch):
    """Skip the 1.5s backoff inside JiraClient retries so tests run fast."""
    import cubrid_jira.http as client_mod
    monkeypatch.setattr(client_mod.time, "sleep", lambda _s: None)
    yield


class _FakeResponse:
    def __init__(self, body: bytes, url: str):
        self._body = body
        self._url = url
        self._pos = 0

    def geturl(self) -> str:
        return self._url

    def read(self, size: int = -1) -> bytes:
        # Supports chunked reads (read(65536)) for download streaming as well
        # as the read-everything calls the JSON helpers use.
        if size is None or size < 0:
            chunk = self._body[self._pos:]
            self._pos = len(self._body)
        else:
            chunk = self._body[self._pos:self._pos + size]
            self._pos += len(chunk)
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


@dataclass
class RecordedRequest:
    method: str
    url: str
    headers: dict
    body: bytes | None


@dataclass
class FakeJiraServer:
    """A pluggable fake for ``urllib.request.urlopen``.

    Use ``server.route(method, suffix, response=..., raise_=..., status=...)``
    to register canned responses. ``urlopen`` matches by suffix so tests don't
    have to repeat the base URL.
    """

    routes: list = field(default_factory=list)
    requests: list[RecordedRequest] = field(default_factory=list)

    def route(self, method: str, suffix: str, *, response=None, raise_=None, status: int = 200):
        self.routes.append((method.upper(), suffix, response, raise_, status))

    def urlopen(self, req, timeout=None):  # signature must match stdlib
        method = req.get_method().upper()
        url = req.full_url
        body = req.data
        # CookieJar.add_cookie_header() writes Cookie to unredirected_hdrs,
        # not headers — merge both so tests can assert cookie continuity.
        merged = dict(req.headers)
        merged.update(req.unredirected_hdrs)
        self.requests.append(
            RecordedRequest(method=method, url=url, headers=merged, body=body)
        )
        for r_method, suffix, response, raise_, status in self.routes:
            if r_method != method:
                continue
            if not url.endswith(suffix):
                continue
            if raise_ is not None:
                if isinstance(raise_, urllib.error.HTTPError):
                    raise raise_
                raise raise_
            payload: bytes
            if response is None:
                payload = b""
            elif isinstance(response, (dict, list)):
                payload = json.dumps(response).encode("utf-8")
            elif isinstance(response, bytes):
                payload = response
            else:
                payload = str(response).encode("utf-8")
            return _FakeResponse(payload, url)
        raise AssertionError(f"Unexpected request: {method} {url}")


@pytest.fixture
def fake_server(monkeypatch):
    server = FakeJiraServer()
    monkeypatch.setattr(urllib.request, "urlopen", server.urlopen)
    return server


def make_http_error(code: int, body: str = "") -> urllib.error.HTTPError:
    """Build an HTTPError with a readable body, like the stdlib raises."""
    return urllib.error.HTTPError(
        url="http://jira.cubrid.org/whatever",
        code=code,
        msg=f"HTTP {code}",
        hdrs=None,
        fp=io.BytesIO(body.encode("utf-8")),
    )
