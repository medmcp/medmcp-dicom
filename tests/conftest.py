"""Shared fixtures."""

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Each test's ``tmp_path`` is the workspace, so places do not depend on the host."""
    monkeypatch.setenv("MEDMCP_WORKSPACE", str(tmp_path))
    return tmp_path
