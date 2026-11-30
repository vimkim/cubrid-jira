"""The kanban-sync skill bundles the CUBRID PR approval checker; keep it identical to its source."""

import os
from pathlib import Path

import pytest

BUNDLED = Path(__file__).resolve().parents[1] / "skills/cubrid-jira-kanban-sync/scripts/cubrid-pr-approval-check"
SOURCE = Path(os.environ.get("MY_CUBRID_SKILLS_DIR", Path.home() / "gh/my-cubrid-skills")).expanduser() / (
    "cubrid-common/scripts/cubrid-pr-approval-check"
)


def test_bundled_checker_is_executable_and_dev2_scoped():
    assert os.access(BUNDLED, os.X_OK)
    text = BUNDLED.read_text(encoding="utf-8")
    assert 'REQUIRED_TEAM = "dev2"' in text and "--all-reviewers" in text


@pytest.mark.skipif(not SOURCE.is_file(), reason="my-cubrid-skills checkout not available")
def test_bundled_checker_matches_cubrid_common_source():
    assert BUNDLED.read_bytes() == SOURCE.read_bytes(), (
        f"{BUNDLED} differs from {SOURCE}; copy the cubrid-common checker into the skill"
    )
