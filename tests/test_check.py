"""Tests for the local check script."""

from __future__ import annotations

import sysconfig
from typing import TYPE_CHECKING

import pytest
from awesomeversion import AwesomeVersion

from scripts.check import CHECKS, VERSION, run

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def folders(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Path]:
    """Use empty folders in place of the ones where pip puts programs."""
    paths = {name: tmp_path / name for name in ("python", "user")}
    for path in paths.values():
        path.mkdir()
    monkeypatch.setattr(
        sysconfig,
        "get_path",
        lambda _, scheme=None: str(paths["user" if scheme else "python"]),
    )
    return paths


@pytest.mark.usefixtures("folders")
def test_missing_zizmor_fails_without_stopping() -> None:
    """An environment set up before zizmor was added still gets a summary."""
    passed, detail = run(CHECKS["Workflow security"])

    assert not passed
    assert "scripts/install" in detail


@pytest.mark.parametrize("name", ["python", "user"])
def test_zizmor_is_found(folders: dict[str, Path], name: str) -> None:
    """Pip uses the user's folder when it can't write to Python's."""
    program = folders[name] / "zizmor"
    program.write_text("#!/bin/sh\necho found\n", "utf-8")
    program.chmod(0o755)

    assert run(CHECKS["Workflow security"]) == (True, "found")


@pytest.mark.parametrize(
    ("installed", "version", "allowed"),
    [
        ("4.2.0-beta1", "4.2.0-beta2", True),
        ("4.2.0-beta1", "4.2.0b2", False),
        ("4.2.0-beta1", "4.2.0", True),
        ("4.2.0", "4.2.1b1", True),
        ("4.2.0", "4.3.0b1", True),
        ("4.3.0b9", "4.3.0b10", True),
        ("4.3.0b10", "4.3.0", True),
    ],
)
def test_allowed_versions_are_offered_as_updates(
    installed: str,
    version: str,
    allowed: bool,  # noqa: FBT001
) -> None:
    """Home Assistant only offers what it sees as newer."""
    assert bool(VERSION.fullmatch(version)) is allowed
    assert (AwesomeVersion(version) > installed) is allowed
