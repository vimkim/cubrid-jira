"""cubrid-jira: parent CLI with read + write subcommands.

Subcommands
-----------
search      Live-first read of ONE issue by key; refreshes cached markdown.
jql         GET  /rest/api/2/search — list issues matching a JQL query.
create      POST /rest/api/2/issue
comment     POST /rest/api/2/issue/{key}/comment
link        POST /rest/api/2/issueLink
unlink      GET  /rest/api/2/issue/{key}?fields=issuelinks  +  DELETE /rest/api/2/issueLink/{id}
transition  GET  /rest/api/2/issue/{key}/transitions  +  POST same path
assign      PUT  /rest/api/2/issue/{key}/assignee

All write subcommands accept ``--dry-run`` (default), ``--yes`` (required for
live writes), ``--server URL``, ``-d/--dir`` for the cache directory, and
``--output {text,json}`` to switch between human-readable status and a
single-line JSON result object for downstream pipelines.
"""

from __future__ import annotations

import argparse
import datetime
import difflib
import fnmatch
import hashlib
import html as html_lib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import NoReturn

from cubrid_jira.auth import resolve_credentials
from cubrid_jira.cache import (
    invalidate,
    resolve_attachment_dir,
    resolve_backup_dir,
    resolve_cache_dir,
    resolve_createmeta_path,
    resolve_field_map_path,
)
from cubrid_jira.defaults import (
    DefaultsError,
    load_create_defaults,
    merge_create_defaults,
)
from cubrid_jira.fields import (
    AmbiguousFieldError,
    FieldSpecError,
    build_name_index,
    decode_field_value,
    is_custom_field_id,
    load_field_index,
    parse_field_spec,
    resolve_name,
    save_field_index,
)
from cubrid_jira.http import (
    IssueKeyError,
    JiraClient,
    JiraError,
    download_file,
    exit_code_for_http,
    fetch_issue,
    parse_issue_key,
    search_issues,
)
from cubrid_jira.jeditor import (
    JeditorConversionError,
    detect_body_format,
    markdown_to_jeditor_html,
)
from cubrid_jira.markdown import (
    MarkdownConversionError,
    format_search_results_markdown,
    markdown_to_jira_body,
)
from cubrid_jira.meta import (
    CreateMetaError,
    extract_project_meta,
    load_createmeta_cache,
    priority_on_create_screen,
    resolve_issue_type,
    save_createmeta_cache,
    validate_create_fields,
)
from cubrid_jira.patch import (
    PatchError,
    apply_replacements,
    load_patch_specs,
    sha256_text,
    unified_diff_text,
    verify_body_match,
)
from cubrid_jira.profiles import (
    COM_PROFILE,
    ORG_PROFILE,
    ServerProfile,
    other_profile_for_project,
    profile_for_server,
)
from cubrid_jira.session import SessionClient, WizardHTTPError, WizardRedirectError
from cubrid_jira.server import (
    DEFAULT_SERVER,
    ServerValidationError,
    resolve_server_and_profile,
    select_server,
)
from cubrid_jira.spacing import (
    InlineMarkupError,
    check_inline_markup,
    find_markup_contacts,
    format_contacts,
    normalize_jira_inline_spacing,
)
from cubrid_jira.walk import fetch_recursive, save_issue
from cubrid_jira.wizard import (
    ISSUE_WIZARD,
    SUBTASK_WIZARD,
    build_issue_step1,
    build_issue_step3,
    build_issue_step4,
    build_subtask_step1,
    build_subtask_step3,
    build_subtask_step4,
    WizardXsrfError,
    check_xsrf,
    parse_form,
    resolve_issuetype_id,
)

EXIT_CONFLICT = 6
ALLOWED_LINK_TYPES = ("Blocks", "Cloners", "Duplicate", "Relates")
AFFECTS_VERSION_REQUIRED_PROJECTS = frozenset({"CBRD"})
AFFECTS_VERSION_REQUIRED_TYPE = "correct error"
AFFECTS_VERSION_ALIASES = {"11.5": "guava"}
AFFECTS_LATER_VERSIONS_FIELD_ID = "customfield_214134"
AFFECTS_LATER_VERSIONS_PROJECTS = frozenset({"CBRD"})
AFFECTS_LATER_VERSIONS_OPTION = [{"value": "Yes"}]
AFFECTS_LATER_VERSIONS_CHAIN = ("10.2", "11.0", "11.2", "11.3", "11.4", "guava")
AFFECTS_LATER_VERSIONS_STARTS = frozenset(AFFECTS_LATER_VERSIONS_CHAIN[:-1])
# Company rule: Planned Version(s) is managed exclusively by triage
# (cubrid todo / hornetmj); developers set Affects Version/s instead.
PLANNED_VERSION_FIELD_ID = "customfield_210441"
PLANNED_VERSION_FIELD_NAMES = frozenset({
    "planned version",
    "planned version(s)",
    "planned versions",
    "target version",
    "target version(s)",
})
PLANNED_VERSION_POLICY_ERROR = (
    "Planned Version(s) (customfield_210441) is reserved for triage "
    "(cubrid todo / hornetmj) and must not be set or modified by developers. "
    "Use --affects-version for Affects Version/s instead "
    "(or --fix-version when resolving via Check in fix). "
    "Only on update for the narrow exception where a huckleberry issue merged "
    "into develop (guava) may you pass --allow-planned-version."
)
PLANNED_VERSION_COMMENT_RE = re.compile(
    r"(?<![A-Za-z])planned\s+version(?:\(s\)|s)?(?![A-Za-z])",
    re.IGNORECASE,
)
PLANNED_VERSION_COMMENT_SCOPE_RE = re.compile(
    r"트리아지\s*참고|별도\s*배정|담당(?:자)?\s*미정|담당(?:자)?(?:는|은)?\s*트리아지|"
    r"배정(?:은|과)\s*(?:트리아지|무관)|할당\s*요청\s*아님|"
    r"제가\s*(?:담당|맡아)|직접\s*(?:담당|진행)|담당\s*진행\s*예정|본인\s*담당|"
    r"(?<![A-Za-z])(?:triage[- ]only|unassigned|self[- ]assigned)(?![A-Za-z])",
    re.IGNORECASE,
)
AI_COMMENT_MARKER_RE = re.compile(
    r"(?<![A-Za-z])AI\s*(?:작성|댓글|에이전트|생성|agent(?![A-Za-z]))|"
    r"(?:\[|\()AI(?:\s*[/:\]\)]|(?![A-Za-z]))",
    re.IGNORECASE,
)


def validate_planned_version_comment(
    body: str,
    *,
    enforce_cbrd: bool,
    allow_planned_version_comment: bool = False,
) -> None:
    """Require assignment scope and AI marker on org comments mentioning Planned Version."""
    if not enforce_cbrd or allow_planned_version_comment:
        return
    if not PLANNED_VERSION_COMMENT_RE.search(body):
        return
    has_scope = bool(PLANNED_VERSION_COMMENT_SCOPE_RE.search(body))
    has_ai = bool(AI_COMMENT_MARKER_RE.search(body))
    if has_scope and has_ai:
        return

    missing: list[str] = []
    if not has_scope:
        missing.append(
            "assignment scope (state whether this is triage-only/unassigned, "
            "e.g. '트리아지 참고' / '담당자는 트리아지에서 별도 배정', "
            "or self-assigned, e.g. '제가 맡아 진행할 예정')"
        )
    if not has_ai:
        missing.append("AI-authored marker (e.g. '[AI 작성]' or '(AI 작성)')")
    raise ValueError(
        "Comment mentions Planned Version without "
        + " and ".join(missing)
        + ". Avoid requesting Planned Version on unassigned issues unless "
        "explicitly asked; pass --allow-planned-version-comment for "
        "human-authored or factual references."
    )
# A workflow validator (not the screen's `required` flag, which is false)
# rejects this transition with HTTP 400 when the issue has no Fix Version/s.
FIX_VERSION_REQUIRED_TRANSITIONS = frozenset({"check in fix"})
# Version-array fields: `--field` wraps a plain string as [{"name": s}].
VERSION_ARRAY_FIELDS = frozenset({"versions", "fixVersions", PLANNED_VERSION_FIELD_ID})
DRY_RUN_TOKEN_PLACEHOLDER = "<extracted-at-runtime>"
DRY_RUN_ISSUETYPE_PLACEHOLDER = "<resolved-at-runtime>"

# Columns the `jql` text table renders; the request always includes these in
# text mode so a narrowed --fields can't blank out the table.
JQL_DISPLAY_FIELDS = ("summary", "status", "issuetype", "assignee", "updated")
JQL_DEFAULT_FIELDS = ",".join(JQL_DISPLAY_FIELDS)


def _non_negative_int(value: str) -> int:
    """argparse type: reject negative ints (e.g. --max, --start-at)."""
    ivalue = int(value)
    if ivalue < 0:
        raise argparse.ArgumentTypeError(f"must be >= 0, got {value!r}")
    return ivalue


# --------------------------------------------------------------------------- #
# Pure payload builders — kept side-effect-free so tests can call them directly.
# --------------------------------------------------------------------------- #

def normalize_affects_versions(
    versions: list[str] | None,
    *,
    apply_aliases: bool = True,
) -> tuple[list[str] | None, list[tuple[str, str]]]:
    """Normalize ``--affects-version`` inputs and map aliases like ``11.5`` -> ``guava``."""
    if versions is None:
        return None, []
    normalized: list[str] = []
    remapped: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw in versions:
        cleaned = raw.strip()
        if not cleaned:
            raise ValueError("--affects-version must not be empty")
        mapped = AFFECTS_VERSION_ALIASES.get(cleaned, cleaned) if apply_aliases else cleaned
        if mapped != cleaned:
            remapped.append((cleaned, mapped))
        if mapped not in seen:
            seen.add(mapped)
            normalized.append(mapped)
    return normalized, remapped


def normalize_fix_versions(versions: list[str] | None) -> list[str] | None:
    """Strip and de-duplicate ``--fix-version`` inputs; reject empty names."""
    if versions is None:
        return None
    normalized: list[str] = []
    for raw in versions:
        cleaned = raw.strip()
        if not cleaned:
            raise ValueError("--fix-version must not be empty")
        if cleaned not in normalized:
            normalized.append(cleaned)
    return normalized


def normalize_planned_versions(
    versions: list[str] | None,
    *,
    apply_aliases: bool = True,
) -> tuple[list[str] | None, list[tuple[str, str]]]:
    """Normalize ``--planned-version`` inputs and map aliases like ``11.5`` -> ``guava``."""
    if versions is None:
        return None, []
    normalized: list[str] = []
    remapped: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw in versions:
        cleaned = raw.strip()
        if not cleaned:
            raise ValueError("--planned-version must not be empty")
        mapped = AFFECTS_VERSION_ALIASES.get(cleaned, cleaned) if apply_aliases else cleaned
        if mapped != cleaned:
            remapped.append((cleaned, mapped))
        if mapped not in seen:
            seen.add(mapped)
            normalized.append(mapped)
    return normalized, remapped


def _warn_affects_version_aliases(remapped: list[tuple[str, str]]) -> None:
    for src, dst in remapped:
        print(
            f"Note: normalized Affects Version {src!r} -> {dst!r}.",
            file=sys.stderr,
        )


def _warn_planned_version_aliases(remapped: list[tuple[str, str]]) -> None:
    for src, dst in remapped:
        print(
            f"Note: normalized Planned Version {src!r} -> {dst!r}.",
            file=sys.stderr,
        )


def expand_affects_later_versions(versions: list[str]) -> list[str]:
    """Validate a starting major version and compute JIRA's expanded Affects Version/s.

    JIRA's Affects Later Versions checkbox (customfield_214134) requires a
    starting major version from ``10.2, 11.0, 11.2, 11.3, 11.4`` and appends
    every subsequent version in ``AFFECTS_LATER_VERSIONS_CHAIN`` up to
    ``guava`` on save. ``10.1``, ``11.1``, patch-only, and ``guava``-only
    inputs do not satisfy the checkbox rule.
    """
    indices = [
        AFFECTS_LATER_VERSIONS_CHAIN.index(v)
        for v in versions
        if v in AFFECTS_LATER_VERSIONS_STARTS
    ]
    if not indices:
        raise ValueError(
            "Affects Later Versions requires a starting major version from "
            "10.2, 11.0, 11.2, 11.3, 11.4 (10.1, 11.1, patch-only, and "
            "guava-only are invalid with --affects-later-versions)."
        )
    min_idx = min(indices)
    expanded: list[str] = []
    seen: set[str] = set()
    for v in [*versions, *AFFECTS_LATER_VERSIONS_CHAIN[min_idx:]]:
        if v not in seen:
            seen.add(v)
            expanded.append(v)
    return expanded


def _extract_version_names(raw: object) -> list[str]:
    if not isinstance(raw, list):
        return []
    names: list[str] = []
    for item in raw:
        if isinstance(item, dict) and item.get("name"):
            names.append(str(item["name"]).strip())
    return [n for n in names if n]


def build_create_payload(
    project: str,
    issue_type: str,
    summary: str,
    *,
    issue_type_id: str | None = None,
    parent: str | None = None,
    description: str | None = None,
    priority: str | None = None,
    assignee: str | None = None,
    labels: list[str] | None = None,
    components: list[str] | None = None,
    affects_versions: list[str] | None = None,
    affects_later_versions: bool = False,
    custom_fields: dict[str, object] | None = None,
) -> dict:
    issuetype_obj = (
        {"id": issue_type_id} if issue_type_id is not None else {"name": issue_type}
    )
    fields: dict = {
        "project": {"key": project},
        "summary": summary,
        "issuetype": issuetype_obj,
    }
    if parent is not None:
        fields["parent"] = {"key": parent}
    if priority:
        fields["priority"] = {"name": priority}
    if description is not None:
        fields["description"] = description
    if assignee:
        fields["assignee"] = {"name": assignee}
    if labels:
        fields["labels"] = list(labels)
    if components:
        fields["components"] = [{"name": c} for c in components]
    if affects_versions:
        fields["versions"] = [{"name": v} for v in affects_versions]
    if affects_later_versions:
        fields[AFFECTS_LATER_VERSIONS_FIELD_ID] = [
            dict(opt) for opt in AFFECTS_LATER_VERSIONS_OPTION
        ]
    if custom_fields:
        for k, v in custom_fields.items():
            fields[k] = v
    return {"fields": fields}


def build_update_payload(
    *,
    summary: str | None = None,
    description: str | None = None,
    priority: str | None = None,
    labels: list[str] | None = None,
    components: list[str] | None = None,
    affects_versions: list[str] | None = None,
    affects_later_versions: bool | None = None,
    fix_versions: list[str] | None = None,
    planned_versions: list[str] | None = None,
    custom_fields: dict[str, object] | None = None,
) -> dict:
    # labels/components/versions/fixVersions/customfield_210441/customfield_214134
    # use `is not None` so callers can deliberately pass [] / False to *clear*
    # the field — Jira treats absent keys and empty lists differently.
    fields: dict = {}
    if summary is not None:
        fields["summary"] = summary
    if description is not None:
        fields["description"] = description
    if priority is not None:
        fields["priority"] = {"name": priority}
    if labels is not None:
        fields["labels"] = list(labels)
    if components is not None:
        fields["components"] = [{"name": c} for c in components]
    if affects_versions is not None:
        fields["versions"] = [{"name": v} for v in affects_versions]
    if affects_later_versions is True:
        fields[AFFECTS_LATER_VERSIONS_FIELD_ID] = [
            dict(opt) for opt in AFFECTS_LATER_VERSIONS_OPTION
        ]
    elif affects_later_versions is False:
        fields[AFFECTS_LATER_VERSIONS_FIELD_ID] = []
    if fix_versions is not None:
        fields["fixVersions"] = [{"name": v} for v in fix_versions]
    if planned_versions is not None:
        fields[PLANNED_VERSION_FIELD_ID] = [{"name": v} for v in planned_versions]
    if custom_fields:
        for k, v in custom_fields.items():
            fields[k] = v
    return {"fields": fields}


def build_link_payload(link_type: str, inward_key: str, outward_key: str) -> dict:
    return {
        "type": {"name": link_type},
        "inwardIssue": {"key": inward_key},
        "outwardIssue": {"key": outward_key},
    }


def build_comment_payload(body: str) -> dict:
    return {"body": body}


def build_comment_update_payload(body: str) -> dict:
    # Identical to build_comment_payload today. Kept separate so future
    # divergence (e.g. an edit-only `visibility` field) doesn't require
    # renaming callers.
    return {"body": body}


