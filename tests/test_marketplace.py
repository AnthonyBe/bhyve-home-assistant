"""Checks for what the Marketplace needs, beyond the validators CI runs."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
INTEGRATION = ROOT / "custom_components" / "bhyve"
REPOSITORY = "https://github.com/AnthonyBe/bhyve-home-assistant"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def test_manifest_points_at_this_repository() -> None:
    """Help links and bug reports must reach whoever maintains this version."""
    manifest = json.loads((INTEGRATION / "manifest.json").read_text("utf-8"))

    assert manifest["documentation"] == REPOSITORY
    assert manifest["issue_tracker"] == f"{REPOSITORY}/issues"
    assert manifest["codeowners"] == ["@AnthonyBe"]


@pytest.mark.parametrize(("name", "size"), [("icon.png", 256), ("icon@2x.png", 512)])
def test_brand_icon(name: str, size: int) -> None:
    """The Marketplace needs an icon, in the sizes Home Assistant shows."""
    data = (INTEGRATION / "brand" / name).read_bytes()

    assert data.startswith(PNG_SIGNATURE)
    width, height = (int.from_bytes(data[at : at + 4]) for at in (16, 20))
    assert (width, height) == (size, size)


def test_readme_installs_this_repository() -> None:
    """The button and the link must not install another version."""
    readme = (ROOT / "README.md").read_text("utf-8")
    minimum = json.loads((ROOT / "hacs.json").read_text("utf-8"))["homeassistant"]

    assert "owner=AnthonyBe&repository=bhyve-home-assistant" in readme
    assert f"enter `{REPOSITORY}`" in readme
    assert f"You need Home Assistant {minimum.removesuffix('.0')} or newer." in readme
