"""The Marketplace must not offer the integration to untested versions."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
REQUIREMENTS = (ROOT / "requirements.txt").read_text("utf-8")


def test_minimum_version_is_the_one_tested() -> None:
    """The oldest version offered is the one the pinned test job runs."""
    minimum = json.loads((ROOT / "hacs.json").read_text("utf-8"))["homeassistant"]

    pins = re.findall(r"^(?:pytest-)?homeassistant==(\S+)$", REQUIREMENTS, re.MULTILINE)
    assert pins == [minimum] * 2


def test_dependabot_can_read_the_requirements() -> None:
    """Dependabot stops at a file it has to fetch from a web address."""
    assert "://" not in REQUIREMENTS
