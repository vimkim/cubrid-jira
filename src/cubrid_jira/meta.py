"""Pure createmeta cache, issue-type resolution, and dry-run field validation.

Layering rule
-------------
PURE module — no ``urllib``, no ``subprocess``.
"""

from __future__ import annotations

import difflib
import json
import time
from pathlib import Path

CREATEMETA_TTL_SECONDS = 24 * 3600
_ALWAYS_POPULATED_FIELDS = frozenset({"project", "summary", "issuetype", "reporter"})


class CreateMetaError(ValueError):
    """Raised when createmeta cannot resolve an issue type or project."""


def load_createmeta_cache(
    path: Path,
    *,
    now: float | None = None,
    ttl: int = CREATEMETA_TTL_SECONDS,
) -> dict | None:
    """Return cached project metadata if present and within ``ttl``, else ``None``."""
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (FileNotFoundError, OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    fetched_at = data.get("fetched_at")
    project = data.get("project")
    if not isinstance(fetched_at, (int, float)) or not isinstance(project, dict):
        return None
    current_time = time.time() if now is None else now
    if current_time - float(fetched_at) > ttl:
        return None
    return project


def save_createmeta_cache(
    path: Path,
    project_meta: dict,
    *,
    now: float | None = None,
) -> None:
    """Persist project createmeta with a ``fetched_at`` timestamp."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "fetched_at": time.time() if now is None else float(now),
        "project": project_meta,
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def extract_project_meta(raw_response: dict, project_key: str) -> dict:
    """Extract the matching project entry from ``/rest/api/2/issue/createmeta``."""
    wanted = project_key.strip().upper()
    for proj in (raw_response or {}).get("projects") or []:
        if isinstance(proj, dict) and str(proj.get("key", "")).strip().upper() == wanted:
            return proj
    raise CreateMetaError(
        f"Project {wanted!r} was not returned by /rest/api/2/issue/createmeta."
    )


def resolve_issue_type(
    project_meta: dict,
    wanted: str,
    *,
    aliases: dict[str, str] | None = None,
) -> dict:
    """Resolve ``wanted`` (numeric ID, display name, or alias) to a createmeta issuetype."""
    issuetypes = [
        it for it in (project_meta.get("issuetypes") or [])
        if isinstance(it, dict)
    ]
    if not issuetypes:
        raise CreateMetaError(
            f"No issue types listed in createmeta for project "
            f"{project_meta.get('key', '?')!r}."
        )

    cleaned = wanted.strip()
    if not cleaned:
        raise CreateMetaError("--type must not be empty.")

    # 1. Exact numeric ID match.
    for it in issuetypes:
        if str(it.get("id", "")).strip() == cleaned:
            return it

    # 2. Case-insensitive display name match.
    folded = cleaned.casefold()
    for it in issuetypes:
        if str(it.get("name", "")).strip().casefold() == folded:
            return it

    # 3. Profile alias match (e.g., Sub-task <-> 부작업).
    if aliases:
        alias_target = aliases.get(cleaned) or aliases.get(folded)
        if alias_target:
            alias_folded = alias_target.strip().casefold()
            for it in issuetypes:
                if str(it.get("name", "")).strip().casefold() == alias_folded:
                    return it

    names = [str(it.get("name", "")) for it in issuetypes if it.get("name")]
    close = difflib.get_close_matches(cleaned, names, n=3, cutoff=0.4)
    allowed_desc = ", ".join(
        f"{it.get('id')}:{it.get('name')!r}"
        + (" [subtask]" if it.get("subtask") else "")
        for it in issuetypes
    )
    hint = f" Close matches: {', '.join(repr(c) for c in close)}." if close else ""
    raise CreateMetaError(
        f"Issue type {wanted!r} is not valid for project "
        f"{project_meta.get('key', '?')!r}.{hint} Allowed: {allowed_desc}"
    )


def priority_on_create_screen(issuetype_meta: dict) -> bool:
    """Return True when the create screen exposes ``priority`` directly."""
    fields = issuetype_meta.get("fields") or {}
    return "priority" in fields


def _allowed_labels(allowed_values: list) -> list[str]:
    out: list[str] = []
    for item in allowed_values:
        if isinstance(item, dict):
            label = item.get("name") or item.get("value") or item.get("id")
            if label is not None:
                out.append(str(label))
    return out


def _cli_flag_hint(fid: str, fmeta: dict) -> str:
    schema = fmeta.get("schema") or {}
    stype = schema.get("type") or ""
    if fid == "components":
        return "--component NAME"
    if fid == "labels":
        return "--label LABEL"
    if fid == "versions":
        return "--affects-version VERSION"
    if fid == "fixVersions":
        return "--fix-version VERSION"
    if fid == "priority":
        return "--priority NAME"
    if fid == "description":
        return "--description-file PATH"
    if fid == "assignee":
        return "--assignee USER"
    if stype == "option":
        return f'--field \'{fid}={{"value":"..."}}\''
    return f"--field {fid}=VALUE"


def validate_create_fields(
    issuetype_meta: dict,
    payload_fields: dict,
) -> tuple[list[str], list[str]]:
    """Validate required fields and allowedValues against ``issuetype_meta``.

    Returns ``(errors, warnings)``.
    """
    errors: list[str] = []
    warnings: list[str] = []
    fields_meta = issuetype_meta.get("fields") or {}

    if issuetype_meta.get("subtask") and not payload_fields.get("parent"):
        errors.append(
            "Missing required field 'parent' (Parent): pass --parent KEY."
        )

    for fid, fmeta in fields_meta.items():
        if not isinstance(fmeta, dict):
            continue
        if fid in _ALWAYS_POPULATED_FIELDS or fid == "parent":
            continue

        display_name = str(fmeta.get("name") or fid)
        schema = fmeta.get("schema") or {}
        stype = str(schema.get("type") or "unknown")
        has_value = fid in payload_fields and payload_fields[fid] not in (None, "", [])

        if fmeta.get("required") and not has_value:
            if fid == "assignee" and fmeta.get("hasDefaultValue"):
                warnings.append(
                    f"Note: 'assignee' ({display_name}) is marked required "
                    "(hasDefaultValue=True); Jira will apply the project default "
                    "if omitted, or pass --assignee USER."
                )
                continue
            if fmeta.get("defaultValue") is None:
                hint = _cli_flag_hint(fid, fmeta)
                allowed = _allowed_labels(fmeta.get("allowedValues") or [])
                sample = ""
                if allowed:
                    shown = ", ".join(repr(x) for x in allowed[:10])
                    more = f" (+{len(allowed) - 10} more)" if len(allowed) > 10 else ""
                    sample = f" Allowed: [{shown}]{more}."
                errors.append(
                    f"Missing required field {fid!r} ({display_name}, type={stype}): "
                    f"pass {hint}.{sample}"
                )
            continue

        allowed_raw = fmeta.get("allowedValues") or []
        if has_value and allowed_raw:
            allowed = _allowed_labels(allowed_raw)
            if not allowed:
                continue
            allowed_fold = {a.strip().casefold() for a in allowed}
            val = payload_fields[fid]
            if fid in ("components", "versions", "fixVersions") and isinstance(val, list):
                for item in val:
                    if isinstance(item, dict) and item.get("name"):
                        name = str(item["name"])
                        if name.strip().casefold() not in allowed_fold:
                            close = difflib.get_close_matches(name, allowed, n=3, cutoff=0.4)
                            hint = (
                                f" Close matches: {', '.join(repr(c) for c in close)}."
                                if close else ""
                            )
                            errors.append(
                                f"Invalid value {name!r} for {fid} ({display_name}).{hint}"
                            )
            elif fid == "priority" and isinstance(val, dict) and val.get("name"):
                pname = str(val["name"])
                if pname.strip().casefold() not in allowed_fold:
                    errors.append(
                        f"Invalid priority {pname!r}. Allowed: {', '.join(allowed)}"
                    )
            elif stype == "option" and isinstance(val, dict):
                opt_val = val.get("value")
                if isinstance(opt_val, str) and opt_val.strip().casefold() not in allowed_fold:
                    errors.append(
                        f"Invalid option {opt_val!r} for {fid} ({display_name}). "
                        f"Allowed: {', '.join(allowed[:10])}"
                    )

    return errors, warnings
