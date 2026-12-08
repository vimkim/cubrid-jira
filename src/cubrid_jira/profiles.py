"""Server profile definitions for jira.cubrid.org, jira.cubrid.com, and custom servers.

Layering rule
-------------
PURE module — no ``urllib``, no ``subprocess``.
"""

from __future__ import annotations

from dataclasses import dataclass, field


def _split_scheme_and_host(server: str) -> tuple[str, str]:
    """Extract (scheme, host) from a URL or bare host without importing urllib."""
    raw = server.strip()
    scheme = ""
    rest = raw
    if "://" in raw:
        scheme, _, rest = raw.partition("://")
        scheme = scheme.lower()
    authority = rest.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    if "@" in authority:
        authority = authority.rsplit("@", 1)[1]
    host = authority.split(":", 1)[0].lower()
    return scheme, host


@dataclass(frozen=True)
class ServerProfile:
    """Behavior and policy defaults bound to a JIRA installation."""

    name: str
    base_url: str
    default_scheme: str
    allow_anonymous_read: bool
    read_body_mode: str  # "wiki" | "jeditor_auto"
    default_write_format: str  # "jira" | "html"
    inline_markup_guard: bool
    cache_namespace: str | None
    issuetype_aliases: dict[str, str] = field(default_factory=dict)
    cbrd_policies: bool = False
    link_types: tuple[str, ...] = ("Blocks", "Cloners", "Duplicate", "Relates")
    known_projects: frozenset[str] = frozenset()
    kanban_supported: bool = False
    convert_wizard_supported: bool = False


ORG_PROFILE = ServerProfile(
    name="org",
    base_url="https://jira.cubrid.org",
    default_scheme="https",
    allow_anonymous_read=True,
    read_body_mode="wiki",
    default_write_format="jira",
    inline_markup_guard=True,
    cache_namespace=None,
    issuetype_aliases={},
    cbrd_policies=True,
    link_types=("Blocks", "Cloners", "Duplicate", "Relates"),
    known_projects=frozenset({
        "CBRD", "CUBRIDQA", "APIS", "TOOLS", "CUBVEC", "CUBRIDMAN",
        "PORTING", "AFFILIATES", "LETS", "LETSAA", "ENGINE",
        "JIRAIMPROVE", "NGRINDER", "TES", "CUBRIDSUS",
    }),
    kanban_supported=True,
    convert_wizard_supported=True,
)

COM_PROFILE = ServerProfile(
    name="com",
    base_url="http://jira.cubrid.com",
    default_scheme="http",
    allow_anonymous_read=False,
    read_body_mode="jeditor_auto",
    default_write_format="html",
    inline_markup_guard=False,
    cache_namespace="jira.cubrid.com",
    # Bidirectional Korean/English issue type aliases observed on jira.cubrid.com.
    issuetype_aliases={
        "sub-task": "부작업",
        "부작업": "Sub-task",
        "task": "작업",
        "작업": "Task",
        "bug": "버그",
        "버그": "Bug",
        "story": "이야기",
        "이야기": "Story",
        "epic": "큰틀",
        "큰틀": "Epic",
    },
    cbrd_policies=False,
    link_types=(
        "Blocks",
        "Cloners",
        "Duplicate",
        "Relates",
        "Git Code Review",
        "Problem/Incident",
    ),
    known_projects=frozenset({
        "RND", "OFFICE", "SUPPORT", "CUBRID", "CTC", "DIDC",
        "GDBMS", "CUBANN", "FLEXWORK", "STUDY", "TEMP",
        "KBTEST", "NHNPAYC", "NIRSKJ", "NIRSDJ",
    }),
    kanban_supported=False,
    convert_wizard_supported=False,
)

PROFILES: dict[str, ServerProfile] = {
    "org": ORG_PROFILE,
    "com": COM_PROFILE,
}

HOST_TO_PROFILE: dict[str, ServerProfile] = {
    "jira.cubrid.org": ORG_PROFILE,
    "jira.cubrid.com": COM_PROFILE,
}


def profile_by_name(name: str) -> ServerProfile:
    """Return the built-in profile for ``org`` or ``com``."""
    key = name.strip().lower()
    if key not in PROFILES:
        raise ValueError(f"Unknown server profile {name!r}; expected one of: org, com")
    return PROFILES[key]


def profile_for_server(server: str) -> ServerProfile:
    """Resolve the :class:`ServerProfile` for a normalized server URL or hostname."""
    raw = server.strip().rstrip("/")
    lower = raw.lower()
    if lower in PROFILES:
        return PROFILES[lower]
    if lower in HOST_TO_PROFILE:
        return HOST_TO_PROFILE[lower]
    scheme, host = _split_scheme_and_host(raw)
    if host in HOST_TO_PROFILE:
        return HOST_TO_PROFILE[host]
    return ServerProfile(
        name="custom",
        base_url=raw,
        default_scheme=scheme or "https",
        allow_anonymous_read=True,
        read_body_mode="wiki",
        default_write_format="jira",
        inline_markup_guard=True,
        cache_namespace=host or None,
        issuetype_aliases={},
        cbrd_policies=False,
        link_types=(
            "Blocks",
            "Cloners",
            "Duplicate",
            "Relates",
            "Git Code Review",
            "Problem/Incident",
        ),
        known_projects=frozenset(),
        kanban_supported=False,
        convert_wizard_supported=True,
    )


def other_profile_for_project(
    project_key: str, active: ServerProfile,
) -> ServerProfile | None:
    """Return the opposing built-in profile if ``project_key`` clearly belongs to it."""
    proj = project_key.strip().upper()
    if not proj or proj in active.known_projects:
        return None
    for candidate in PROFILES.values():
        if candidate.name != active.name and proj in candidate.known_projects:
            return candidate
    return None
