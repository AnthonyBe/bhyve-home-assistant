"""The Marketplace must not offer the integration to untested versions."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent


def test_minimum_version_is_the_one_tested() -> None:
    """The oldest version offered is the one the pinned test job runs."""
    minimum = json.loads((ROOT / "hacs.json").read_text("utf-8"))["homeassistant"]
    requirements = (ROOT / "requirements.txt").read_text("utf-8")

    pins = re.findall(
        r"^(?:-c \S+/core/|homeassistant==|pytest-homeassistant==)([^/\s]+)",
        requirements,
        re.MULTILINE,
    )
    assert pins == [minimum] * 3
