"""Jira server selection shared by CLI, HTTP, cache, and rendering layers."""

from __future__ import annotations

import urllib.parse

from cubrid_jira.profiles import ServerProfile, profile_by_name, profile_for_server

DEFAULT_SERVER = "https://jira.cubrid.org"

KNOWN_SERVER_SHORTHANDS: dict[str, str] = {
    "org": "https://jira.cubrid.org",
    "jira.cubrid.org": "https://jira.cubrid.org",
    "com": "http://jira.cubrid.com",
    "jira.cubrid.com": "http://jira.cubrid.com",
}


class ServerValidationError(ValueError):
    """Raised when --server or --profile is invalid or violates a pinned entry point."""


def normalize_server(server: str) -> str:
    """Return a canonical base URL without trailing slashes.

    Known hostnames/aliases without a scheme (``jira.cubrid.com``, ``com``,
    ``jira.cubrid.org``, ``org``) expand to their documented default scheme
    (plain ``http://`` for ``jira.cubrid.com``, ``https://`` for
    ``jira.cubrid.org``). Unknown scheme-less strings are rejected cleanly.
    """
    stripped = server.strip().rstrip("/")
    lower = stripped.lower()
    if lower in KNOWN_SERVER_SHORTHANDS:
        return KNOWN_SERVER_SHORTHANDS[lower]
    parsed = urllib.parse.urlsplit(stripped)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ServerValidationError(
            f"--server must include http:// or https:// (got {server!r}); "
            "known shortcuts: jira.cubrid.org, jira.cubrid.com."
        )
    return stripped


def server_from_browse_url(issue: str) -> str | None:
    """Return the Jira base URL encoded in a full ``.../browse/KEY`` URL."""
    parsed = urllib.parse.urlsplit(issue)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    marker = "/browse/"
    if marker not in parsed.path:
        return None
    prefix, _key = parsed.path.rsplit(marker, 1)
    return normalize_server(
        urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, prefix, "", ""))
    )


def select_server(issue: str, explicit_server: str | None = None) -> str:
    """Select a server, rejecting contradictory explicit and URL choices."""
    inferred = server_from_browse_url(issue)
    explicit = normalize_server(explicit_server) if explicit_server else None
    if explicit and inferred:
        explicit_host = urllib.parse.urlsplit(explicit).hostname
        inferred_host = urllib.parse.urlsplit(inferred).hostname
        if (
            explicit_host is None
            or inferred_host is None
            or explicit_host.lower() != inferred_host.lower()
        ):
            raise ValueError(
                f"--server {explicit!r} conflicts with browse URL server "
                f"{inferred!r}"
            )
    return explicit or inferred or DEFAULT_SERVER


def resolve_server_and_profile(
    issue: str,
    explicit_server: str | None = None,
    *,
    explicit_profile: str | None = None,
    pinned_profile: str | None = None,
) -> tuple[str, ServerProfile]:
    """Resolve the active server URL and :class:`ServerProfile` for CLI handlers.

    Enforces:
    - ``pinned_profile`` (from ``cubrid-jira-org`` / ``cubrid-jira-com``) rejects
      mismatched ``--profile``, ``--server``, or browse URLs with
      :class:`ServerValidationError` (mapped to exit code 2).
    - ``--profile`` conflicting with ``--server`` or browse URL raises
      :class:`ServerValidationError`.
    - Browse URL vs ``--server`` mismatch on the unpinned ``cubrid-jira``
      binary keeps raising ``ValueError`` (mapped to exit code 1 for
      backward compatibility).
    """
    pinned = profile_by_name(pinned_profile) if pinned_profile else None
    chosen_profile = profile_by_name(explicit_profile) if explicit_profile else None

    if pinned and chosen_profile and chosen_profile.name != pinned.name:
        raise ServerValidationError(
            f"--profile {chosen_profile.name!r} is not allowed on "
            f"cubrid-jira-{pinned.name} (pinned to {pinned.base_url})"
        )

    inferred = server_from_browse_url(issue)
    explicit = normalize_server(explicit_server) if explicit_server else None

    if pinned:
        if explicit:
            explicit_prof = profile_for_server(explicit)
            if explicit_prof.name != pinned.name:
                raise ServerValidationError(
                    f"--server {explicit!r} conflicts with cubrid-jira-{pinned.name} "
                    f"(expected {pinned.base_url})"
                )
        if inferred:
            inferred_prof = profile_for_server(inferred)
            if inferred_prof.name != pinned.name:
                raise ServerValidationError(
                    f"browse URL server {inferred!r} conflicts with "
                    f"cubrid-jira-{pinned.name} (expected {pinned.base_url})"
                )
        server = explicit or inferred or pinned.base_url
        return server, profile_for_server(server)

    if chosen_profile:
        if explicit:
            explicit_prof = profile_for_server(explicit)
            if explicit_prof.name != chosen_profile.name:
                raise ServerValidationError(
                    f"--server {explicit!r} conflicts with --profile {chosen_profile.name!r}"
                )
        if inferred:
            inferred_prof = profile_for_server(inferred)
            if inferred_prof.name != chosen_profile.name:
                raise ServerValidationError(
                    f"browse URL server {inferred!r} conflicts with "
                    f"--profile {chosen_profile.name!r}"
                )
        server = explicit or inferred or chosen_profile.base_url
        return server, profile_for_server(server)

    server = select_server(issue, explicit_server)
    return server, profile_for_server(server)
