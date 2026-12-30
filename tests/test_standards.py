"""Enforce the standards in CONTRIBUTING.md that can be read from the source."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

PACKAGE = Path(__file__).parents[1] / "custom_components" / "bhyve"
MODULES = sorted(PACKAGE.rglob("*.py"))
FORBIDDEN = {
    r"\bClientSession\(": "get the web session from Home Assistant's helpers",
    r"\bhass\.data\[DOMAIN\]|\bhass\.data\.setdefault\(": "use entry.runtime_data",
    r"(?<!native_)(?<!suggested_)\bunit_of_measurement\s*[=(]": (
        "use native_unit_of_measurement"
    ),
}
# The client library, and the two places that hand it Home Assistant's web session
MAY_USE_NETWORK = {
    "__init__.py",
    "config_flow.py",
    "pybhyve/client.py",
    "pybhyve/websocket.py",
}
NETWORK = {
    "aiohttp",
    "aiohttp_client",
    "httpx",
    "httpx2",
    "httpx_client",
    "requests",
    "socket",
    "urllib",
    "websockets",
}


def _name(path: Path) -> str:
    """Return a module's path within the integration."""
    return path.relative_to(PACKAGE).as_posix()


def _imported(source: str) -> set[str]:
    """Return every part of every imported name, however the import is laid out."""
    names = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import | ast.ImportFrom):
            names += [alias.name for alias in node.names]
            names.append(getattr(node, "module", None) or "")
    return {part for name in names for part in name.split(".")}


@pytest.mark.parametrize("path", MODULES, ids=_name)
def test_uses_current_patterns(path: Path) -> None:
    """The integration uses Home Assistant's current patterns."""
    source = path.read_text("utf-8")
    found = [why for pattern, why in FORBIDDEN.items() if re.search(pattern, source)]
    assert found == []


@pytest.mark.parametrize(
    "path",
    [path for path in MODULES if _name(path) not in MAY_USE_NETWORK],
    ids=_name,
)
def test_only_the_clients_use_the_network(path: Path) -> None:
    """Entities and other modules go through the clients."""
    assert not NETWORK & _imported(path.read_text("utf-8"))