def build_transition_payload(
    transition_id: str,
    resolution_id: str | None = None,
    affects_versions: list[str] | None = None,
    fix_versions: list[str] | None = None,
    affects_later_versions: bool = False,
) -> dict:
    payload: dict = {"transition": {"id": transition_id}}
    fields: dict = {}
    if resolution_id is not None:
        fields["resolution"] = {"id": resolution_id}
    if affects_versions:
        fields["versions"] = [{"name": v} for v in affects_versions]
    if affects_later_versions:
        fields[AFFECTS_LATER_VERSIONS_FIELD_ID] = [
            dict(opt) for opt in AFFECTS_LATER_VERSIONS_OPTION
        ]
    if fix_versions:
        fields["fixVersions"] = [{"name": v} for v in fix_versions]
    if fields:
        payload["fields"] = fields
    return payload


def build_assignee_payload(name: str | None) -> dict:
    return {"name": name if name else None}


def resolve_transition_id(transitions: list[dict], wanted_name: str) -> str:
    target = wanted_name.strip().lower()
    matches = [
        t for t in transitions
        if str(t.get("name", "")).strip().lower() == target
    ]
    if not matches:
        available = ", ".join(repr(t.get("name", "?")) for t in transitions) or "(none)"
        raise ValueError(
            f"No transition named {wanted_name!r}. Available: {available}"
        )
    if len(matches) > 1:
        raise ValueError(
            f"Ambiguous transition name {wanted_name!r}: matched {len(matches)} transitions"
        )
    return str(matches[0]["id"])


def transition_resolution_field(transition: dict) -> dict | None:
    """The transition screen's ``resolution`` field, or None if it has none.

    Needs transitions fetched with ``expand=transitions.fields``.
    """
    field = (transition.get("fields") or {}).get("resolution")
    return field if isinstance(field, dict) else None


def transition_versions_field(transition: dict) -> dict | None:
    """The transition screen's ``versions`` (Affects Version/s) field, or None."""
    field = (transition.get("fields") or {}).get("versions")
    return field if isinstance(field, dict) else None


def transition_affects_later_field(transition: dict) -> dict | None:
    """The transition screen's ``Affects Later Versions`` field, or None."""
    field = (transition.get("fields") or {}).get(AFFECTS_LATER_VERSIONS_FIELD_ID)
    return field if isinstance(field, dict) else None


def transition_fix_versions_field(transition: dict) -> dict | None:
    """The transition screen's ``fixVersions`` (Fix Version/s) field, or None."""
    field = (transition.get("fields") or {}).get("fixVersions")
    return field if isinstance(field, dict) else None


def transition_requires_fix_version(transition: dict) -> bool:
    """True when JIRA rejects ``transition`` on an issue without Fix Version/s.

    ``Check in fix`` is enforced by a workflow validator, so its screen field
    reports ``required: false``; the name decides for it.
    """
    name = str(transition.get("name", "")).strip().casefold()
    if name in FIX_VERSION_REQUIRED_TRANSITIONS:
        return True
    field = transition_fix_versions_field(transition)
    return bool(field and field.get("required"))


def resolve_fix_versions(transition: dict, wanted: list[str]) -> list[str]:
    """Match ``--fix-version`` names against the transition screen's allowed values.

    Matching ignores case and returns JIRA's spelling. A screen without
    ``allowedValues`` passes the names through unchanged.
    """
    field = transition_fix_versions_field(transition)
    name = transition.get("name", "?")
    if field is None:
        raise ValueError(f"Transition {name!r} has no Fix Version/s field")
    allowed = [
        str(v.get("name", "")) for v in field.get("allowedValues") or []
        if isinstance(v, dict) and v.get("name")
    ]
    if not allowed:
        return list(wanted)
    by_key: dict[str, str] = {}
    for a in allowed:
        by_key.setdefault(a.strip().casefold(), a)
    resolved: list[str] = []
    for w in wanted:
        hit = by_key.get(w.strip().casefold())
        if hit is None:
            close = difflib.get_close_matches(w, allowed, n=5, cutoff=0.5)
            hint = (
                f" Close matches: {', '.join(repr(c) for c in close)}."
                if close else ""
            )
            raise ValueError(
                f"Fix Version {w!r} is not allowed for transition {name!r} "
                f"({len(allowed)} versions allowed).{hint}"
            )
        if hit not in resolved:
            resolved.append(hit)
    return resolved


def compact_transition(transition: dict) -> dict:
    """Listing form of a transition: small and agent-friendly.

    ``fields`` (every transition-screen field with its allowed values) is large
    and mostly irrelevant to agents; only ``resolution`` and ``versions``
    metadata are kept, plus ``fixVersions`` when the transition requires it. ``to`` (the target status) is cut to its ``id`` and
    ``name``, dropping the self/iconUrl/statusCategory noise.
    """
    out = {k: v for k, v in transition.items() if k != "fields"}
    to = out.get("to")
    if isinstance(to, dict):
        out["to"] = {k: to[k] for k in ("id", "name") if k in to}
    field = transition_resolution_field(transition)
    if field is not None:
        out["resolution"] = {
            "required": bool(field.get("required")),
            "allowed": [
                str(v.get("name", "?")) for v in field.get("allowedValues") or []
            ],
        }
    vfield = transition_versions_field(transition)
    if vfield is not None:
        out["versions"] = {
            "required": bool(vfield.get("required")),
        }
    lfield = transition_affects_later_field(transition)
    if lfield is not None:
        out["affectsLaterVersions"] = {
            "required": bool(lfield.get("required")),
        }
    # Most screens carry an optional fixVersions; list it only where it is needed.
    if transition_requires_fix_version(transition):
        out["fixVersions"] = {"required": True}
    return out


def _allowed_resolution_names(field: dict) -> str:
    names = [repr(v.get("name", "?")) for v in field.get("allowedValues") or []]
    return ", ".join(names) or "(none)"


def resolve_resolution(transition: dict, wanted: str | None) -> dict | None:
    """Pick the resolution to send for ``transition``; ``{"id", "name"}`` or None.

    JIRA applies the transition screen's default resolution (``Fixed``) when a
    resolving transition is sent without one, and it cannot be changed in place
    afterwards. So a transition that carries a ``resolution`` field never goes
    out without an explicit, validated ``--resolution``, even when JIRA marks
    the field optional.
    """
    field = transition_resolution_field(transition)
    name = transition.get("name", "?")
    if field is None:
        if wanted is not None:
            raise ValueError(
                f"Transition {name!r} has no resolution field; "
                "drop --resolution."
            )
        return None
    if wanted is None:
        raise ValueError(
            f"Transition {name!r} sets a resolution; pass --resolution NAME. "
            f"Allowed: {_allowed_resolution_names(field)}"
        )
    target = wanted.strip().lower()
    matches = [
        v for v in field.get("allowedValues") or []
        if str(v.get("name", "")).strip().lower() == target
    ]
    if not matches:
        raise ValueError(
            f"Resolution {wanted!r} is not allowed for transition {name!r}. "
            f"Allowed: {_allowed_resolution_names(field)}"
        )
    if len(matches) > 1:
        raise ValueError(
            f"Ambiguous resolution {wanted!r}: matched {len(matches)} values"
        )
    return {"id": str(matches[0]["id"]), "name": str(matches[0]["name"])}


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def _is_dry_run(args) -> bool:
    """Dry-run is the default. --yes flips to live. --dry-run wins if both set."""
    if getattr(args, "dry_run", False):
        return True
    return not getattr(args, "yes", False)


def _output_format(args) -> str:
    return getattr(args, "output", "text")


def _make_client(args) -> JiraClient:
    user, pw = resolve_credentials(args.server)
    return JiraClient(
        args.server,
        user,
        pw,
        dry_run=_is_dry_run(args),
        output_format=_output_format(args),
    )


def _make_session(args) -> SessionClient:
    user, pw = resolve_credentials(args.server)
    return SessionClient(
        args.server,
        user,
        pw,
        dry_run=_is_dry_run(args),
        output_format=_output_format(args),
    )


def _target_body_format(args) -> str:
    """Resolve effective write body format ('jira' or 'html') from flag + profile."""
    explicit = getattr(args, "body_format", None)
    if explicit in ("jira", "html"):
        return explicit
    return _active_profile(args).default_write_format


def _convert_jira_body(
    text: str,
    input_format: str,
    *,
    target_format: str = "jira",
) -> str:
    """Convert a body to Jira wiki markup or JEditor HTML."""
    if input_format == "html":
        return text
    if input_format == "jira":
        return normalize_jira_inline_spacing(text)
    if input_format == "markdown":
        if target_format == "html":
            return markdown_to_jeditor_html(text)
        return markdown_to_jira_body(text)
    raise ValueError(f"unknown body input format: {input_format!r}")


def _render_jira_body(
    text: str,
    input_format: str,
    *,
    target_format: str = "jira",
) -> str:
    """Convert a write body, enforcing the inline-markup guard for Jira wiki only."""
    body = _convert_jira_body(text, input_format, target_format=target_format)
    if input_format == "jira" or (
        input_format == "markdown" and target_format == "jira"
    ):
        check_inline_markup(body)
    return body


