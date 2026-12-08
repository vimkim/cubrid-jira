"""User-configured per-project defaults from ~/.config/cubrid-jira/defaults.toml.

Layering rule
-------------
PURE module — no ``urllib``, no ``subprocess``.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

DEFAULT_DEFAULTS_PATH = Path.home() / ".config" / "cubrid-jira" / "defaults.toml"
ALLOWED_CREATE_KEYS = frozenset({
    "components",
    "labels",
    "assignee",
    "priority",
    "affects_versions",
    "fields",
})


class DefaultsError(ValueError):
    """Raised when defaults.toml cannot be parsed or violates the schema."""


def resolve_defaults_path() -> Path:
    """Return the active defaults.toml path ($CUBRID_JIRA_DEFAULTS or XDG default)."""
    override = os.environ.get("CUBRID_JIRA_DEFAULTS")
    if override is not None and override.strip():
        return Path(override)
    return DEFAULT_DEFAULTS_PATH


def _validate_str_list(value: object, *, key: str, path: Path) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise DefaultsError(
            f"{path}: {key!r} must be an array of strings"
        )
    return list(value)


def load_create_defaults(
    profile_name: str,
    project: str,
    *,
    path: Path | None = None,
) -> dict[str, object]:
    """Load ``[profiles.<profile>.projects.<PROJECT>.create]`` from defaults.toml.

    Returns an empty dict when the file or matching section does not exist.
    """
    cfg_path = path if path is not None else resolve_defaults_path()
    if not cfg_path.exists():
        return {}
    try:
        raw_bytes = cfg_path.read_bytes()
        data = tomllib.loads(raw_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise DefaultsError(f"Failed to read {cfg_path}: {e}") from e

    profiles = data.get("profiles")
    if profiles is None:
        return {}
    if not isinstance(profiles, dict):
        raise DefaultsError(f"{cfg_path}: [profiles] must be a table")

    prof_section = profiles.get(profile_name)
    if prof_section is None:
        return {}
    if not isinstance(prof_section, dict):
        raise DefaultsError(f"{cfg_path}: [profiles.{profile_name}] must be a table")

    projects = prof_section.get("projects")
    if projects is None:
        return {}
    if not isinstance(projects, dict):
        raise DefaultsError(
            f"{cfg_path}: [profiles.{profile_name}.projects] must be a table"
        )

    wanted = project.strip().upper()
    proj_section = None
    for k, v in projects.items():
        if isinstance(k, str) and k.strip().upper() == wanted:
            proj_section = v
            break
    if proj_section is None:
        return {}
    if not isinstance(proj_section, dict):
        raise DefaultsError(
            f"{cfg_path}: [profiles.{profile_name}.projects.{wanted}] must be a table"
        )

    create_cfg = proj_section.get("create")
    if create_cfg is None:
        return {}
    if not isinstance(create_cfg, dict):
        raise DefaultsError(
            f"{cfg_path}: [profiles.{profile_name}.projects.{wanted}.create] must be a table"
        )

    unknown = sorted(set(create_cfg.keys()) - ALLOWED_CREATE_KEYS)
    if unknown:
        raise DefaultsError(
            f"{cfg_path}: unknown create default key(s) {unknown}; "
            f"allowed: {sorted(ALLOWED_CREATE_KEYS)}"
        )

    cleaned: dict[str, object] = {}
    for list_key in ("components", "labels", "affects_versions"):
        if list_key in create_cfg:
            cleaned[list_key] = _validate_str_list(
                create_cfg[list_key], key=list_key, path=cfg_path
            )
    for str_key in ("assignee", "priority"):
        if str_key in create_cfg:
            val = create_cfg[str_key]
            if not isinstance(val, str):
                raise DefaultsError(f"{cfg_path}: {str_key!r} must be a string")
            cleaned[str_key] = val
    if "fields" in create_cfg:
        fval = create_cfg["fields"]
        if not isinstance(fval, dict):
            raise DefaultsError(f"{cfg_path}: 'fields' must be a table")
        cleaned["fields"] = dict(fval)

    return cleaned


def merge_create_defaults(
    defaults: dict[str, object],
    *,
    components: list[str] | None,
    labels: list[str] | None,
    assignee: str | None,
    priority: str | None,
    affects_versions: list[str] | None,
    custom_fields: dict[str, object],
) -> tuple[dict[str, object], list[str]]:
    """Merge defaults.toml values under explicit CLI flags (CLI always wins).

    Returns ``(merged_dict, defaults_applied)`` where ``defaults_applied`` lists
    human-readable ``key=value`` strings for every field populated from defaults.
    """
    applied: list[str] = []

    merged_components = components
    if merged_components is None and "components" in defaults:
        merged_components = list(defaults["components"])  # type: ignore[arg-type]
        applied.append(f"components={merged_components!r}")

    merged_labels = labels
    if merged_labels is None and "labels" in defaults:
        merged_labels = list(defaults["labels"])  # type: ignore[arg-type]
        applied.append(f"labels={merged_labels!r}")

    merged_assignee = assignee
    if merged_assignee is None and "assignee" in defaults:
        merged_assignee = str(defaults["assignee"])
        applied.append(f"assignee={merged_assignee!r}")

    merged_priority = priority
    if merged_priority is None and "priority" in defaults:
        merged_priority = str(defaults["priority"])
        applied.append(f"priority={merged_priority!r}")

    merged_affects = affects_versions
    if merged_affects is None and "affects_versions" in defaults:
        merged_affects = list(defaults["affects_versions"])  # type: ignore[arg-type]
        applied.append(f"affects_versions={merged_affects!r}")

    merged_custom = dict(custom_fields)
    default_fields = defaults.get("fields")
    if isinstance(default_fields, dict):
        for k, v in default_fields.items():
            if k not in merged_custom:
                merged_custom[k] = v
                applied.append(f"fields.{k}={v!r}")

    return (
        {
            "components": merged_components,
            "labels": merged_labels,
            "assignee": merged_assignee,
            "priority": merged_priority,
            "affects_versions": merged_affects,
            "custom_fields": merged_custom,
        },
        applied,
    )
