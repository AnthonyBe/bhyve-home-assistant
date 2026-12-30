"""Users attach diagnostics and logs to public issues, so keep them private."""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.diagnostics import REDACTED

from custom_components.bhyve.const import CONF_CLIENT, DOMAIN
from custom_components.bhyve.diagnostics import async_get_config_entry_diagnostics
from custom_components.bhyve.pybhyve.client import BHyveClient
from custom_components.bhyve.pybhyve.redact import redact
from custom_components.bhyve.pybhyve.websocket import OrbitWebsocket

from .fake_orbit import SPRINKLER_ID, FakeOrbitCloud

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

# Invented values, under the keys Orbit sends for a real account
PRIVATE = {
    "address": {"line_1": "1 Private Street"},
    "zip_code": "PRIVATE-9999",
    "mac_address": "private00mac",
    "user_id": "private-user",
    "mesh_id": "private-mesh",
    "device_gateway_topic": "private-topic",
    "reference": "private-reference",
    "notes": "The private side gate code",
    "location_name": "Private laundry",
}


async def test_diagnostics_hide_personal_details(hass: HomeAssistant) -> None:
    """Private values are hidden and what's needed to find a fault stays."""
    cloud = FakeOrbitCloud()
    cloud.device(SPRINKLER_ID).update(PRIVATE)
    cloud.valid_tokens.add("token")
    client = BHyveClient("user", "pass", cloud)
    client._token = "token"
    entry = MagicMock(entry_id="entry")
    hass.data[DOMAIN] = {entry.entry_id: {CONF_CLIENT: client}}

    result = await async_get_config_entry_diagnostics(hass, entry)

    text = json.dumps(result)
    assert "private" not in text.lower()
    device = next(d for d in result["devices"] if d["id"] == SPRINKLER_ID)
    assert {device[key] for key in PRIVATE} == {REDACTED}
    assert device["status"]["run_mode"] == "auto"
    assert result["programs"][0]["device_id"] == SPRINKLER_ID


@pytest.mark.parametrize("level", [logging.INFO, logging.DEBUG])
def test_websocket_messages_are_logged_without_personal_details(
    caplog: pytest.LogCaptureFixture, level: int
) -> None:
    """Debug logs show the event, and other levels don't log it at all."""
    logger = "custom_components.bhyve.pybhyve.websocket"
    message = {
        "event": "program_changed",
        "devices": [dict(PRIVATE)],
        "program": {"id": "a", "watering_plan": [1, 2]},
    }
    with caplog.at_level(level, logger):
        OrbitWebsocket("token", MagicMock(), MagicMock(), "", AsyncMock())._log_message(
            message
        )

    assert ("program_changed" in caplog.text) is (level == logging.DEBUG)
    assert "private" not in caplog.text.lower()
    assert "[1, 2]" not in caplog.text
    assert message["program"]["watering_plan"] == [1, 2]


def test_redact_leaves_the_original_alone() -> None:
    """Entities use the same data, so only the copy is changed."""
    data = {"devices": [{"mac_address": "aa", "name": "Tap", "zip_code": None}]}

    assert redact(data) == {
        "devices": [{"mac_address": REDACTED, "name": "Tap", "zip_code": None}]
    }
    assert data["devices"][0]["mac_address"] == "aa"
