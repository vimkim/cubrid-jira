"""Pure surgical-edit, unified-diff, and post-write verification helpers.

Layering rule
-------------
PURE module — no ``urllib``, no ``subprocess``.
"""

from __future__ import annotations

import difflib
import hashlib
import json
from pathlib import Path


class PatchError(ValueError):
    """Raised when a patch file or replacement spec cannot be safely applied."""


def sha256_text(text: str) -> str:
    """Return the hex SHA-256 digest of UTF-8 encoded ``text``."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_patch_specs(path: Path) -> list[tuple[str, str]]:
    """Load a JSON array of ``{"old": str, "new": str}`` replacement objects."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as e:
        raise PatchError(f"cannot read patch file {path}: {e}") from e

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise PatchError(f"invalid JSON in patch file {path}: {e.msg}") from e

    if not isinstance(data, list) or not data:
        raise PatchError(
            f"patch file {path} must be a non-empty JSON array of "
            '{"old": "...", "new": "..."} objects'
        )

    specs: list[tuple[str, str]] = []
    for idx, item in enumerate(data):
        if not isinstance(item, dict):
            raise PatchError(f"{path}[{idx}]: expected object, got {type(item).__name__}")
        old = item.get("old")
        new = item.get("new")
        if not isinstance(old, str) or not isinstance(new, str):
            raise PatchError(
                f"{path}[{idx}]: both 'old' and 'new' must be strings"
            )
        if not old:
            raise PatchError(f"{path}[{idx}]: 'old' must not be empty")
        specs.append((old, new))
    return specs


def apply_replacements(text: str, specs: list[tuple[str, str]]) -> str:
    """Apply ``(old, new)`` replacements sequentially with strict uniqueness.

    Every ``old`` string must occur **exactly once** in the current body at the
    moment it is applied; 0 matches or >= 2 matches abort with :class:`PatchError`.
    """
    if not specs:
        raise PatchError("at least one replacement spec is required")

    current = text
    for idx, (old, new) in enumerate(specs):
        if not old:
            raise PatchError(f"replacement #{idx + 1}: 'old' must not be empty")
        count = current.count(old)
        if count == 0:
            preview = old if len(old) <= 80 else old[:77] + "..."
            raise PatchError(
                f"replacement #{idx + 1}: old snippet not found in description: {preview!r}"
            )
        if count > 1:
            preview = old if len(old) <= 80 else old[:77] + "..."
            raise PatchError(
                f"replacement #{idx + 1}: ambiguous match ({count} occurrences) "
                f"for snippet: {preview!r}"
            )
        current = current.replace(old, new, 1)
    return current


def unified_diff_text(before: str, after: str, *, label: str = "description") -> str:
    """Return a unified diff between ``before`` and ``after``."""
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"{label} (before)",
            tofile=f"{label} (after)",
        )
    )


def verify_body_match(
    expected: str,
    actual: str,
    *,
    strict_crlf: bool = False,
) -> str:
    """Compare stored Jira body ``actual`` against intended ``expected``.

    Returns one of ``"exact"``, ``"crlf_normalized"``, or ``"mismatch"``.
    """
    if actual == expected:
        return "exact"
    if actual.replace("\r\n", "\n") == expected.replace("\r\n", "\n"):
        return "mismatch" if strict_crlf else "crlf_normalized"
    return "mismatch"