def _read_and_render_jira_body(
    body_file: str,
    input_format: str,
    *,
    allow_stdin: bool = False,
    target_format: str = "jira",
) -> str:
    if allow_stdin and body_file == "-":
        text = sys.stdin.read()
    else:
        text = Path(body_file).read_text(encoding="utf-8", newline="")

    try:
        return _render_jira_body(
            text, input_format, target_format=target_format
        )
    except (MarkdownConversionError, JeditorConversionError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    except InlineMarkupError as e:
        if any(c.marker == "{~}" for c in e.contacts):
            print(
                "Error: Jira markup contains invalid/broken inline markup "
                "(e.g. '{~}' subscript artifacts or unspaced '{{'/'}}'):\n"
                f"{e}\nRefusing to send. Replace '~' ranges like '~12~16' or "
                f"add spaces next to markers in {body_file}.",
                file=sys.stderr,
            )
        else:
            print(
                "Error: Jira markup still touches a letter or digit after the spacing "
                f"fix:\n{e}\nRefusing to send. Add a space next to the marker in "
                f"{body_file}, and report the case as a spacing-fix bug.",
                file=sys.stderr,
            )
        sys.exit(1)


def _active_profile(args) -> ServerProfile:
    prof = getattr(args, "_profile", None)
    if isinstance(prof, ServerProfile):
        return prof
    return profile_for_server(getattr(args, "server", DEFAULT_SERVER) or DEFAULT_SERVER)


def _warn_if_opposing_project(project_or_key: str, profile: ServerProfile) -> None:
    proj = project_or_key.split("-", 1)[0].strip().upper()
    other = other_profile_for_project(proj, profile)
    if other is not None:
        print(
            f"Warning: project {proj!r} is typically hosted on {other.base_url} "
            f"(profile={other.name}), but the active server is {profile.base_url} "
            f"(profile={profile.name}).",
            file=sys.stderr,
        )


def _require_read_credentials_if_needed(args) -> None:
    profile = _active_profile(args)
    if not profile.allow_anonymous_read:
        resolve_credentials(args.server)


def _wrap_version_array_value(fid: str, value: object) -> object:
    if fid in VERSION_ARRAY_FIELDS and isinstance(value, str):
        return [{"name": value.strip()}] if value.strip() else []
    return value


def _resolve_custom_fields(
    args,
    client: JiraClient,
    *,
    cbrd_policies: bool | None = None,
    allow_planned_version: bool = False,
) -> dict[str, object]:
    """Translate ``--field FIELD=VALUE`` repetitions into a ``customfield_NNN``
    payload subdict.

    Resolution order per FIELD:
      1. raw ``customfield_\\d+`` id → used verbatim, no network.
      2. display name → resolved against the on-disk name->id cache.
      3. a known field id such as the system id ``fixVersions`` → used
         verbatim (the cache lists ids as well as names).
      4. cache miss → one ``GET /rest/api/2/field`` (executes even in
         dry-run, since GET is a read) refreshes the cache, then re-resolves.

    A plain string sent to a version-array field (``versions``,
    ``fixVersions``, ``customfield_210441``) is wrapped as
    ``[{"name": VALUE}]`` (``""`` clears it).

    Errors are raised as ``FieldSpecError`` / ``AmbiguousFieldError`` —
    the caller is responsible for translating those to a CLI exit.
    """
    specs: list[str] = getattr(args, "fields", None) or []
    if not specs:
        return {}

    enforce_cbrd = (
        _active_profile(args).cbrd_policies
        if cbrd_policies is None
        else cbrd_policies
    )
    block_planned = enforce_cbrd and not allow_planned_version

    # Decode VALUE per spec: a leading `{` or `[` JSON-parses (so select /
    # cascading-select fields can be passed as {"value": "..."}); anything
    # else stays a raw string.
    parsed: list[tuple[str, object]] = []
    for s in specs:
        name, raw_value = parse_field_spec(s)
        if block_planned and (
            name == PLANNED_VERSION_FIELD_ID
            or name.strip().casefold() in PLANNED_VERSION_FIELD_NAMES
        ):
            raise FieldSpecError(PLANNED_VERSION_POLICY_ERROR)
        parsed.append((name, decode_field_value(raw_value)))

    # Fast path: every spec is a raw customfield id; skip the network entirely.
    if all(is_custom_field_id(n) for n, _ in parsed):
        return {n: _wrap_version_array_value(n, v) for n, v in parsed}

    map_path = resolve_field_map_path(
        getattr(args, "dir", None), server=args.server,
    )
    index = load_field_index(map_path)

    def known_ids() -> set[str]:
        return {fid for ids in index.values() for fid in ids}

    needed = [n for n, _ in parsed if not is_custom_field_id(n)]
    ids = known_ids()
    if any(n not in index and n not in ids for n in needed):
        listing = client.request("GET", "/rest/api/2/field")
        # Jira Server returns a bare JSON array; tolerate {"fields": [...]} too.
        if isinstance(listing, dict):
            listing = listing.get("fields", []) or []
        if not isinstance(listing, list):
            listing = []
        index = build_name_index(listing)
        save_field_index(map_path, index)
        ids = known_ids()

    out: dict[str, object] = {}
    for name, value in parsed:
        if is_custom_field_id(name):
            out[name] = _wrap_version_array_value(name, value)
            continue
        fid = resolve_name(name, index)
        if fid is None and name in ids:
            fid = name
        if fid is None:
            raise FieldSpecError(
                f"unknown JIRA field name {name!r}. "
                "Open <server>/rest/api/2/field to list available fields, "
                "or pass the explicit id (e.g. --field customfield_12345=...)."
            )
        out[fid] = _wrap_version_array_value(fid, value)
    if block_planned and PLANNED_VERSION_FIELD_ID in out:
        raise FieldSpecError(PLANNED_VERSION_POLICY_ERROR)
    return out


def _validate_link_type(
    link_type: str,
    allowed_types: tuple[str, ...] = ALLOWED_LINK_TYPES,
) -> None:
    if link_type not in allowed_types:
        allowed = " | ".join(allowed_types)
        print(
            f"Error: --type must be one of [{allowed}]; got {link_type!r}.",
            file=sys.stderr,
        )
        sys.exit(1)


def _emit(
    args,
    client: JiraClient,
    live_result: dict | None,
    dry_run_extra: dict | None = None,
) -> None:
    """Centralised --output json emitter for write subcommands.

    In ``--output json`` mode this prints exactly one line on stdout:
    the dry-run plan (plus ``dry_run_extra`` keys) or the live success
    result. In ``text`` mode it does nothing — the per-command handler is
    responsible for any stderr status lines.
    """
    if _output_format(args) != "json":
        return
    if _is_dry_run(args):
        payload = {"dry_run": True, "requests": client.recorded_requests}
        payload.update(dry_run_extra or {})
    else:
        payload = live_result or {}
    print(json.dumps(payload, ensure_ascii=False))


# --------------------------------------------------------------------------- #
# search (read-only)
# --------------------------------------------------------------------------- #

def _find_cached(key: str, directory: Path) -> list[Path]:
    if not directory.exists():
        return []
    paths = [*directory.glob(f"{key}.md"), *directory.glob(f"{key}-*.md")]
    return sorted(set(paths))


def cmd_search(args) -> None:
    try:
        key = parse_issue_key(args.issue)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    server = args.server
    profile = _active_profile(args)
    _warn_if_opposing_project(key, profile)
    out_dir = resolve_cache_dir(args.dir, server=server)
    out_dir.mkdir(parents=True, exist_ok=True)

    if getattr(args, "raw_description", False):
        if getattr(args, "cache_only", False):
            print("Error: --raw-description cannot be combined with --cache-only.",
                  file=sys.stderr)
            sys.exit(2)
        _require_read_credentials_if_needed(args)
        try:
            data = fetch_issue(key, server=server)
        except JiraError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(exit_code_for_http(e.code))
        fields = data.get("fields") or {}
        rendered_fields = data.get("renderedFields") or {}
        raw_desc = fields.get("description") or ""
        updated = fields.get("updated") or ""
        fmt = detect_body_format(
            raw_desc,
            rendered_fields.get("description"),
            read_mode=profile.read_body_mode,
        )
        digest = hashlib.sha256(raw_desc.encode("utf-8")).hexdigest()
        if _output_format(args) == "json":
            print(json.dumps({
                "key": key,
                "updated": updated,
                "format": fmt,
                "sha256": digest,
                "description": raw_desc,
            }, ensure_ascii=False))
        else:
            print(f"# {key} updated={updated} format={fmt} sha256={digest}", file=sys.stderr)
            sys.stdout.write(raw_desc)
            if raw_desc and not raw_desc.endswith("\n"):
                sys.stdout.write("\n")
        return

    if getattr(args, "cache_only", False):
        cached = _find_cached(key, out_dir)
        if cached:
            print(f"# Found cached: {cached[0].name}", file=sys.stderr)
            print(cached[0].read_text(encoding="utf-8"))
            return
        print(f"Error: No cached markdown for {key}", file=sys.stderr)
        sys.exit(1)

    _require_read_credentials_if_needed(args)

    print(f"# Fetching {key} from {server} ...", file=sys.stderr)
    max_depth = 0 if args.no_recurse else 1
    visited: set[str] = set()
    try:
        fetched = fetch_recursive(
            key, max_depth, visited, out_dir, force=True, server=server,
        )
    except JiraError as e:
        # 401 aborts the walk on the first attempt (CAPTCHA lockout footgun);
        # honor the exit-code contract instead of the generic exit 1.
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(exit_code_for_http(e.code))
    if not fetched:
        print(f"Error: Failed to fetch {key}", file=sys.stderr)
        sys.exit(1)

    cached = _find_cached(key, out_dir)
    if cached:
        print(cached[0].read_text(encoding="utf-8"))
    else:
        print(f"Error: Failed to fetch {key}", file=sys.stderr)
        sys.exit(1)


# --------------------------------------------------------------------------- #
# jql (read-only list search; authenticated when credentials resolve)
# --------------------------------------------------------------------------- #

def cmd_jql(args) -> None:
    _require_read_credentials_if_needed(args)
    output = _output_format(args)
    # JSON returns exactly the requested fields. The text table needs its
    # display columns, so union them in — a narrowed --fields can't blank the
    # table, but any extra fields the user asked for are still fetched.
    if output == "json":
        fields = args.fields
    else:
        requested = [f.strip() for f in args.fields.split(",") if f.strip()]
        fields = ",".join(dict.fromkeys([*JQL_DISPLAY_FIELDS, *requested]))

    try:
        result = search_issues(
            args.jql,
            fields=fields,
            max_results=args.max,
            start_at=args.start_at,
            server=args.server,
        )
    except JiraError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(exit_code_for_http(e.code))

    if output == "json":
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(format_search_results_markdown(result, server=args.server))


# --------------------------------------------------------------------------- #
# attachment (download an issue's attachments)
# --------------------------------------------------------------------------- #

def _dest_filename(attachment: dict, taken: set[str]) -> str:
    """Safe on-disk filename for a server-supplied attachment record.

    The ``filename`` field is untrusted input — anyone who can attach a file
    to an issue controls it. Two defenses:

    * **Traversal**: only the basename survives, so ``../../x``, absolute
      paths, and backslash separators cannot escape the download directory.
      (pathlib alone is not enough: ``out_dir / "/etc/x"`` IS ``/etc/x``.)
    * **Collisions**: Jira attachments are id-keyed, so duplicate filenames
      on one issue are legal; the second occurrence gets a ``-<id>`` suffix
      instead of silently clobbering the first download.
    """
    raw = str(attachment.get("filename") or "")
    name = Path(raw.replace("\\", "/")).name
    att_id = attachment.get("id") or "unknown"
    if name in ("", ".", ".."):
        name = f"attachment-{att_id}"
    if name in taken:
        p = Path(name)
        name = f"{p.stem}-{att_id}{p.suffix}"
    taken.add(name)
    return name


def _print_attachment_manifest(key, manifest, output, out_dir=None):
    if output == "json":
        obj = {"issue": key, "count": len(manifest)}
        if out_dir is not None:
            obj["out_dir"] = str(out_dir)
        obj["attachments"] = manifest
        print(json.dumps(obj, ensure_ascii=False))
        return
    if not manifest:
        print(f"# {key}: no attachments", file=sys.stderr)
        return
    if out_dir is not None:
        print(f"# {key}: {len(manifest)} attachment(s) -> {out_dir}", file=sys.stderr)
    for m in manifest:
        if "downloaded" not in m:  # --list
            print(f"{m.get('size', 0):>10}  {m.get('mimeType') or '?':<28}  {m.get('filename')}")
        elif m["downloaded"]:
            print(f"[OK]   {m['filename']} ({m.get('size', 0)} bytes)")
        else:
            print(f"[SKIP] {m['filename']} ({m.get('size', 0)} bytes) — {m.get('skipped', '')}")


def cmd_attachment(args) -> None:
    key = parse_issue_key(args.issue)
    server = args.server
    _warn_if_opposing_project(key, _active_profile(args))
    _require_read_credentials_if_needed(args)
    try:
        result = search_issues(
            f"key = {key}", fields="attachment", max_results=1, server=server,
        )
    except JiraError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(exit_code_for_http(e.code))

    issues = result.get("issues") or []
    atts = ((issues[0].get("fields") or {}).get("attachment") if issues else None) or []
    file_filter = getattr(args, "filter", None)
    if file_filter:
        atts = [
            a for a in atts
            if fnmatch.fnmatch(str(a.get("filename") or ""), file_filter)
        ]
    output = _output_format(args)

    if args.list:
        manifest = [
            {
                "filename": a.get("filename"),
                "size": a.get("size"),
                "mimeType": a.get("mimeType"),
                "content": a.get("content"),
            }
            for a in atts
        ]
        _print_attachment_manifest(key, manifest, output)
        return

    out_dir = resolve_attachment_dir(key, args.out, server=server)
    if atts:
        out_dir.mkdir(parents=True, exist_ok=True)

    manifest = []
    taken: set[str] = set()
    for a in atts:
        name = _dest_filename(a, taken)
        size = a.get("size") or 0
        entry = {
            "filename": name,
            "size": size,
            "mimeType": a.get("mimeType"),
            "path": None,
            "downloaded": False,
        }
        if size > args.max_bytes:
            # Cheap pre-skip from the (untrusted) metadata size; the
            # authoritative cap is enforced on the stream in download_file.
            entry["skipped"] = f"oversize (> {args.max_bytes} bytes)"
        else:
            dest = out_dir / name
            try:
                download_file(
                    a.get("content"), str(dest),
                    max_bytes=args.max_bytes, server=server,
                )
                entry["downloaded"] = True
                entry["path"] = str(dest)
            except JiraError as e:
                if e.code == 401:
                    # Abort the whole command: retrying per attachment would
                    # re-send the rejected credential (CAPTCHA lockout).
                    print(f"Error: {e}", file=sys.stderr)
                    sys.exit(2)
                entry["skipped"] = f"download failed: {e}"
        manifest.append(entry)

    _print_attachment_manifest(key, manifest, output, out_dir=out_dir if atts else None)


# --------------------------------------------------------------------------- #
# attachment-upload
# --------------------------------------------------------------------------- #

def cmd_attachment_upload(args) -> None:
    profile = _active_profile(args)
    key = parse_issue_key(args.issue)
    _warn_if_opposing_project(key, profile)

    file_paths = [Path(p) for p in args.files]
    for p in file_paths:
        if not p.exists():
            print(f"Error: file does not exist: {p}", file=sys.stderr)
            sys.exit(1)
        if not p.is_file():
            print(f"Error: not a regular file: {p}", file=sys.stderr)
            sys.exit(1)
        try:
            with p.open("rb"):
                pass
        except OSError as e:
            print(f"Error: cannot read {p}: {e}", file=sys.stderr)
            sys.exit(1)

    client = _make_client(args)
    meta = client.request("GET", "/rest/api/2/attachment/meta") or {}
    if meta.get("enabled") is False:
        print(
            f"Error: attachments are disabled on {args.server}.",
            file=sys.stderr,
        )
        sys.exit(1)
    upload_limit = meta.get("uploadLimit")
    if isinstance(upload_limit, int) and upload_limit > 0:
        for p in file_paths:
            size = p.stat().st_size
            if size > upload_limit:
                print(
                    f"Error: {p.name} ({size} bytes) exceeds server uploadLimit "
                    f"({upload_limit} bytes).",
                    file=sys.stderr,
                )
                sys.exit(1)

    existing_issue = client.request(
        "GET", f"/rest/api/2/issue/{key}?fields=attachment"
    ) or {}
    existing_atts = (existing_issue.get("fields") or {}).get("attachment") or []
    existing_names = {
        str(a.get("filename")) for a in existing_atts if isinstance(a, dict) and a.get("filename")
    }
    for p in file_paths:
        if p.name in existing_names:
            print(
                f"Warning: {key} already has attachment {p.name!r}; uploading adds "
                "a new attachment ID instead of overwriting.",
                file=sys.stderr,
            )

    raw_uploaded = client.upload_files(
        f"/rest/api/2/issue/{key}/attachments", file_paths
    )
    if _is_dry_run(args):
        _emit(args, client, None)
        return

    uploaded: list[dict[str, object]] = []
    for item in raw_uploaded or []:
        if not isinstance(item, dict):
            continue
        mime = str(item.get("mimeType") or "")
        content = item.get("content")
        entry: dict[str, object] = {
            "id": str(item.get("id", "")),
            "filename": item.get("filename"),
            "size": item.get("size"),
            "mimeType": mime or None,
            "content": content,
        }
        if mime.startswith("image/") and content:
            entry["img_html"] = (
                f'<img src="{html_lib.escape(str(content), quote=True)}" '
                f'alt="{html_lib.escape(str(item.get("filename") or ""), quote=True)}" '
                'style="max-width:100%; height:auto;" />'
            )
        uploaded.append(entry)

    cache_dir = resolve_cache_dir(args.dir, server=args.server)
    invalidate(key, cache_dir)
    if _output_format(args) == "text":
        print(
            f"Uploaded {len(uploaded)} attachment(s) to {key}; cache invalidated.",
            file=sys.stderr,
        )
        for u in uploaded:
            print(
                f"  id={u['id']}  {u['filename']} ({u.get('size', '?')} bytes)  "
                f"{u.get('content') or ''}"
            )
            if "img_html" in u:
                print(f"    {u['img_html']}")
    _emit(args, client, {"issue": key, "uploaded": uploaded})


# --------------------------------------------------------------------------- #
# create
# --------------------------------------------------------------------------- #

def _exit_after_partial_create(args, client, resp, err, *, failed, fix, error_field,
                               request, links_created, links_unsent) -> NoReturn:
    # The issue exists; never hide it. The client already printed the HTTP
    # detail. Callers stop at the failed request: no retry, no cache refresh.
    new_key = resp["key"]
    code = err.code if isinstance(err, SystemExit) else 1
    url = f"{args.server.rstrip('/')}/browse/{new_key}"
    print(f"Error: created {new_key} ({url}) but {failed} failed"
          + (f"; {fix}." if fix else "."), file=sys.stderr)
    if links_created:
        print("Links created: " + ", ".join(
            f"{new_key} -[{t}]-> {o}" for t, o in links_created), file=sys.stderr)
    if links_unsent:
        print("Links not sent; create them with:", file=sys.stderr)
        for t, o in links_unsent:
            print(f"  cubrid-jira link {new_key} --type {t} --to {o} --yes",
                  file=sys.stderr)
    result = {
        "key": new_key,
        "id": resp.get("id"),
        "self": resp.get("self"),
        "url": url,
        error_field: f"{request} failed (exit {code}); see stderr",
    }
    if links_created or links_unsent:
        result["links_created"] = [{"type": t, "to": o} for t, o in links_created]
        result["links_unsent"] = [{"type": t, "to": o} for t, o in links_unsent]
    _emit(args, client, result)
    sys.exit(code)


def _fetch_or_load_createmeta(
    args,
    client: JiraClient,
    project: str,
) -> dict:
    project_upper = project.strip().upper()
    meta_path = resolve_createmeta_path(
        project_upper, getattr(args, "dir", None), server=args.server
    )
    if not getattr(args, "refresh_meta", False):
        cached = load_createmeta_cache(meta_path)
        if cached is not None:
            return cached
    raw = client.request(
        "GET",
        f"/rest/api/2/issue/createmeta?projectKeys={project_upper}"
        "&expand=projects.issuetypes.fields",
    ) or {}
    project_meta = extract_project_meta(raw, project_upper)
    save_createmeta_cache(meta_path, project_meta)
    return project_meta


def cmd_create(args) -> None:
    profile = _active_profile(args)
    _warn_if_opposing_project(args.project, profile)

    no_createmeta = bool(getattr(args, "no_createmeta", False))
    if args.type.casefold() in ("sub-task", "부작업") and args.parent is None:
        print("Error: --type Sub-task requires --parent KEY, e.g. --parent CBRD-27193.",
              file=sys.stderr)
        sys.exit(1)
    if args.parent is not None and not re.fullmatch(r"[A-Z][A-Z0-9_]*-[0-9]+", args.parent):
        print(f"Error: --parent must be an issue key, e.g. CBRD-27193; got {args.parent!r}.",
              file=sys.stderr)
        sys.exit(1)

    description = None
    if args.description_file:
        description = _read_and_render_jira_body(
            args.description_file,
            args.input_format,
            target_format=_target_body_format(args),
        )

    client = _make_client(args)
    try:
        custom = _resolve_custom_fields(args, client, cbrd_policies=profile.cbrd_policies)
    except (FieldSpecError, AmbiguousFieldError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    defaults_applied: list[str] = []
    if not getattr(args, "no_defaults", False):
        try:
            proj_defaults = load_create_defaults(profile.name, args.project)
        except DefaultsError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        if proj_defaults:
            merged, defaults_applied = merge_create_defaults(
                proj_defaults,
                components=args.components,
                labels=args.labels,
                assignee=args.assignee,
                priority=args.priority,
                affects_versions=args.affects_versions,
                custom_fields=custom,
            )
            eff_components = merged["components"]  # type: ignore[assignment]
            eff_labels = merged["labels"]  # type: ignore[assignment]
            eff_assignee = merged["assignee"]  # type: ignore[assignment]
            eff_priority = merged["priority"]  # type: ignore[assignment]
            raw_affects = merged["affects_versions"]  # type: ignore[assignment]
            custom = merged["custom_fields"]  # type: ignore[assignment]
            if profile.cbrd_policies and PLANNED_VERSION_FIELD_ID in custom:
                print(f"Error: {PLANNED_VERSION_POLICY_ERROR}", file=sys.stderr)
                sys.exit(1)
            for item in defaults_applied:
                print(f"Note: applied default from defaults.toml: {item}", file=sys.stderr)
        else:
            eff_components = args.components
            eff_labels = args.labels
            eff_assignee = args.assignee
            eff_priority = args.priority
            raw_affects = args.affects_versions
    else:
        eff_components = args.components
        eff_labels = args.labels
        eff_assignee = args.assignee
        eff_priority = args.priority
        raw_affects = args.affects_versions

    try:
        affects_versions, remapped_versions = normalize_affects_versions(
            raw_affects, apply_aliases=profile.cbrd_policies
        )
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    _warn_affects_version_aliases(remapped_versions)

    if (args.parent is not None and "parent" in custom
            and custom["parent"] != {"key": args.parent}):
        print("Error: --field Parent conflicts with --parent; "
              "set the parent with --parent KEY only.", file=sys.stderr)
        sys.exit(1)

    if affects_versions is not None and "versions" in custom:
        print("Error: --field Affects Version/s conflicts with --affects-version; "
              "set Affects Version/s with --affects-version only.", file=sys.stderr)
        sys.exit(1)
    if args.affects_later_versions and AFFECTS_LATER_VERSIONS_FIELD_ID in custom:
        print("Error: --field Affects Later Versions conflicts with --affects-later-versions; "
              "set it with --affects-later-versions only.", file=sys.stderr)
        sys.exit(1)

    project_upper = args.project.strip().upper()
    issuetype_meta: dict | None = None
    inline_priority = False
    if no_createmeta:
        print(
            "Note: --no-createmeta set; skipping createmeta validation.",
            file=sys.stderr,
        )
    else:
        try:
            project_meta = _fetch_or_load_createmeta(args, client, project_upper)
            issuetype_meta = resolve_issue_type(
                project_meta, args.type, aliases=profile.issuetype_aliases
            )
        except CreateMetaError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        inline_priority = priority_on_create_screen(issuetype_meta)

    resolved_type_name = (
        str(issuetype_meta.get("name") or args.type)
        if issuetype_meta is not None
        else args.type
    )
    if (
        profile.cbrd_policies
        and project_upper in AFFECTS_VERSION_REQUIRED_PROJECTS
        and resolved_type_name.strip().casefold() == AFFECTS_VERSION_REQUIRED_TYPE
    ):
        has_versions = bool(affects_versions) or bool(custom.get("versions"))
        if not has_versions:
            print(
                "Error: Affects Version/s is required for Correct Error issues in "
                "CBRD. Pass --affects-version VERSION "
                "(use --affects-version guava for 11.5/develop).",
                file=sys.stderr,
            )
            sys.exit(1)

    wants_later = (
        bool(args.affects_later_versions)
        or (profile.cbrd_policies and bool(custom.get(AFFECTS_LATER_VERSIONS_FIELD_ID)))
    )
    if wants_later:
        if not profile.cbrd_policies or project_upper not in AFFECTS_LATER_VERSIONS_PROJECTS:
            print(
                "Error: Affects Later Versions is only supported in CBRD "
                "(APIS/TOOLS do not use this rule).",
                file=sys.stderr,
            )
            sys.exit(1)
        effective_versions = (
            affects_versions
            if affects_versions is not None
            else _extract_version_names(custom.get("versions"))
        )
        try:
            expanded = expand_affects_later_versions(effective_versions)
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        print(
            f"Note: JIRA will auto-expand Affects Version/s on save to: {', '.join(expanded)}.",
            file=sys.stderr,
        )

    payload = build_create_payload(
        project=args.project,
        issue_type=args.type,
        issue_type_id=(
            str(issuetype_meta["id"])
            if issuetype_meta is not None and issuetype_meta.get("id") is not None
            else None
        ),
        summary=args.summary,
        parent=args.parent,
        description=description,
        priority=eff_priority if inline_priority else None,
        assignee=eff_assignee,
        labels=eff_labels,
        components=eff_components,
        affects_versions=affects_versions,
        affects_later_versions=args.affects_later_versions,
        custom_fields=custom,
    )

    if issuetype_meta is not None:
        meta_errors, meta_warnings = validate_create_fields(
            issuetype_meta, payload["fields"]
        )
        for w in meta_warnings:
            print(w, file=sys.stderr)
        if meta_errors:
            for err_msg in meta_errors:
                print(f"Error: {err_msg}", file=sys.stderr)
            sys.exit(1)

    link_specs: list[tuple[str, str]] = []
    for k in args.link_relates or []:
        link_specs.append(("Relates", parse_issue_key(k)))
    for k in args.link_blocks or []:
        link_specs.append(("Blocks", parse_issue_key(k)))

    resp = client.request("POST", "/rest/api/2/issue", body=payload)
    new_key = (resp or {}).get("key")
    if args.parent is not None and not _is_dry_run(args):
        invalidate(args.parent, resolve_cache_dir(args.dir, server=args.server))

    if eff_priority and not inline_priority and (new_key or _is_dry_run(args)):
        target = new_key or "<new-issue-key>"
        try:
            client.request(
                "PUT", f"/rest/api/2/issue/{target}",
                body=build_update_payload(priority=eff_priority),
            )
        except (SystemExit, JiraError) as e:
            _exit_after_partial_create(
                args, client, resp, e,
                failed=f"setting priority {eff_priority!r}",
                fix=f"set it with `cubrid-jira update {new_key} "
                    f"--priority {eff_priority} --yes`",
                error_field="priority_error",
                request=f"PUT /rest/api/2/issue/{new_key}",
                links_created=[], links_unsent=link_specs,
            )

    for i, (link_type, other_key) in enumerate(link_specs):
        src = new_key or "<new-issue-key>"
        try:
            client.request(
                "POST",
                "/rest/api/2/issueLink",
                body=build_link_payload(link_type, src, other_key),
            )
        except (SystemExit, JiraError) as e:
            if not new_key:
                raise
            _exit_after_partial_create(
                args, client, resp, e,
                failed=f"link {new_key} -[{link_type}]-> {other_key}",
                fix=None,
                error_field="link_error",
                request="POST /rest/api/2/issueLink",
                links_created=link_specs[:i], links_unsent=link_specs[i:],
            )

    dry_extra: dict[str, object] = {}
    if defaults_applied:
        dry_extra["defaults_applied"] = defaults_applied
    if issuetype_meta is not None:
        dry_extra["resolved_issuetype"] = {
            "id": str(issuetype_meta.get("id", "")),
            "name": issuetype_meta.get("name"),
            "subtask": bool(issuetype_meta.get("subtask")),
        }
    if _is_dry_run(args):
        _emit(args, client, None, dry_run_extra=dry_extra or None)
        return

    live_result: dict | None = None
    if new_key:
        cache_dir = resolve_cache_dir(args.dir, server=args.server)
        cache_dir.mkdir(parents=True, exist_ok=True)
        try:
            full = fetch_issue(new_key, server=args.server)
        except JiraError as e:
            # The write above already succeeded; a failed cache refresh must
            # not turn the command into a failure. Report and move on.
            print(f"Warning: created {new_key} but cache refresh failed: {e}",
                  file=sys.stderr)
            full = {}
        if full:
            save_issue(full, cache_dir, server=args.server)
        url = f"{args.server.rstrip('/')}/browse/{new_key}"
        live_result = {
            "key": new_key,
            "id": (resp or {}).get("id"),
            "self": (resp or {}).get("self"),
            "url": url,
        }
        if defaults_applied:
            live_result["defaults_applied"] = defaults_applied
        if _output_format(args) == "text":
            print(f"Created {new_key}: {url}", file=sys.stderr)
    else:
        if _output_format(args) == "text":
            print(
                "Warning: create response did not include a 'key' field; "
                "cache not updated"
                + ("; priority not set." if eff_priority else "."),
                file=sys.stderr,
            )
    _emit(args, client, live_result)


# --------------------------------------------------------------------------- #
# comment
# --------------------------------------------------------------------------- #

def cmd_comment(args) -> None:
    key = parse_issue_key(args.issue)
    _warn_if_opposing_project(key, _active_profile(args))
    body_text = _read_and_render_jira_body(
        args.body_file,
        args.input_format,
        target_format=_target_body_format(args),
    )
    try:
        validate_planned_version_comment(
            body_text,
            enforce_cbrd=_active_profile(args).cbrd_policies,
            allow_planned_version_comment=getattr(
                args, "allow_planned_version_comment", False
            ),
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    client = _make_client(args)
    resp = client.request(
        "POST",
        f"/rest/api/2/issue/{key}/comment",
        body=build_comment_payload(body_text),
    )

    if _is_dry_run(args):
        _emit(args, client, None)
        return

    cache_dir = resolve_cache_dir(args.dir, server=args.server)
    invalidate(key, cache_dir)
    live_result = {"issue": key, "comment_id": (resp or {}).get("id")}
    if _output_format(args) == "text":
        print(f"Commented on {key}; cache entry invalidated.", file=sys.stderr)
    _emit(args, client, live_result)


# --------------------------------------------------------------------------- #
# comment-list / comment-update / comment-delete
# --------------------------------------------------------------------------- #

def _format_comment_line(c: dict) -> str:
    cid = c.get("id", "?")
    author = (c.get("author") or {}).get("displayName") or "(unknown)"
    created = c.get("created", "?")
    body = (c.get("body") or "").replace("\n", " ")
    if len(body) > 80:
        body = body[:80] + "..."
    return f"{cid} | {author} | {created} | {body}"


# --------------------------------------------------------------------------- #
# lint
# --------------------------------------------------------------------------- #

_LINT_KEY_RE = re.compile(r"[A-Z][A-Z0-9]*-\d+")


def _lint_is_issue_target(target: str) -> bool:
    if target.startswith(("http://", "https://")):
        return True
    return _LINT_KEY_RE.fullmatch(target) is not None and not Path(target).exists()


def _contact_dicts(contacts, **location) -> list[dict]:
    return [
        {
            **location,
            "line": c.line,
            "column": c.column,
            "marker": c.marker,
            "text": c.text,
        }
        for c in contacts
    ]


def _lint_file(args) -> None:
    target = args.issue
    input_format = args.input_format or "markdown"
    target_format = _target_body_format(args)
    try:
        if target == "-":
            text = sys.stdin.read()
        else:
            text = Path(target).read_text(encoding="utf-8", newline="")
    except OSError as e:
        print(f"Error: cannot read {target}: {e}", file=sys.stderr)
        sys.exit(1)

    try:
        body = _convert_jira_body(text, input_format, target_format=target_format)
    except (MarkdownConversionError, JeditorConversionError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    if input_format == "html" or (
        input_format == "markdown" and target_format == "html"
    ):
        if _output_format(args) == "json":
            out_skip: dict = {
                "target": target,
                "kind": "file",
                "ok": True,
                "skipped": "html target",
                "problems": [],
            }
            if args.fix:
                out_skip["body"] = body
            print(json.dumps(out_skip, ensure_ascii=False))
        else:
            if args.fix:
                sys.stdout.write(body)
            report = sys.stderr if args.fix else sys.stdout
            print(f"{target}: ok (skipped: html target)", file=report)
        sys.exit(0)

    contacts = find_markup_contacts(body)
    if _output_format(args) == "json":
        out: dict = {
            "target": target,
            "kind": "file",
            "ok": not contacts,
            "problems": _contact_dicts(contacts, location="body"),
        }
        if args.fix:
            out["body"] = body
        print(json.dumps(out, ensure_ascii=False))
    else:
        if args.fix:
            sys.stdout.write(body)
        report = sys.stderr if args.fix else sys.stdout
        if contacts:
            noun = "problem" if len(contacts) == 1 else "problems"
            print(
                f"{target}: {len(contacts)} {noun} left after the spacing fix",
                file=report,
            )
            print(format_contacts(contacts), file=report)
        else:
            print(f"{target}: ok", file=report)
    sys.exit(1 if contacts else 0)


def _lint_issue(args) -> None:
    if args.fix or args.input_format is not None:
        flag = "--fix" if args.fix else "--from"
        print(
            f"Error: {flag} applies to file targets only. To repair an issue "
            "body, re-upload it with comment-update or update --from jira.",
            file=sys.stderr,
        )
        sys.exit(2)

    _require_read_credentials_if_needed(args)
    profile = _active_profile(args)
    key = parse_issue_key(args.issue)
    _warn_if_opposing_project(key, profile)
    data = fetch_issue(key, server=args.server) or {}
    fields = data.get("fields") or {}
    rendered_fields = data.get("renderedFields") or {}
    comment_block = fields.get("comment") or {}
    comments = comment_block.get("comments") or []
    rendered_comments = ((rendered_fields.get("comment") or {}).get("comments")) or []
    rendered_by_id = {
        str(rc["id"]): rc.get("body")
        for rc in rendered_comments
        if isinstance(rc, dict) and rc.get("id") is not None
    }
    total = comment_block.get("total", len(comments))
    if total > len(comments):
        print(
            f"Warning: checked {len(comments)} of {total} comments; "
            "the server truncated the comment list.",
            file=sys.stderr,
        )

    raw_desc = fields.get("description") or ""
    desc_fmt = detect_body_format(
        raw_desc,
        rendered_fields.get("description"),
        read_mode=profile.read_body_mode,
    )
    skipped_html = 0
    if desc_fmt == "html":
        description_contacts = []
        skipped_html += 1
    else:
        description_contacts = find_markup_contacts(raw_desc)

    broken_comments = []
    checked_comments = 0
    for idx, c in enumerate(comments):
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
        if c_fmt == "html":
            skipped_html += 1
            continue
        checked_comments += 1
        contacts = find_markup_contacts(raw_cbody)
        if contacts:
            broken_comments.append((c, contacts))

    problems = _contact_dicts(description_contacts, location="description")
    for c, contacts in broken_comments:
        problems += _contact_dicts(
            contacts, location="comment", comment_id=str(c.get("id")),
        )

    if _output_format(args) == "json":
        checked_obj: dict[str, object] = {
            "description": desc_fmt != "html",
            "comments": checked_comments,
            "comments_total": total,
        }
        if skipped_html:
            checked_obj["skipped_html"] = skipped_html
        print(json.dumps({
            "target": key,
            "kind": "issue",
            "ok": not problems,
            "checked": checked_obj,
            "problems": problems,
        }, ensure_ascii=False))
        sys.exit(1 if problems else 0)

    def _count(n: int) -> str:
        return f"{n} problem" if n == 1 else f"{n} problems"

    if description_contacts:
        print(f"{key} description: {_count(len(description_contacts))}")
        print(format_contacts(description_contacts))
    for c, contacts in broken_comments:
        author = (c.get("author") or {}).get("displayName") or "?"
        created = (c.get("created") or "")[:10]
        print(
            f"{key} comment {c.get('id')} ({author}, {created}): "
            f"{_count(len(contacts))}"
        )
        print(format_contacts(contacts))

    broken = len(broken_comments) + (1 if description_contacts else 0)
    desc_label = "description (skipped html)" if desc_fmt == "html" else "description"
    print(
        f"{key}: checked {desc_label} and {checked_comments} comments; "
        f"{broken} with problems"
    )
    if broken:
        print(
            "Repair: re-upload the stored body unchanged; --from jira applies "
            "the spacing fix.",
            file=sys.stderr,
        )
        for c, _ in broken_comments:
            print(
                f"  cubrid-jira comment-update {key} --id {c.get('id')} "
                "--from jira --body-file BODY --yes",
                file=sys.stderr,
            )
        if description_contacts:
            print(
                f"  cubrid-jira update {key} --description-file BODY "
                "--from jira --yes",
                file=sys.stderr,
            )
    sys.exit(1 if broken else 0)


def cmd_lint(args) -> None:
    if _lint_is_issue_target(args.issue):
        _lint_issue(args)
    else:
        _lint_file(args)


def cmd_comment_list(args) -> None:
    key = parse_issue_key(args.issue)
    client = _make_client(args)
    resp = client.request("GET", f"/rest/api/2/issue/{key}/comment") or {}
    comments = resp.get("comments") or []
    total = resp.get("total", len(comments))

    limit = args.limit
    if limit is not None and limit >= 0 and len(comments) > limit:
        # Jira returns oldest-first; "most recent" means the tail.
        comments = comments[-limit:]

    if _output_format(args) == "json":
        out = {
            "issue": key,
            "total": total,
            "comments": [
                {
                    "id": c.get("id"),
                    "author": (c.get("author") or {}).get("displayName"),
                    "created": c.get("created"),
                    "body": c.get("body", ""),
                }
                for c in comments
            ],
        }
        print(json.dumps(out, ensure_ascii=False))
        return

    for c in comments:
        print(_format_comment_line(c))


def cmd_comment_update(args) -> None:
    key = parse_issue_key(args.issue)
    _warn_if_opposing_project(key, _active_profile(args))
    body_text = _read_and_render_jira_body(
        args.body_file,
        args.input_format,
        allow_stdin=True,
        target_format=_target_body_format(args),
    )
    try:
        validate_planned_version_comment(
            body_text,
            enforce_cbrd=_active_profile(args).cbrd_policies,
            allow_planned_version_comment=getattr(
                args, "allow_planned_version_comment", False
            ),
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    client = _make_client(args)
    client.request(
        "PUT",
        f"/rest/api/2/issue/{key}/comment/{args.id}",
        body=build_comment_update_payload(body_text),
    )

    if _is_dry_run(args):
        _emit(args, client, None)
        return

    cache_dir = resolve_cache_dir(args.dir, server=args.server)
    invalidate(key, cache_dir)
    live_result = {"issue": key, "comment_id": args.id, "updated": True}
    if _output_format(args) == "text":
        print(
            f"Updated comment {args.id} on {key}; cache entry invalidated.",
            file=sys.stderr,
        )
    _emit(args, client, live_result)


def cmd_comment_delete(args) -> None:
    key = parse_issue_key(args.issue)

    if not _is_dry_run(args):
        # Irreversible — print a one-line informational warning before sending.
        print(
            f"# About to DELETE comment {args.id} on {key}.",
            file=sys.stderr,
        )

    client = _make_client(args)
    client.request("DELETE", f"/rest/api/2/issue/{key}/comment/{args.id}")

    if _is_dry_run(args):
        _emit(args, client, None)
        return

    cache_dir = resolve_cache_dir(args.dir, server=args.server)
    invalidate(key, cache_dir)
    live_result = {"issue": key, "comment_id": args.id, "deleted": True}
    if _output_format(args) == "text":
        print(
            f"Deleted comment {args.id} on {key}; cache entry invalidated.",
            file=sys.stderr,
        )
    _emit(args, client, live_result)


# --------------------------------------------------------------------------- #
# link
# --------------------------------------------------------------------------- #

def cmd_link(args) -> None:
    profile = _active_profile(args)
    _validate_link_type(args.link_type, profile.link_types)
    src = parse_issue_key(args.issue)
    dst = parse_issue_key(args.to)
    _warn_if_opposing_project(src, profile)

    client = _make_client(args)
    client.request(
        "POST",
        "/rest/api/2/issueLink",
        body=build_link_payload(args.link_type, src, dst),
    )

    if _is_dry_run(args):
        _emit(args, client, None)
        return

    cache_dir = resolve_cache_dir(args.dir, server=args.server)
    invalidate(src, cache_dir)
    invalidate(dst, cache_dir)
    if _output_format(args) == "text":
        print(
            f"Linked {src} -[{args.link_type}]-> {dst}; cache invalidated for both.",
            file=sys.stderr,
        )
    _emit(args, client, {"inward": src, "outward": dst, "type": args.link_type})


# --------------------------------------------------------------------------- #
# unlink
# --------------------------------------------------------------------------- #

def _issue_link_view(issue: str, raw: dict) -> dict | None:
    """Describe one ``issuelinks`` entry of ``issue`` from that issue's side.

    ``direction`` follows the ``search`` rendering: ``outward`` when the entry
    holds ``outwardIssue`` (``issue`` --[type.outward]--> other) and
    ``inward`` when it holds ``inwardIssue`` (other --[type.outward]--> ``issue``).
    Returns ``None`` for an entry with neither side or no id.
    """
    link_type = raw.get("type") or {}
    if "outwardIssue" in raw:
        direction, other = "outward", (raw["outwardIssue"] or {}).get("key")
    elif "inwardIssue" in raw:
        direction, other = "inward", (raw["inwardIssue"] or {}).get("key")
    else:
        return None
    link_id = raw.get("id")
    if link_id is None or not other:
        return None
    name = link_type.get("name") or "?"
    if direction == "outward":
        phrase = f"{issue} {link_type.get('outward') or name} {other}"
    else:
        phrase = f"{issue} {link_type.get('inward') or name} {other}"
    return {
        "id": str(link_id),
        "type": name,
        "direction": direction,
        "issue": issue,
        "other": other,
        "phrase": phrase,
    }


def _link_candidate_line(link: dict) -> str:
    return (
        f"  id={link['id']}  type={link['type']}  direction={link['direction']}"
        f"  {link['phrase']}"
    )


def _print_link_candidates(title: str, links: list[dict]) -> None:
    print(title, file=sys.stderr)
    if not links:
        print("  (none)", file=sys.stderr)
    for link in links:
        print(_link_candidate_line(link), file=sys.stderr)


def cmd_unlink(args) -> None:
    src = parse_issue_key(args.issue)
    other = parse_issue_key(args.to) if args.to else None
    link_id = str(args.link_id).strip() if args.link_id is not None else None
    if other is None and not link_id:
        print("Error: unlink needs --to KEY or --link-id ID.", file=sys.stderr)
        sys.exit(1)

    client = _make_client(args)
    # Read-only: runs in dry-run too, so the plan names the exact link.
    data = client.request("GET", f"/rest/api/2/issue/{src}?fields=issuelinks") or {}
    raw_links = ((data.get("fields") or {}).get("issuelinks")) or []
    links = [v for v in (_issue_link_view(src, r) for r in raw_links) if v]

    matches = links
    if link_id:
        matches = [lk for lk in matches if lk["id"] == link_id]
    if other:
        matches = [lk for lk in matches if lk["other"] == other]
    if args.link_type:
        wanted = args.link_type.casefold()
        matches = [lk for lk in matches if lk["type"].casefold() == wanted]

    criteria = []
    if link_id:
        criteria.append(f"id {link_id}")
    if other:
        criteria.append(f"to {other}")
    if args.link_type:
        criteria.append(f"type {args.link_type}")
    described = ", ".join(criteria)

    if not matches:
        print(f"Error: no link on {src} matches {described}.", file=sys.stderr)
        _print_link_candidates(f"Links on {src}:", links)
        sys.exit(1)
    if len(matches) > 1:
        print(
            f"Error: {len(matches)} links on {src} match {described}; "
            "refusing to delete more than one. Narrow with --type or --link-id.",
            file=sys.stderr,
        )
        _print_link_candidates("Candidates:", matches)
        sys.exit(1)

    link = matches[0]
    resolved = {k: link[k] for k in ("id", "type", "direction", "issue", "other")}
    if _output_format(args) == "text":
        print(
            f"Resolved link {link['id']}: {link['phrase']} "
            f"(type {link['type']}, {link['direction']} from {src})",
            file=sys.stderr,
        )
    if not _is_dry_run(args):
        # Irreversible — print a one-line informational warning before sending.
        print(
            f"# About to DELETE link {link['id']} ({link['phrase']}).",
            file=sys.stderr,
        )

    client.request("DELETE", f"/rest/api/2/issueLink/{link['id']}")

    if _is_dry_run(args):
        _emit(args, client, None, {"link": resolved})
        return

    cache_dir = resolve_cache_dir(args.dir, server=args.server)
    invalidate(src, cache_dir)
    invalidate(link["other"], cache_dir)
    if _output_format(args) == "text":
        print(
            f"Deleted link {link['id']} ({link['phrase']}); "
            "cache invalidated for both.",
            file=sys.stderr,
        )
    _emit(args, client, {"deleted": True, "link": resolved})


# --------------------------------------------------------------------------- #
# transition
# --------------------------------------------------------------------------- #

def _transition_list_line(t: dict) -> str:
    line = f"  {t.get('id')}: {t.get('name')}"
    field = transition_resolution_field(t)
    if field is not None:
        req = "required" if field.get("required") else "optional"
        line += (
            f"  [resolution ({req}) via --resolution: "
            f"{_allowed_resolution_names(field)}]"
        )
    vfield = transition_versions_field(t)
    if vfield is not None:
        req = "required" if vfield.get("required") else "optional"
        line += f"  [versions ({req}) via --affects-version]"
    if transition_affects_later_field(t) is not None:
        line += "  [Affects Later Versions via --affects-later-versions]"
    if transition_requires_fix_version(t):
        line += "  [fixVersions (required) via --fix-version]"
    return line


def cmd_transition(args) -> None:
    profile = _active_profile(args)
    key = parse_issue_key(args.issue)
    _warn_if_opposing_project(key, profile)
    client = _make_client(args)

    # expand=transitions.fields adds each transition screen's fields, which is
    # where JIRA exposes the resolution and Affects Version/s fields.
    resp = client.request(
        "GET", f"/rest/api/2/issue/{key}/transitions?expand=transitions.fields"
    )
    transitions = (resp or {}).get("transitions") or []

    if not args.to:
        if args.resolution is not None:
            print("Error: --resolution requires --to.", file=sys.stderr)
            sys.exit(1)
        if args.affects_versions is not None:
            print("Error: --affects-version requires --to.", file=sys.stderr)
            sys.exit(1)
        if args.affects_later_versions:
            print("Error: --affects-later-versions requires --to.", file=sys.stderr)
            sys.exit(1)
        if args.fix_versions is not None:
            print("Error: --fix-version requires --to.", file=sys.stderr)
            sys.exit(1)
        if _output_format(args) == "json":
            print(json.dumps(
                {
                    "issue": key,
                    "transitions": [compact_transition(t) for t in transitions],
                },
                ensure_ascii=False,
            ))
        else:
            print(f"Available transitions for {key}:", file=sys.stderr)
            for t in transitions:
                print(_transition_list_line(t))
        return

    try:
        affects_versions, remapped_versions = normalize_affects_versions(
            args.affects_versions, apply_aliases=profile.cbrd_policies
        )
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    _warn_affects_version_aliases(remapped_versions)

    try:
        fix_versions = normalize_fix_versions(args.fix_versions)
        tid = resolve_transition_id(transitions, args.to)
        transition = next(t for t in transitions if str(t["id"]) == tid)
        resolution = resolve_resolution(transition, args.resolution)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    tname = transition.get("name", "?")
    if fix_versions:
        if transition_fix_versions_field(transition) is None:
            print(
                f"Error: Transition {tname!r} has no Fix Version/s field; "
                f"set it with `cubrid-jira update {key} --fix-version "
                f"{' '.join(fix_versions)}` instead.",
                file=sys.stderr,
            )
            sys.exit(1)
        try:
            fix_versions = resolve_fix_versions(transition, fix_versions)
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
    elif profile.cbrd_policies and transition_requires_fix_version(transition):
        # A read, so it runs in dry-run too: catch the validator's HTTP 400
        # before --yes instead of after.
        current = client.request("GET", f"/rest/api/2/issue/{key}?fields=fixVersions")
        existing = [
            v.get("name") for v in ((current or {}).get("fields") or {}).get("fixVersions") or []
            if isinstance(v, dict) and v.get("name")
        ]
        if not existing:
            print(
                f"Error: Transition {tname!r} requires Fix Version/s, and {key} "
                "has none. Pass --fix-version VERSION (e.g. --fix-version guava "
                "for 11.5/develop).",
                file=sys.stderr,
            )
            sys.exit(1)

    if affects_versions and transition_versions_field(transition) is None:
        print(
            f"Error: Transition {tname!r} has no Affects Version/s field; "
            f"set it with `cubrid-jira update {key} --affects-version "
            f"{' '.join(affects_versions)}` instead.",
            file=sys.stderr,
        )
        sys.exit(1)

    if args.affects_later_versions:
        project_upper = key.split("-", 1)[0].upper()
        if not profile.cbrd_policies or project_upper not in AFFECTS_LATER_VERSIONS_PROJECTS:
            print(
                "Error: Affects Later Versions is only supported in CBRD "
                "(APIS/TOOLS do not use this rule).",
                file=sys.stderr,
            )
            sys.exit(1)
        if transition_affects_later_field(transition) is None:
            print(
                f"Error: Transition {tname!r} has no Affects Later Versions field; "
                f"set it with `cubrid-jira update {key} --affects-later-versions` instead.",
                file=sys.stderr,
            )
            sys.exit(1)
        if affects_versions:
            try:
                expanded = expand_affects_later_versions(affects_versions)
            except ValueError as e:
                print(f"Error: {e}", file=sys.stderr)
                sys.exit(1)
            print(
                f"Note: JIRA will auto-expand Affects Version/s on save to: {', '.join(expanded)}.",
                file=sys.stderr,
            )

    if resolution is not None and _output_format(args) == "text":
        print(
            f"Resolution: {resolution['name']} (id {resolution['id']})",
            file=sys.stderr,
        )
    if affects_versions and _output_format(args) == "text":
        print(
            f"Affects Version/s: {', '.join(affects_versions)}",
            file=sys.stderr,
        )
    if args.affects_later_versions and _output_format(args) == "text":
        print("Affects Later Versions: Yes", file=sys.stderr)
    if fix_versions and _output_format(args) == "text":
        print(f"Fix Version/s: {', '.join(fix_versions)}", file=sys.stderr)

    client.request(
        "POST",
        f"/rest/api/2/issue/{key}/transitions",
        body=build_transition_payload(
            tid,
            resolution["id"] if resolution else None,
            affects_versions=affects_versions,
            fix_versions=fix_versions,
            affects_later_versions=args.affects_later_versions,
        ),
    )

    transition_extra: dict = {}
    if resolution:
        transition_extra["resolution"] = resolution
    if affects_versions:
        transition_extra["affects_versions"] = affects_versions
    if args.affects_later_versions:
        transition_extra["affects_later_versions"] = True
    if fix_versions:
        transition_extra["fix_versions"] = fix_versions

    if _is_dry_run(args):
        _emit(args, client, None, dry_run_extra=transition_extra)
        return

    cache_dir = resolve_cache_dir(args.dir, server=args.server)
    invalidate(key, cache_dir)
    if _output_format(args) == "text":
        print(
            f"Transitioned {key} -> {args.to}; cache entry invalidated.",
            file=sys.stderr,
        )
    _emit(
        args,
        client,
        {"issue": key, "transition_id": tid, "to": args.to, **transition_extra},
    )


# --------------------------------------------------------------------------- #
# assign
# --------------------------------------------------------------------------- #

def cmd_assign(args) -> None:
    key = parse_issue_key(args.issue)
    payload = build_assignee_payload(args.to)

    client = _make_client(args)
    client.request("PUT", f"/rest/api/2/issue/{key}/assignee", body=payload)

    if _is_dry_run(args):
        _emit(args, client, None)
        return

    cache_dir = resolve_cache_dir(args.dir, server=args.server)
    invalidate(key, cache_dir)
    assignee = args.to if args.to else None
    if _output_format(args) == "text":
        action = "unassigned" if assignee is None else f"assigned to {assignee}"
        print(f"{key} {action}; cache entry invalidated.", file=sys.stderr)
    _emit(args, client, {"issue": key, "assignee": assignee})


# --------------------------------------------------------------------------- #
# update
# --------------------------------------------------------------------------- #

def _write_raw_backup(backup_dir: Path, key: str, raw_desc: str) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = backup_dir / f"{key}-{ts}-description.raw"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{key}-", suffix=".tmp", dir=backup_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(raw_desc)
        os.replace(tmp_name, dest)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return dest


def _exit_conflict(
    args,
    key: str,
    *,
    expected: str,
    actual: str,
    backup_path: Path | None = None,
) -> NoReturn:
    print(
        f"Error: conflict updating {key}: expected updated={expected!r}, "
        f"but server has updated={actual!r}. Aborting without PUT.",
        file=sys.stderr,
    )
    if backup_path is not None:
        print(f"Raw description backup preserved at: {backup_path}", file=sys.stderr)
    if _output_format(args) == "json":
        payload: dict[str, object] = {
            "conflict": True,
            "issue": key,
            "expected_updated": expected,
            "actual_updated": actual,
        }
        if backup_path is not None:
            payload["backup_file"] = str(backup_path)
        print(json.dumps(payload, ensure_ascii=False))
    sys.exit(EXIT_CONFLICT)


def cmd_update(args) -> None:
    profile = _active_profile(args)
    key = parse_issue_key(args.issue)
    _warn_if_opposing_project(key, profile)

    replace_file = getattr(args, "replace_file", None)
    replace_old = getattr(args, "replace_old", None)
    replace_new = getattr(args, "replace_new", None)
    expected_updated = getattr(args, "expected_updated", None)
    backup_dir_arg = getattr(args, "backup_dir", None)
    no_verify = bool(getattr(args, "no_verify", False))
    strict_verify = bool(getattr(args, "strict_verify", False))

    if (replace_old is None) != (replace_new is None):
        print("Error: --replace-old and --replace-new must be provided together.",
              file=sys.stderr)
        sys.exit(2)
    is_surgical = replace_file is not None or replace_old is not None
    if replace_file is not None and replace_old is not None:
        print("Error: --replace-file cannot be combined with --replace-old/--replace-new.",
              file=sys.stderr)
        sys.exit(2)
    if args.description_file and is_surgical:
        print("Error: --description-file cannot be combined with --replace-file / "
              "--replace-old.", file=sys.stderr)
        sys.exit(2)

    description = None
    if args.description_file:
        description = _read_and_render_jira_body(
            args.description_file,
            args.input_format,
            allow_stdin=True,
            target_format=_target_body_format(args),
        )

    try:
        affects_versions, remapped_versions = normalize_affects_versions(
            args.affects_versions, apply_aliases=profile.cbrd_policies
        )
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    _warn_affects_version_aliases(remapped_versions)
    try:
        fix_versions = normalize_fix_versions(args.fix_versions)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    allow_planned_version = bool(getattr(args, "allow_planned_version", False))
    raw_planned_versions = getattr(args, "planned_versions", None)
    if (
        raw_planned_versions is not None
        and profile.cbrd_policies
        and not allow_planned_version
    ):
        print(f"Error: {PLANNED_VERSION_POLICY_ERROR}", file=sys.stderr)
        sys.exit(1)
    try:
        planned_versions, remapped_planned = normalize_planned_versions(
            raw_planned_versions, apply_aliases=profile.cbrd_policies
        )
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    _warn_planned_version_aliases(remapped_planned)

    client = _make_client(args)
    try:
        custom = _resolve_custom_fields(
            args,
            client,
            cbrd_policies=profile.cbrd_policies,
            allow_planned_version=allow_planned_version,
        )
    except (FieldSpecError, AmbiguousFieldError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    if affects_versions is not None and "versions" in custom:
        print("Error: --field Affects Version/s conflicts with --affects-version; "
              "set Affects Version/s with --affects-version only.", file=sys.stderr)
        sys.exit(1)
    if args.affects_later_versions is not None and AFFECTS_LATER_VERSIONS_FIELD_ID in custom:
        print("Error: --field Affects Later Versions conflicts with --affects-later-versions / "
              "--no-affects-later-versions; set it with those flags only.", file=sys.stderr)
        sys.exit(1)
    if fix_versions is not None and "fixVersions" in custom:
        print("Error: --field Fix Version/s conflicts with --fix-version; "
              "set Fix Version/s with --fix-version only.", file=sys.stderr)
        sys.exit(1)
    if planned_versions is not None and PLANNED_VERSION_FIELD_ID in custom:
        print("Error: --field Planned Version(s) conflicts with --planned-version; "
              "set Planned Version(s) with --planned-version only.", file=sys.stderr)
        sys.exit(1)

    project_upper = key.split("-", 1)[0].upper()
    if args.affects_later_versions is not None or (
        profile.cbrd_policies and AFFECTS_LATER_VERSIONS_FIELD_ID in custom
    ):
        if not profile.cbrd_policies or project_upper not in AFFECTS_LATER_VERSIONS_PROJECTS:
            print(
                "Error: Affects Later Versions is only supported in CBRD "
                "(APIS/TOOLS do not use this rule).",
                file=sys.stderr,
            )
            sys.exit(1)

    wants_later = (
        args.affects_later_versions is True
        or bool(custom.get(AFFECTS_LATER_VERSIONS_FIELD_ID))
    )
    if wants_later and (affects_versions is not None or "versions" in custom):
        effective_versions = (
            affects_versions
            if affects_versions is not None
            else _extract_version_names(custom.get("versions"))
        )
        try:
            expanded = expand_affects_later_versions(effective_versions)
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        print(
            f"Note: JIRA will auto-expand Affects Version/s on save to: {', '.join(expanded)}.",
            file=sys.stderr,
        )

    if (
        args.affects_later_versions is False
        and affects_versions is None
        and "versions" not in custom
    ):
        print(
            "Note: unchecking Affects Later Versions does not remove previously "
            "auto-added versions; pass --affects-version to replace the list if needed.",
            file=sys.stderr,
        )

    original_desc: str | None = None
    base_updated: str | None = None
    diff_text = ""
    sha_before = ""
    sha_after = ""
    if is_surgical or expected_updated is not None:
        snap = client.request(
            "GET", f"/rest/api/2/issue/{key}?fields=description,updated"
        ) or {}
        snap_fields = snap.get("fields") or {}
        original_desc = snap_fields.get("description") or ""
        base_updated = snap_fields.get("updated") or ""
        if expected_updated is not None and base_updated != expected_updated:
            _exit_conflict(
                args, key, expected=expected_updated, actual=base_updated
            )

    if is_surgical:
        assert original_desc is not None
        try:
            specs = (
                load_patch_specs(Path(replace_file))
                if replace_file is not None
                else [(replace_old, replace_new)]
            )
            patched = apply_replacements(original_desc, specs)
        except PatchError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        sha_before = sha256_text(original_desc)
        sha_after = sha256_text(patched)
        diff_text = unified_diff_text(original_desc, patched, label=key)
        if patched != original_desc:
            description = patched

    payload = build_update_payload(
        summary=args.summary,
        description=description,
        priority=args.priority,
        labels=args.labels,
        components=args.components,
        affects_versions=affects_versions,
        affects_later_versions=args.affects_later_versions,
        fix_versions=fix_versions,
        planned_versions=planned_versions,
        custom_fields=custom,
    )
    if is_surgical and not payload["fields"]:
        print(f"No changes to {key}; skipping PUT.", file=sys.stderr)
        if _output_format(args) == "json":
            if _is_dry_run(args):
                print(json.dumps({
                    "dry_run": True,
                    "no_op": True,
                    "base_updated": base_updated,
                    "sha256_before": sha_before,
                    "sha256_after": sha_after,
                    "requests": [],
                }, ensure_ascii=False))
            else:
                print(json.dumps({
                    "issue": key,
                    "no_op": True,
                    "updated_fields": [],
                }, ensure_ascii=False))
        return

    if not payload["fields"]:
        print(
            "Error: nothing to update; pass at least one of "
            "--description-file / --replace-file / --replace-old / "
            "--summary / --priority / --label / "
            "--component / --affects-version / --affects-later-versions / "
            "--no-affects-later-versions / --fix-version / --planned-version / --field",
            file=sys.stderr,
        )
        sys.exit(1)

    if _is_dry_run(args):
        client.request("PUT", f"/rest/api/2/issue/{key}", body=payload)
        dry_extra: dict[str, object] = {}
        if base_updated is not None:
            dry_extra["base_updated"] = base_updated
        if is_surgical:
            dry_extra.update({
                "sha256_before": sha_before,
                "sha256_after": sha_after,
                "diff": diff_text,
            })
            if _output_format(args) == "text":
                print(
                    f"# Surgical edit {key}: updated={base_updated} "
                    f"sha256 {sha_before[:12]} -> {sha_after[:12]}",
                    file=sys.stderr,
                )
                if diff_text:
                    print(diff_text.rstrip("\n"), file=sys.stderr)
        _emit(args, client, None, dry_run_extra=dry_extra or None)
        return

    backup_path: Path | None = None
    if description is not None and (
        is_surgical or expected_updated is not None or backup_dir_arg is not None
    ):
        if original_desc is None:
            snap = client.request(
                "GET", f"/rest/api/2/issue/{key}?fields=description,updated"
            ) or {}
            snap_fields = snap.get("fields") or {}
            original_desc = snap_fields.get("description") or ""
            base_updated = snap_fields.get("updated") or ""
        bdir = (
            Path(backup_dir_arg)
            if backup_dir_arg is not None
            else resolve_backup_dir(args.dir, server=args.server)
        )
        backup_path = _write_raw_backup(bdir, key, original_desc)

    if is_surgical or expected_updated is not None:
        cas_snap = client.request(
            "GET", f"/rest/api/2/issue/{key}?fields=updated"
        ) or {}
        live_updated = (cas_snap.get("fields") or {}).get("updated") or ""
        pinned = expected_updated if expected_updated is not None else (base_updated or "")
        if live_updated != pinned:
            _exit_conflict(
                args,
                key,
                expected=pinned,
                actual=live_updated,
                backup_path=backup_path,
            )

    client.request("PUT", f"/rest/api/2/issue/{key}", body=payload)
    updated_fields = sorted(payload["fields"].keys())

    verified_status: str | None = None
    if description is not None and not no_verify:
        after_snap = client.request(
            "GET", f"/rest/api/2/issue/{key}?fields=description,updated"
        ) or {}
        actual_desc = (after_snap.get("fields") or {}).get("description") or ""
        verified_status = verify_body_match(
            description, actual_desc, strict_crlf=strict_verify
        )
        if verified_status == "mismatch":
            mismatch_diff = unified_diff_text(
                description, actual_desc, label=f"{key} (intended vs stored)"
            )
            print(
                f"Error: post-write verification failed for {key}; stored "
                "description does not match intended payload.",
                file=sys.stderr,
            )
            if mismatch_diff:
                print(mismatch_diff.rstrip("\n"), file=sys.stderr)
            if backup_path is not None:
                print(
                    f"Raw pre-write backup preserved at: {backup_path}",
                    file=sys.stderr,
                )
            if _output_format(args) == "json":
                fail_out: dict[str, object] = {
                    "issue": key,
                    "updated_fields": updated_fields,
                    "verified": "mismatch",
                    "diff": mismatch_diff,
                }
                if backup_path is not None:
                    fail_out["backup_file"] = str(backup_path)
                print(json.dumps(fail_out, ensure_ascii=False))
            sys.exit(1)
        if verified_status == "crlf_normalized":
            print(
                f"Note: {key} stored description matches after CRLF/LF "
                "line-ending normalization.",
                file=sys.stderr,
            )

    cache_dir = resolve_cache_dir(args.dir, server=args.server)
    invalidate(key, cache_dir)
    if _output_format(args) == "text":
        print(
            f"Updated {key} fields {updated_fields}; cache entry invalidated.",
            file=sys.stderr,
        )
    live_out: dict[str, object] = {"issue": key, "updated_fields": updated_fields}
    if verified_status is not None:
        live_out["verified"] = verified_status
    if backup_path is not None:
        live_out["backup_file"] = str(backup_path)
    _emit(args, client, live_out)


# --------------------------------------------------------------------------- #
# convert-to-issue / convert-to-subtask / reparent
# --------------------------------------------------------------------------- #
#
# All three subcommands drive the JIRA Server Convert wizard, because
# PUT /rest/api/2/issue/{KEY} silently no-ops on the parent field for this
# server's Field Configuration Scheme. Full rationale + traps:
#   docs/reparent-subtasks-via-convert-wizard.md

def _refresh_form(
    html: str,
    fallback_token: str,
    fallback_guid: str,
) -> tuple[str, str]:
    """Re-extract ``atl_token``/``guid`` from a wizard step's response HTML.

    Stale tokens give the same XSRF rejection as missing ones, so we always
    re-parse. In dry-run mode ``html`` is empty and we keep the placeholders.
    """
    form = parse_form(html)
    return (
        form["atl_token"] or fallback_token,
        form["guid"] or fallback_guid,
    )


def _drive_subtask_to_task(
    session: SessionClient,
    issue_id: str,
    atl_token: str,
    guid: str,
    issuetype_id: str,
) -> None:
    """Run wizard steps 1, 3, 4 of ConvertSubTask (Step 2 skipped for Task)."""
    html = session.html_post(
        SUBTASK_WIZARD["step1"],
        build_subtask_step1(issue_id, atl_token, guid, issuetype_id),
    )
    check_xsrf(html)
    atl_token, guid = _refresh_form(html, atl_token, guid)

    html = session.html_post(
        SUBTASK_WIZARD["step3"],
        build_subtask_step3(issue_id, atl_token, guid),
    )
    check_xsrf(html)
    atl_token, guid = _refresh_form(html, atl_token, guid)

    html = session.html_post(
        SUBTASK_WIZARD["step4"],
        build_subtask_step4(issue_id, atl_token, guid),
    )
    check_xsrf(html)


def _drive_task_to_subtask(
    session: SessionClient,
    issue_id: str,
    atl_token: str,
    guid: str,
    issuetype_id: str,
    parent_key: str,
) -> None:
    """Run wizard steps 1, 3, 4 of ConvertIssue (Step 2 skipped)."""
    html = session.html_post(
        ISSUE_WIZARD["step1"],
        build_issue_step1(issue_id, atl_token, guid, issuetype_id, parent_key),
    )
    check_xsrf(html)
    atl_token, guid = _refresh_form(html, atl_token, guid)

    html = session.html_post(
        ISSUE_WIZARD["step3"],
        build_issue_step3(issue_id, atl_token, guid),
    )
    check_xsrf(html)
    atl_token, guid = _refresh_form(html, atl_token, guid)

    html = session.html_post(
        ISSUE_WIZARD["step4"],
        build_issue_step4(issue_id, atl_token, guid),
    )
    check_xsrf(html)


def _fetch_meta(
    key: str, *, server: str = DEFAULT_SERVER
) -> tuple[str, str, str | None]:
    """Return ``(issue_id, issuetype_name, parent_key_or_None)`` for ``key``.

    Raises :class:`JiraError` on a failed fetch. ``main()`` maps it to the
    exit-code contract; ``reparent`` catches it first after its first wizard
    POST so it can print the atomicity warning.
    """
    data = fetch_issue(key, server=server)
    if not data:
        raise JiraError(f"Failed to fetch {key}: empty response")
    issue_id = str(data.get("id", ""))
    fields = data.get("fields") or {}
    cur_type = (fields.get("issuetype") or {}).get("name") or ""
    cur_parent = (fields.get("parent") or {}).get("key")
    return issue_id, cur_type, cur_parent


def _require_atl(form: dict[str, str | None], where: str) -> tuple[str, str]:
    if not form.get("atl_token"):
        print(
            f"Error: could not extract atl_token from {where}. Has the wizard "
            "page shape changed?",
            file=sys.stderr,
        )
        sys.exit(1)
    return form["atl_token"], (form.get("guid") or "")


def _require_convert_supported(args) -> None:
    profile = _active_profile(args)
    if not profile.convert_wizard_supported:
        print(
            f"Error: convert/reparent is not yet supported on {profile.base_url} "
            f"(profile={profile.name}).",
            file=sys.stderr,
        )
        sys.exit(1)


def cmd_convert_to_issue(args) -> None:
    _require_convert_supported(args)
    key = parse_issue_key(args.issue)
    target_type = args.type or "Task"

    issue_id, cur_type, cur_parent = _fetch_meta(key, server=args.server)
    if cur_type != "Sub-task":
        print(
            f"Error: {key} is currently type={cur_type!r}; convert-to-issue "
            "requires a Sub-task. (Use 'reparent' to move between parents.)",
            file=sys.stderr,
        )
        sys.exit(1)

    session = _make_session(args)

    if _is_dry_run(args):
        _drive_subtask_to_task(
            session,
            issue_id,
            DRY_RUN_TOKEN_PLACEHOLDER,
            DRY_RUN_TOKEN_PLACEHOLDER,
            DRY_RUN_ISSUETYPE_PLACEHOLDER,
        )
        _emit(args, session, None)
        return

    session.login()
    page = session.html_get(f"{SUBTASK_WIZARD['page']}?id={issue_id}")
    atl_token, guid = _require_atl(parse_form(page), "ConvertSubTask page")
    try:
        issuetype_id = resolve_issuetype_id(page, target_type)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    _drive_subtask_to_task(session, issue_id, atl_token, guid, issuetype_id)

    _, after_type, after_parent = _fetch_meta(key, server=args.server)
    if after_type != target_type or after_parent is not None:
        print(
            f"!!! WARNING: {key} did NOT land in the expected state.\n"
            f"!!!   wanted type={target_type!r}, parent=(none)\n"
            f"!!!   got    type={after_type!r}, parent={after_parent!r}\n"
            f"!!! Manual recovery may be required: "
            f"{args.server.rstrip('/')}/browse/{key}",
            file=sys.stderr,
        )
        sys.exit(1)

    cache_dir = resolve_cache_dir(args.dir, server=args.server)
    invalidate(key, cache_dir)
    if cur_parent:
        invalidate(cur_parent, cache_dir)

    if _output_format(args) == "text":
        prev = cur_parent or "(none)"
        print(
            f"Converted {key}: Sub-task -> {target_type} "
            f"(previous parent: {prev}); cache invalidated.",
            file=sys.stderr,
        )
    _emit(args, session, {
        "issue": key,
        "type": target_type,
        "previous_parent": cur_parent,
    })


def cmd_convert_to_subtask(args) -> None:
    _require_convert_supported(args)
    if not (args.to or "").strip():
        print("Error: --to <PARENT> is required and must be non-empty.",
              file=sys.stderr)
        sys.exit(1)

    key = parse_issue_key(args.issue)
    parent_key = parse_issue_key(args.to)
    target_type = args.type or "Sub-task"

    issue_id, cur_type, _cur_parent = _fetch_meta(key, server=args.server)
    if cur_type == "Sub-task":
        print(
            f"Error: {key} is already a Sub-task. Use 'reparent' to move "
            "it under a different parent.",
            file=sys.stderr,
        )
        sys.exit(1)

    _parent_id, parent_type, _ = _fetch_meta(parent_key, server=args.server)
    if parent_type == "Sub-task":
        print(
            f"Error: --to {parent_key!r} is itself a Sub-task. Choose a "
            "non-subtask parent.",
            file=sys.stderr,
        )
        sys.exit(1)

    session = _make_session(args)

    if _is_dry_run(args):
        _drive_task_to_subtask(
            session,
            issue_id,
            DRY_RUN_TOKEN_PLACEHOLDER,
            DRY_RUN_TOKEN_PLACEHOLDER,
            DRY_RUN_ISSUETYPE_PLACEHOLDER,
            parent_key,
        )
        _emit(args, session, None)
        return

    session.login()
    page = session.html_get(f"{ISSUE_WIZARD['page']}?id={issue_id}")
    atl_token, guid = _require_atl(parse_form(page), "ConvertIssue page")
    try:
        issuetype_id = resolve_issuetype_id(page, target_type)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    _drive_task_to_subtask(
        session, issue_id, atl_token, guid, issuetype_id, parent_key
    )

    _, after_type, after_parent = _fetch_meta(key, server=args.server)
    if after_type != target_type or after_parent != parent_key:
        print(
            f"!!! WARNING: {key} did NOT land in the expected state.\n"
            f"!!!   wanted type={target_type!r}, parent={parent_key!r}\n"
            f"!!!   got    type={after_type!r}, parent={after_parent!r}\n"
            f"!!! Manual recovery may be required: "
            f"{args.server.rstrip('/')}/browse/{key}",
            file=sys.stderr,
        )
        sys.exit(1)

    cache_dir = resolve_cache_dir(args.dir, server=args.server)
    invalidate(key, cache_dir)
    invalidate(parent_key, cache_dir)

    if _output_format(args) == "text":
        print(
            f"Converted {key} to {target_type} under {parent_key}; "
            "cache invalidated for both.",
            file=sys.stderr,
        )
    _emit(args, session, {
        "issue": key,
        "parent": parent_key,
        "type": target_type,
    })


def _reparent_warning(
    args, key: str, new_parent_key: str, state: str, cause: BaseException,
) -> NoReturn:
    """Report a reparent that may have changed the issue, then exit.

    Exits 2 when the cause is a 401, so callers still stop instead of
    retrying with rejected credentials, and 1 otherwise.
    """
    server = args.server
    print(
        "\n!!! ATOMICITY WARNING: reparent did not finish.\n"
        f"!!! {state}\n"
        f"!!! Check it: cubrid-jira search {key} --no-recurse --server {server}\n"
        f"!!! If it is a Task with no parent, convert it to a Sub-task of "
        f"{new_parent_key} at {server.rstrip('/')}/browse/{key}, or run:\n"
        f"!!!   cubrid-jira convert-to-subtask {key} --to {new_parent_key} "
        f"--server {server} --yes\n"
        f"!!! Cause: {cause}",
        file=sys.stderr,
    )
    sys.exit(2 if getattr(cause, "code", None) == 401 else 1)


def cmd_reparent(args) -> None:
    _require_convert_supported(args)
    if not (args.to or "").strip():
        print("Error: --to <PARENT> is required and must be non-empty.",
              file=sys.stderr)
        sys.exit(1)

    key = parse_issue_key(args.issue)
    new_parent_key = parse_issue_key(args.to)
    intermediate_type = "Task"
    target_type = "Sub-task"

    issue_id, cur_type, cur_parent = _fetch_meta(key, server=args.server)
    if cur_type != "Sub-task":
        print(
            f"Error: {key} is currently type={cur_type!r}; reparent requires "
            "a Sub-task. (Use 'convert-to-subtask' to attach a non-subtask.)",
            file=sys.stderr,
        )
        sys.exit(1)
    if cur_parent == new_parent_key:
        print(
            f"Error: {key} is already a Sub-task of {new_parent_key} — nothing to do.",
            file=sys.stderr,
        )
        sys.exit(1)

    _np_id, np_type, _ = _fetch_meta(new_parent_key, server=args.server)
    if np_type == "Sub-task":
        print(
            f"Error: --to {new_parent_key!r} is itself a Sub-task. Choose a "
            "non-subtask parent.",
            file=sys.stderr,
        )
        sys.exit(1)

    session = _make_session(args)

    if _is_dry_run(args):
        # Plan both halves with placeholders.
        _drive_subtask_to_task(
            session,
            issue_id,
            DRY_RUN_TOKEN_PLACEHOLDER,
            DRY_RUN_TOKEN_PLACEHOLDER,
            DRY_RUN_ISSUETYPE_PLACEHOLDER,
        )
        _drive_task_to_subtask(
            session,
            issue_id,
            DRY_RUN_TOKEN_PLACEHOLDER,
            DRY_RUN_TOKEN_PLACEHOLDER,
            DRY_RUN_ISSUETYPE_PLACEHOLDER,
            new_parent_key,
        )
        _emit(args, session, None)
        return

    session.login()

    # --- Forward half (Sub-task -> Task; drops parent). --------------- #
    fwd_page = session.html_get(f"{SUBTASK_WIZARD['page']}?id={issue_id}")
    atl_token, guid = _require_atl(
        parse_form(fwd_page), "ConvertSubTask page"
    )
    try:
        fwd_type = resolve_issuetype_id(fwd_page, intermediate_type)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    try:
        _drive_subtask_to_task(session, issue_id, atl_token, guid, fwd_type)
        _, inter_type, inter_parent = _fetch_meta(key, server=args.server)
    except (Exception, KeyboardInterrupt) as exc:
        _reparent_warning(
            args, key, new_parent_key,
            f"{key} may now be a Task with no parent.", exc,
        )
    if inter_type != intermediate_type or inter_parent is not None:
        _reparent_warning(
            args, key, new_parent_key,
            f"The first half did not leave {key} as a Task with no parent, so "
            "the second half was not attempted.",
            RuntimeError(
                f"intermediate state: type={inter_type!r}, parent={inter_parent!r}"
            ),
        )

    # --- ATOMICITY BOUNDARY ------------------------------------------- #
    # From here on, any failure leaves the issue as a Task with no parent.
    try:
        rev_page = session.html_get(f"{ISSUE_WIZARD['page']}?id={issue_id}")
        rev_form = parse_form(rev_page)
        if not rev_form["atl_token"]:
            raise RuntimeError(
                "could not extract atl_token from ConvertIssue page"
            )
        rev_type = resolve_issuetype_id(rev_page, target_type)
        _drive_task_to_subtask(
            session,
            issue_id,
            rev_form["atl_token"],
            rev_form.get("guid") or "",
            rev_type,
            new_parent_key,
        )
    except (Exception, KeyboardInterrupt) as exc:
        _reparent_warning(
            args, key, new_parent_key,
            f"{key} is now a Task with no parent and needs recovery.", exc,
        )

    try:
        _, final_type, final_parent = _fetch_meta(key, server=args.server)
    except (Exception, KeyboardInterrupt) as exc:
        _reparent_warning(
            args, key, new_parent_key,
            f"Every wizard step was sent, but the final state of {key} "
            "could not be read.", exc,
        )
    if final_type != target_type or final_parent != new_parent_key:
        _reparent_warning(
            args, key, new_parent_key,
            f"{key} is now a Task with no parent and needs recovery.",
            RuntimeError(
                f"final state after reverse conversion: "
                f"type={final_type!r}, parent={final_parent!r}"
            ),
        )

    cache_dir = resolve_cache_dir(args.dir, server=args.server)
    for touched in (key, cur_parent, new_parent_key):
        if touched:
            invalidate(touched, cache_dir)

    if _output_format(args) == "text":
        old = cur_parent or "(none)"
        print(
            f"Reparented {key}: {old} -> {new_parent_key}; cache invalidated "
            "for all three keys.",
            file=sys.stderr,
        )
    _emit(args, session, {
        "issue": key,
        "from_parent": cur_parent,
        "to_parent": new_parent_key,
    })


# --------------------------------------------------------------------------- #
# argparse wiring
# --------------------------------------------------------------------------- #

def _add_field_flag(p: argparse.ArgumentParser) -> None:
    """Add the repeatable ``--field FIELD=VALUE`` flag.

    FIELD may be a raw ``customfield_NNN`` id or a display name (e.g.
    ``"QA Scenario"``). Names are resolved against the cached field map
    populated by a one-time ``GET /rest/api/2/field`` and refreshed on
    cache miss. Repeat ``--field`` to set multiple fields:

      cubrid-jira create ... --field 'QA Scenario={"value":"Required"}' \
                             --field customfield_210566=...
    """
    p.add_argument(
        "--field",
        action="append",
        dest="fields",
        default=None,
        metavar="FIELD=VALUE",
        help=(
            'Set an arbitrary JIRA field. FIELD is a custom-field id '
            '(e.g. customfield_210565) or display name (e.g. "QA Scenario"); '
            'names are resolved via /rest/api/2/field and cached on disk. '
            'Repeat for multiple fields. Use JSON objects/arrays for select '
            'fields and bare strings for text fields. Example: '
            '--field \'QA Scenario={"value":"Required"}\'.'
        ),
    )


def _add_affects_version_flag(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--affects-version",
        action="append",
        dest="affects_versions",
        default=None,
        metavar="VERSION",
        help=(
            "Affects Version/s name (e.g. guava). Repeat for multiple versions. "
            "Required for Correct Error in CBRD; '11.5' normalizes to 'guava'."
        ),
    )


def _add_affects_later_versions_flag(
    p: argparse.ArgumentParser, *, allow_clear: bool = False
) -> None:
    help_on = (
        "Check 'Affects Later Versions' (CBRD only). Requires a starting major "
        "version from 10.2, 11.0, 11.2, 11.3, 11.4 so JIRA auto-adds all later "
        "maintained versions through guava."
    )
    if not allow_clear:
        p.add_argument(
            "--affects-later-versions",
            action="store_true",
            default=False,
            help=help_on,
        )
        return
    group = p.add_mutually_exclusive_group()
    group.add_argument(
        "--affects-later-versions",
        dest="affects_later_versions",
        action="store_true",
        default=None,
        help=help_on,
    )
    group.add_argument(
        "--no-affects-later-versions",
        dest="affects_later_versions",
        action="store_false",
        help=(
            "Uncheck 'Affects Later Versions' (CBRD only; does not remove "
            "previously auto-added versions unless --affects-version is also passed)."
        ),
    )


def _add_fix_version_flag(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--fix-version",
        action="append",
        dest="fix_versions",
        default=None,
        metavar="VERSION",
        help=(
            "Fix Version/s name (e.g. guava). Repeat for multiple versions. "
            "'Check in fix' needs one unless the issue already has it; "
            "on update it replaces the whole list."
        ),
    )


def _add_planned_version_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--planned-version",
        action="append",
        dest="planned_versions",
        default=None,
        metavar="VERSION",
        help=(
            "Planned Version(s) (customfield_210441) name (e.g. guava). Repeat "
            "for multiple versions; replaces the whole list and normalizes "
            "'11.5' to 'guava'. Blocked on CBRD unless --allow-planned-version "
            "is also passed."
        ),
    )
    p.add_argument(
        "--allow-planned-version",
        action="store_true",
        default=False,
        help=(
            "Explicit opt-in allowing update to modify Planned Version(s) "
            "(customfield_210441). Reserved for the narrow exception where a "
            "huckleberry-tagged issue merged into develop (guava)."
        ),
    )


def _add_profile_flag(p: argparse.ArgumentParser, *, default_profile: str | None = None) -> None:
    p.add_argument(
        "--profile",
        choices=("org", "com"),
        default=None,
        help=(
            f"Server profile (org=https://jira.cubrid.org, com=http://jira.cubrid.com"
            + (f"; default: {default_profile}" if default_profile else "")
            + ")."
        ),
    )


def _add_write_globals(
    p: argparse.ArgumentParser,
    *,
    default_server: str = DEFAULT_SERVER,
    default_profile: str | None = None,
) -> None:
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the resolved request without sending it (default behavior).",
    )
    p.add_argument(
        "--yes",
        action="store_true",
        help="Required for live writes; without it commands stay in dry-run mode.",
    )
    p.add_argument(
        "--server",
        default=None,
        help=(
            f"JIRA server base URL (default: {default_server}); "
            "use http://jira.cubrid.com for RND issues."
        ),
    )
    _add_profile_flag(p, default_profile=default_profile)
    p.add_argument(
        "-d", "--dir",
        default=None,
        metavar="DIR",
        help="Cache directory (default: $CUBRID_JIRA_DIR or "
             "~/.local/share/cubrid-jira/issues/).",
    )
    p.add_argument(
        "--output",
        choices=("text", "json"),
        default="text",
        help="Output format. 'json' prints a single-line result object on stdout "
             "(for piping into jq/agents); errors still go to stderr.",
    )


def _add_body_input_flag(p: argparse.ArgumentParser, target: str) -> None:
    p.add_argument(
        "--from",
        dest="input_format",
        choices=("markdown", "html", "jira"),
        default="markdown",
        help=(
            f"Input format for {target}: markdown converts to the server's "
            "default body format (Jira wiki on .org, JEditor HTML on .com); "
            "html sends raw JEditor HTML; jira sends raw Jira wiki markup "
            "with inline-markup spacing fixes."
        ),
    )
    p.add_argument(
        "--body-format",
        dest="body_format",
        choices=("auto", "jira", "html"),
        default="auto",
        help=(
            "Target body format when --from markdown is used "
            "(auto=server profile default)."
        ),
    )


def _build_parser(
    *,
    prog: str = "cubrid-jira",
    pinned_profile: str | None = None,
) -> argparse.ArgumentParser:
    default_server = COM_PROFILE.base_url if pinned_profile == "com" else DEFAULT_SERVER
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Read + write CUBRID JIRA issues. Write commands are dry-run by "
            "default; pass --yes to actually send. The default server is "
            f"{default_server}; server-aware commands can target "
            "jira.cubrid.com with --server or cubrid-jira-com."
        ),
    )
    sub = parser.add_subparsers(dest="cmd", required=True, metavar="SUBCOMMAND")

    p_search = sub.add_parser(
        "search",
        help="Cache-first read of one issue; prints markdown to stdout.",
    )
    p_search.add_argument("issue", help="Issue key (e.g. CBRD-12345) or full browse URL")
    p_search.add_argument(
        "--server",
        default=None,
        help=f"JIRA server base URL (default: {default_server}).",
    )
    _add_profile_flag(p_search, default_profile=pinned_profile)
    p_search.add_argument(
        "-d", "--dir", default=None, metavar="DIR",
        help="Cache directory (default: $CUBRID_JIRA_DIR or "
             "~/.local/share/cubrid-jira/issues/).",
    )
    p_search.add_argument("--no-recurse", action="store_true",
                          help="Only fetch the requested issue.")
    search_freshness = p_search.add_mutually_exclusive_group()
    search_freshness.add_argument(
        "--force", action="store_true",
        help="Deprecated compatibility flag; search fetches live by default.",
    )
    search_freshness.add_argument(
        "--cache-only", "--offline", action="store_true", dest="cache_only",
        help="Read cached markdown without contacting JIRA.",
    )
    p_search.add_argument(
        "--raw-description", "--raw-body",
        action="store_true",
        dest="raw_description",
        help="Fetch live and print the raw stored description untouched "
             "(useful for inspecting JEditor HTML or extracting surgical-edit snippets).",
    )
    p_search.add_argument(
        "--output",
        choices=("text", "json"),
        default="text",
        help="Output format for --raw-description (default: text).",
    )
    p_search.set_defaults(func=cmd_search)

    p_jql = sub.add_parser(
        "jql",
        help="Run a JQL query and list matching issues (read-only).",
    )
    p_jql.add_argument(
        "jql",
        metavar="JQL",
        help='JQL query string, e.g. "assignee = jdoe AND status not in '
             '(Resolved, Closed, Done) ORDER BY updated DESC".',
    )
    p_jql.add_argument(
        "--fields", default=JQL_DEFAULT_FIELDS,
        help="Comma-separated issue fields to request (default: "
             f"{JQL_DEFAULT_FIELDS}). Honored as-is for --output json; for the "
             "text table the display columns are always included.",
    )
    p_jql.add_argument(
        "--max", type=_non_negative_int, default=50, metavar="N",
        help="Maximum issues to return (maxResults; default 50).",
    )
    p_jql.add_argument(
        "--start-at", type=_non_negative_int, default=0, metavar="N",
        help="0-based index of the first result (startAt; for pagination).",
    )
    p_jql.add_argument(
        "--output", choices=("text", "json"), default="text",
        help="Output format. 'text' prints a markdown table; 'json' prints the "
             "raw /rest/api/2/search response on one line (for jq/agents).",
    )
    p_jql.add_argument(
        "--server",
        default=None,
        help=f"JIRA server base URL (default: {default_server}).",
    )
    _add_profile_flag(p_jql, default_profile=pinned_profile)
    p_jql.set_defaults(func=cmd_jql)

    p_attach = sub.add_parser(
        "attachment",
        help="Download an issue's attachments (files + metadata manifest).",
    )
    p_attach.add_argument(
        "issue", help="Issue key (e.g. CBRD-12345) or full browse URL."
    )
    p_attach.add_argument(
        "--out", default=None, metavar="DIR",
        help="Download directory (default: $CUBRID_JIRA_DIR/attachments/<KEY>/ "
             "or ~/.local/share/cubrid-jira/attachments/<KEY>/).",
    )
    p_attach.add_argument(
        "--list", action="store_true",
        help="List attachment metadata only; do not download.",
    )
    p_attach.add_argument(
        "--max-bytes", type=_non_negative_int, default=5 * 1024 * 1024, metavar="N",
        help="Abort downloads that exceed N bytes on the wire (default 5242880 "
             "= 5 MiB); oversize attachments are still listed in the manifest. "
             "Enforced on received bytes, not the server-reported size.",
    )
    p_attach.add_argument(
        "--filter", default=None, metavar="GLOB",
        help="Only download or list attachments whose filename matches GLOB.",
    )
    p_attach.add_argument(
        "--server",
        default=None,
        help=f"JIRA server base URL (default: {default_server}).",
    )
    _add_profile_flag(p_attach, default_profile=pinned_profile)
    p_attach.add_argument(
        "--output", choices=("text", "json"), default="text",
        help="Output format. 'text' prints a per-file table; 'json' prints the "
             "manifest on one line (for jq/agents).",
    )
    p_attach.set_defaults(func=cmd_attachment)

    p_attach_up = sub.add_parser(
        "attachment-upload",
        help="Upload local file(s) as attachments to an issue.",
    )
    p_attach_up.add_argument(
        "issue", help="Issue key (e.g. RND-2930) or full browse URL."
    )
    p_attach_up.add_argument(
        "--file",
        action="append",
        dest="files",
        required=True,
        metavar="PATH",
        help="Local file path to upload. Repeat for multiple files.",
    )
    _add_write_globals(p_attach_up, default_server=default_server, default_profile=pinned_profile)
    p_attach_up.set_defaults(func=cmd_attachment_upload)

    p_create = sub.add_parser("create", help="Create a new issue.")
    p_create.add_argument("--project", required=True, help="Project key, e.g. CBRD.")
    p_create.add_argument("--type", required=True, help="Issue type, e.g. Bug, Task.")
    p_create.add_argument("--parent", metavar="KEY",
                          help="Parent issue key, e.g. CBRD-27193; required for --type Sub-task.")
    p_create.add_argument("--summary", required=True, help="Issue summary (title).")
    p_create.add_argument("--description-file", metavar="PATH",
                          help="Markdown file for the issue description; "
                               "use --from jira for raw Jira wiki markup.")
    p_create.add_argument("--priority",
                          help="One of: Blocker, Critical, Major, Minor, Trivial. "
                               "Applied after creation by a follow-up edit "
                               "(PUT issue), because the create screen does not "
                               "accept priority.")
    p_create.add_argument("--assignee", help="JIRA username to assign on creation.")
    p_create.add_argument("--label", action="append", dest="labels", metavar="LABEL",
                          help="Repeat for multiple labels.")
    p_create.add_argument("--component", action="append", dest="components",
                          metavar="NAME", help="Repeat for multiple components.")
    _add_affects_version_flag(p_create)
    _add_affects_later_versions_flag(p_create)
    p_create.add_argument("--link-relates", action="append", dest="link_relates",
                          metavar="KEY",
                          help="After creation, link the new issue as 'Relates' to KEY.")
    p_create.add_argument("--link-blocks", action="append", dest="link_blocks",
                          metavar="KEY",
                          help="After creation, link the new issue as 'Blocks' to KEY.")
    p_create.add_argument(
        "--no-defaults", action="store_true",
        help="Ignore ~/.config/cubrid-jira/defaults.toml ($CUBRID_JIRA_DEFAULTS).",
    )
    p_create.add_argument(
        "--refresh-meta", action="store_true",
        help="Force refresh of cached createmeta-<PROJECT>.json before validating.",
    )
    p_create.add_argument(
        "--no-createmeta", action="store_true",
        help="Skip createmeta dry-run validation (offline/legacy fallback).",
    )
    _add_field_flag(p_create)
    _add_body_input_flag(p_create, "--description-file")
    _add_write_globals(p_create, default_server=default_server, default_profile=pinned_profile)
    p_create.set_defaults(func=cmd_create)

    p_comment = sub.add_parser("comment", help="Add a comment to an issue.")
    p_comment.add_argument("issue", help="Issue key, e.g. CBRD-12345.")
    p_comment.add_argument("--body-file", required=True, metavar="PATH",
                           help="Markdown file for the comment body; "
                                "use --from jira for raw Jira wiki markup.")
    p_comment.add_argument(
        "--allow-planned-version-comment",
        action="store_true",
        default=False,
        help="Bypass the Planned Version comment assignment-scope and "
             "AI-marker guard on jira.cubrid.org (for human-authored or "
             "factual references).",
    )
    _add_body_input_flag(p_comment, "--body-file")
    _add_write_globals(p_comment, default_server=default_server, default_profile=pinned_profile)
    p_comment.set_defaults(func=cmd_comment)

    p_lint = sub.add_parser(
        "lint",
        help="Find {{ }} markers that touch a letter or digit, in a local body "
             "file or in an issue's description and comments (read-only).",
    )
    p_lint.add_argument(
        "issue", metavar="TARGET",
        help="Body file ('-' for stdin), issue key, or browse URL.",
    )
    p_lint.add_argument(
        "--from", dest="input_format", choices=("markdown", "html", "jira"),
        default=None,
        help="File targets only: input format, converted as a write would "
             "convert it (default: markdown).",
    )
    p_lint.add_argument(
        "--body-format", dest="body_format", choices=("auto", "jira", "html"),
        default="auto",
        help="File targets only: target body format when --from markdown.",
    )
    p_lint.add_argument(
        "--fix", action="store_true",
        help="File targets only: print the converted Jira body to stdout and "
             "the report to stderr.",
    )
    p_lint.add_argument(
        "--server", default=None,
        help=f"JIRA server base URL for issue targets (default: {default_server}).",
    )
    _add_profile_flag(p_lint, default_profile=pinned_profile)
    p_lint.add_argument(
        "--output", choices=("text", "json"), default="text",
        help="'json' prints one result object on stdout.",
    )
    p_lint.set_defaults(func=cmd_lint)

    p_comment_list = sub.add_parser(
        "comment-list",
        help="List comments on an issue (read-only; always hits the network).",
    )
    p_comment_list.add_argument("issue", help="Issue key, e.g. CBRD-12345.")
    p_comment_list.add_argument(
        "--limit", type=int, default=50, metavar="N",
        help="Keep only the N most recent comments (default 50). "
             "Pass 0 for no limit.",
    )
    _add_write_globals(p_comment_list, default_server=default_server, default_profile=pinned_profile)
    p_comment_list.set_defaults(func=cmd_comment_list)

    p_comment_update = sub.add_parser(
        "comment-update",
        help="Edit an existing comment on an issue.",
    )
    p_comment_update.add_argument("issue", help="Issue key, e.g. CBRD-12345.")
    p_comment_update.add_argument(
        "--id", required=True, metavar="COMMENT-ID",
        help="Comment ID to update (capture via `comment-list --output json`).",
    )
    p_comment_update.add_argument(
        "--body-file", required=True, metavar="PATH",
        help="Markdown file for the new comment body; '-' reads stdin. "
             "Use --from jira for raw Jira wiki markup.",
    )
    p_comment_update.add_argument(
        "--allow-planned-version-comment",
        action="store_true",
        default=False,
        help="Bypass the Planned Version comment assignment-scope and "
             "AI-marker guard on jira.cubrid.org (for human-authored or "
             "factual references).",
    )
    _add_body_input_flag(p_comment_update, "--body-file")
    _add_write_globals(p_comment_update, default_server=default_server, default_profile=pinned_profile)
    p_comment_update.set_defaults(func=cmd_comment_update)

    p_comment_delete = sub.add_parser(
        "comment-delete",
        help="Delete a comment on an issue (irreversible).",
    )
    p_comment_delete.add_argument("issue", help="Issue key, e.g. CBRD-12345.")
    p_comment_delete.add_argument(
        "--id", required=True, metavar="COMMENT-ID",
        help="Comment ID to delete (capture via `comment-list --output json`).",
    )
    _add_write_globals(p_comment_delete, default_server=default_server, default_profile=pinned_profile)
    p_comment_delete.set_defaults(func=cmd_comment_delete)

    p_link = sub.add_parser("link", help="Create a link between two issues.")
    p_link.add_argument("issue", help="Source issue key (inwardIssue).")
    p_link.add_argument("--type", required=True, dest="link_type",
                        help="Link type: Blocks | Cloners | Duplicate | Relates "
                             "(com also supports Git Code Review | Problem/Incident).")
    p_link.add_argument("--to", required=True,
                        help="Target issue key (outwardIssue).")
    _add_write_globals(p_link, default_server=default_server, default_profile=pinned_profile)
    p_link.set_defaults(func=cmd_link)

    p_unlink = sub.add_parser(
        "unlink",
        help="Delete one link between two issues.",
        description=(
            "Delete exactly one issue link. The link is found with a read-only "
            "GET of ISSUE's issuelinks (it runs in dry-run too), matching --to "
            "in either direction, then removed with DELETE /rest/api/2/issueLink/ID. "
            "No match, or more than one, exits 1 and lists the links."
        ),
    )
    p_unlink.add_argument("issue", help="Issue whose link to delete.")
    p_unlink.add_argument(
        "--to", default=None, metavar="KEY",
        help="The other issue of the link, inward or outward.",
    )
    p_unlink.add_argument(
        "--type", default=None, dest="link_type", metavar="TYPE",
        help="Only match links of this type name (case-insensitive), e.g. Relates.",
    )
    p_unlink.add_argument(
        "--link-id", default=None, metavar="ID",
        help="Delete this exact link id; it must be one of ISSUE's links.",
    )
    _add_write_globals(p_unlink, default_server=default_server, default_profile=pinned_profile)
    p_unlink.set_defaults(func=cmd_unlink)

    p_transition = sub.add_parser(
        "transition",
        help="Transition an issue to another workflow state.",
    )
    p_transition.add_argument("issue", help="Issue key, e.g. CBRD-12345.")
    p_transition.add_argument(
        "--to", default=None,
        help="Target transition name (case-insensitive). Omit to list available transitions.",
    )
    p_transition.add_argument(
        "--resolution", default=None, metavar="NAME",
        help=(
            "Resolution name (case-insensitive), e.g. \"Not a bug\". Required "
            "whenever the transition carries a resolution field (JIRA would "
            "otherwise silently apply its default, Fixed); an error otherwise. "
            "Omit --to to see which transitions carry one and the allowed names."
        ),
    )
    _add_affects_version_flag(p_transition)
    _add_affects_later_versions_flag(p_transition)
    _add_fix_version_flag(p_transition)
    _add_write_globals(p_transition, default_server=default_server, default_profile=pinned_profile)
    p_transition.set_defaults(func=cmd_transition)

    p_assign = sub.add_parser("assign", help="Set or clear an issue's assignee.")
    p_assign.add_argument("issue", help="Issue key, e.g. CBRD-12345.")
    p_assign.add_argument("--to", required=True,
                          help='JIRA username, or "" to unassign.')
    _add_write_globals(p_assign, default_server=default_server, default_profile=pinned_profile)
    p_assign.set_defaults(func=cmd_assign)

    p_update = sub.add_parser(
        "update",
        help="Edit fields on an existing issue (summary, description, priority, "
             "labels, components).",
    )
    p_update.add_argument("issue", help="Issue key, e.g. CBRD-12345.")
    p_update.add_argument("--summary", default=None,
                          help="New issue summary (title).")
    p_update.add_argument("--description-file", metavar="PATH", default=None,
                          help="Markdown file whose contents replace the issue "
                               "description. Use '-' to read from stdin; "
                               "use --from html/jira for raw HTML or Jira wiki.")
    p_update.add_argument("--replace-file", metavar="PATH", default=None,
                          help="JSON array of {\"old\": ..., \"new\": ...} surgical "
                               "replacements applied to the live description "
                               "(mutually exclusive with --description-file).")
    p_update.add_argument("--replace-old", metavar="STR", default=None,
                          help="Single exact snippet to replace in the live description "
                               "(pair with --replace-new).")
    p_update.add_argument("--replace-new", metavar="STR", default=None,
                          help="Replacement text for --replace-old.")
    p_update.add_argument("--expected-updated", metavar="TIMESTAMP", default=None,
                          help="Optimistic concurrency check: abort (exit 6) if "
                               "fields.updated differs from TIMESTAMP.")
    p_update.add_argument("--backup-dir", metavar="DIR", default=None,
                          help="Directory for raw pre-write description backups "
                               "(default: <cache>/backups/).")
    p_update.add_argument("--no-verify", action="store_true",
                          help="Skip post-write GET description verification.")
    p_update.add_argument("--strict-verify", action="store_true",
                          help="Fail post-write verification if only CRLF/LF line endings differ.")
    p_update.add_argument("--priority", default=None,
                          help="One of: Blocker, Critical, Major, Minor, Trivial.")
    p_update.add_argument("--label", action="append", dest="labels", metavar="LABEL",
                          default=None,
                          help="Repeat for multiple labels. NOTE: replaces the "
                               "full label list (Jira REST 'fields' semantics).")
    p_update.add_argument("--component", action="append", dest="components",
                          metavar="NAME", default=None,
                          help="Repeat for multiple components. NOTE: replaces the "
                               "full component list.")
    _add_affects_version_flag(p_update)
    _add_affects_later_versions_flag(p_update, allow_clear=True)
    _add_fix_version_flag(p_update)
    _add_planned_version_flags(p_update)
    _add_field_flag(p_update)
    _add_body_input_flag(p_update, "--description-file")
    _add_write_globals(p_update, default_server=default_server, default_profile=pinned_profile)
    p_update.set_defaults(func=cmd_update)

    p_convert_issue = sub.add_parser(
        "convert-to-issue",
        help="Convert a Sub-task to a top-level issue (drops the parent).",
    )
    p_convert_issue.add_argument("issue", help="Sub-task key, e.g. CBRD-12345.")
    p_convert_issue.add_argument(
        "--type", default="Task",
        help="Target issue type (default: Task). Resolved against the wizard "
             "page's <select name='issuetype'> at runtime; numeric IDs are NOT "
             "hard-coded since they vary per JIRA install.",
    )
    _add_write_globals(p_convert_issue, default_server=default_server, default_profile=pinned_profile)
    p_convert_issue.set_defaults(func=cmd_convert_to_issue)

    p_convert_sub = sub.add_parser(
        "convert-to-subtask",
        help="Convert a top-level issue to a Sub-task under --to.",
    )
    p_convert_sub.add_argument("issue", help="Issue key, e.g. CBRD-12345.")
    p_convert_sub.add_argument("--to", required=True,
                               help="Parent issue key (must NOT be a Sub-task).")
    p_convert_sub.add_argument(
        "--type", default="Sub-task",
        help="Target sub-task type (default: Sub-task). Resolved at runtime.",
    )
    _add_write_globals(p_convert_sub, default_server=default_server, default_profile=pinned_profile)
    p_convert_sub.set_defaults(func=cmd_convert_to_subtask)

    p_reparent = sub.add_parser(
        "reparent",
        help="Move a Sub-task from its current parent to --to (composes the "
             "two convert-* subcommands).",
    )
    p_reparent.add_argument("issue", help="Sub-task key, e.g. CBRD-12345.")
    p_reparent.add_argument("--to", required=True,
                            help="New parent issue key (must NOT be a Sub-task).")
    _add_write_globals(p_reparent, default_server=default_server, default_profile=pinned_profile)
    p_reparent.set_defaults(func=cmd_reparent)

    return parser


def main(
    argv: list[str] | None = None,
    *,
    pinned_profile: str | None = None,
    prog: str = "cubrid-jira",
) -> None:
    parser = _build_parser(prog=prog, pinned_profile=pinned_profile)
    args = parser.parse_args(argv)
    if hasattr(args, "server"):
        try:
            args.server, args._profile = resolve_server_and_profile(
                getattr(args, "issue", ""),
                args.server,
                explicit_profile=getattr(args, "profile", None),
                pinned_profile=pinned_profile,
            )
        except ServerValidationError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(2)
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
    try:
        args.func(args)
    except IssueKeyError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    except (JiraError, WizardHTTPError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(exit_code_for_http(e.code))
    except (WizardXsrfError, WizardRedirectError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


def main_org(argv: list[str] | None = None) -> None:
    """Entry point for ``cubrid-jira-org`` (pinned to jira.cubrid.org)."""
    main(argv, pinned_profile="org", prog="cubrid-jira-org")


def main_com(argv: list[str] | None = None) -> None:
    """Entry point for ``cubrid-jira-com`` (pinned to jira.cubrid.com)."""
    main(argv, pinned_profile="com", prog="cubrid-jira-com")


if __name__ == "__main__":
    main()
