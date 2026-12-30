"""
End-to-end tests against a fake Orbit cloud.

These boot the real integration in Home Assistant, with the real client,
websocket transport, coordinator and entities, and only the network replaced
by FakeOrbitCloud. They cover what the unit tests cannot: login through
setup and the config flow, session expiry and re-login, websocket events
reaching entities, and service calls failing with a readable error.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.bhyve.const import CONF_DEVICES, DOMAIN

from .fake_orbit import (
    PASSWORD,
    PROGRAM_ID,
    SPRINKLER_ID,
    SPRINKLER_MAC,
    USERNAME,
    FakeOrbitCloud,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from freezegun.api import FrozenDateTimeFactory
    from homeassistant.core import HomeAssistant

FRONT_YARD_VALVE = f"{SPRINKLER_MAC}:{SPRINKLER_ID}:1:valve"
RAIN_DELAY_SWITCH = f"{SPRINKLER_MAC}:{SPRINKLER_ID}:rain_delay"
PROGRAM_SWITCH = f"bhyve:program:{PROGRAM_ID}"
# Home Assistant can run a poll up to a second early
EARLY_POLL = timedelta(minutes=5) - timedelta(milliseconds=400)
LANDSCAPE = {
    "id": "landscape-1",
    "device_id": SPRINKLER_ID,
    "station": 1,
    "replenishment_point": 1.0,
    "field_capacity_depth": 2.0,
    "image_url": "https://example.com/private-garden.jpg",
}


@pytest.fixture
def cloud() -> FakeOrbitCloud:
    """Return a fresh fake Orbit cloud."""
    return FakeOrbitCloud()


@pytest.fixture(autouse=True)
async def connect_to_cloud(
    hass: HomeAssistant,
    cloud: FakeOrbitCloud,
    enable_custom_integrations: None,  # noqa: ARG001
) -> AsyncIterator[None]:
    """Route the integration's HTTP session to the fake cloud."""
    with (
        patch("custom_components.bhyve.async_get_clientsession", return_value=cloud),
        patch(
            "custom_components.bhyve.config_flow.async_get_clientsession",
            return_value=cloud,
        ),
    ):
        yield
        for entry in hass.config_entries.async_entries(DOMAIN):
            await hass.config_entries.async_unload(entry.entry_id)
        await settle(hass)


async def settle(hass: HomeAssistant) -> None:
    """
    Let HA jobs and the websocket's own task process pending messages.

    Coordinator polls run as background tasks, which async_block_till_done
    only waits for when asked to.
    """
    for _ in range(3):
        await hass.async_block_till_done(wait_background_tasks=True)
        await asyncio.sleep(0)


async def advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, delta: timedelta
) -> None:
    """Move the clock forward and run whatever timers came due."""
    freezer.tick(delta)
    async_fire_time_changed(hass)
    await settle(hass)


async def set_soil_moisture(hass: HomeAssistant, percentage: int) -> None:
    """Set the front yard's soil moisture with the integration's action."""
    entity_id = er.async_get(hass).async_get_entity_id(
        "valve", DOMAIN, FRONT_YARD_VALVE
    )
    await hass.services.async_call(
        DOMAIN,
        "set_smart_watering_soil_moisture",
        {"entity_id": entity_id, "percentage": percentage},
        blocking=True,
    )


async def setup_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Set up a config entry for the sprinkler."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=USERNAME,
        data={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        options={CONF_DEVICES: [SPRINKLER_ID]},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await settle(hass)
    return entry


def entity_id(hass: HomeAssistant, platform: str, unique_id: str) -> str:
    """Look up an entity id by unique id."""
    found = er.async_get(hass).async_get_entity_id(platform, DOMAIN, unique_id)
    assert found is not None, f"no {platform} entity with unique id {unique_id}"
    return found


# Login (#474)


@pytest.mark.parametrize("token_field", ["orbit_session_token", "orbit_api_key"])
async def test_setup_logs_in_with_either_token_field(
    hass: HomeAssistant, cloud: FakeOrbitCloud, token_field: str
) -> None:
    """Setup works with the renamed login field and the old one."""
    cloud.token_field = token_field

    entry = await setup_entry(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(entity_id(hass, "valve", FRONT_YARD_VALVE)).state == (
        "closed"
    )
    authed = [r for r in cloud.requests if r.path != "/v1/session"]
    assert authed
    assert {r.token for r in authed} == {"token-1"}
    assert cloud.socket.sent[0] == {
        "event": "app_connection",
        "orbit_session_token": "token-1",
    }


async def test_config_flow_creates_entry_with_renamed_token_field(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """Regression for #474: the config flow failed with cannot_connect."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "device"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICES: [SPRINKLER_ID]}
    )
    await settle(hass)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
    assert cloud.logins >= 1


async def test_config_flow_rejects_wrong_password(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """Wrong credentials are reported as invalid_auth, not cannot_connect."""
    cloud.password = "something-else"

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


# Session expiry


async def test_options_flow_keeps_the_live_session(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """Opening the options lists devices without logging in again."""
    entry = await setup_entry(hass)
    assert cloud.logins == 1

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert cloud.logins == 1


async def test_expired_session_logs_in_again_without_reauth(
    hass: HomeAssistant, cloud: FakeOrbitCloud, freezer: FrozenDateTimeFactory
) -> None:
    """An expired session is renewed silently and the poll still lands."""
    entry = await setup_entry(hass)
    rain_delay = entity_id(hass, "switch", RAIN_DELAY_SWITCH)
    assert hass.states.get(rain_delay).state == "off"

    cloud.expire_sessions()
    cloud.device(SPRINKLER_ID)["status"]["rain_delay"] = 24
    await advance(hass, freezer, timedelta(minutes=6))

    assert cloud.logins == 2
    assert entry.state is ConfigEntryState.LOADED
    assert not any(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
    assert hass.states.get(rain_delay).state == "on"


async def test_changed_password_still_starts_reauth(
    hass: HomeAssistant, cloud: FakeOrbitCloud, freezer: FrozenDateTimeFactory
) -> None:
    """When the stored password stops working, the user is asked again."""
    entry = await setup_entry(hass)

    cloud.expire_sessions()
    cloud.password = "changed-in-the-app"
    await advance(hass, freezer, timedelta(minutes=6))

    assert len(list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))) == 1


async def test_websocket_reconnects_with_renewed_token(
    hass: HomeAssistant, cloud: FakeOrbitCloud, freezer: FrozenDateTimeFactory
) -> None:
    """After a re-login, the next websocket connection uses the new token."""
    await setup_entry(hass)
    cloud.expire_sessions()
    await advance(hass, freezer, timedelta(minutes=6))
    assert cloud.logins == 2

    cloud.socket.drop()
    await settle(hass)
    await advance(hass, freezer, timedelta(seconds=6))

    assert len(cloud.sockets) == 2
    assert cloud.socket.sent[0] == {
        "event": "app_connection",
        "orbit_session_token": "token-2",
    }


# Websocket events and polling


async def test_websocket_event_updates_valve(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """A watering event pushed by the cloud opens the valve entity."""
    await setup_entry(hass)
    valve = entity_id(hass, "valve", FRONT_YARD_VALVE)

    cloud.socket.push(
        {
            "event": "watering_in_progress_notification",
            "device_id": SPRINKLER_ID,
            "current_station": 1,
            "program": "manual",
            "run_time": 5,
            "started_watering_station_at": "2026-10-11T06:00:00.000Z",
        }
    )
    await settle(hass)
    assert hass.states.get(valve).state == "open"

    cloud.socket.push({"event": "watering_complete", "device_id": SPRINKLER_ID})
    await settle(hass)
    assert hass.states.get(valve).state == "closed"


async def test_frequent_events_do_not_stop_polling(
    hass: HomeAssistant, cloud: FakeOrbitCloud, freezer: FrozenDateTimeFactory
) -> None:
    """Events every minute must not keep pushing the 5-minute poll back."""
    await setup_entry(hass)
    polls_at_setup = cloud.count("get", "/v1/devices")

    for _ in range(7):
        cloud.socket.push(
            {"event": "battery_status", "device_id": SPRINKLER_ID, "battery": {}}
        )
        await settle(hass)
        await advance(hass, freezer, timedelta(minutes=1))

    assert cloud.count("get", "/v1/devices") > polls_at_setup


# Commands


async def test_open_valve_sends_command(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """Opening a valve sends a manual watering command for its station."""
    await setup_entry(hass)
    valve = entity_id(hass, "valve", FRONT_YARD_VALVE)

    await hass.services.async_call(
        "valve", "open_valve", {"entity_id": valve}, blocking=True
    )

    [command] = cloud.socket.commands()
    assert command["event"] == "change_mode"
    assert command["mode"] == "manual"
    assert command["device_id"] == SPRINKLER_ID
    assert command["stations"] == [{"station": 1, "run_time": 5}]
    assert hass.states.get(valve).state == "open"


async def test_program_switch_updates_program_over_rest(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """Turning a program off PUTs it with the current session token."""
    await setup_entry(hass)
    program = entity_id(hass, "switch", PROGRAM_SWITCH)

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": program}, blocking=True
    )

    [put] = [r for r in cloud.requests if r.method == "put"]
    assert put.path == f"/v1/sprinkler_timer_programs/{PROGRAM_ID}"
    assert put.token == "token-1"
    assert put.body["sprinkler_timer_program"]["enabled"] is False


async def test_command_while_disconnected_shows_reason(
    hass: HomeAssistant, cloud: FakeOrbitCloud, freezer: FrozenDateTimeFactory
) -> None:
    """A command that cannot be sent fails visibly and recovers on reconnect."""
    await setup_entry(hass)
    valve = entity_id(hass, "valve", FRONT_YARD_VALVE)
    rain_delay = entity_id(hass, "switch", RAIN_DELAY_SWITCH)

    cloud.websocket_down = True
    cloud.socket.drop()
    await settle(hass)

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            "valve", "open_valve", {"entity_id": valve}, blocking=True
        )
    assert str(err.value).startswith("Could not send the command to Garden Timer")
    assert hass.states.get(valve).state == "closed"

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": rain_delay}, blocking=True
        )

    cloud.websocket_down = False
    await advance(hass, freezer, timedelta(minutes=1))
    assert not cloud.socket.closed

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": rain_delay}, blocking=True
    )
    assert cloud.socket.commands() == [
        {"event": "rain_delay", "device_id": SPRINKLER_ID, "delay": 24}
    ]


async def test_service_failure_does_not_skip_other_entities(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """One entity failing a bhyve service still sends it to the rest."""
    await setup_entry(hass)
    valve = entity_id(hass, "valve", FRONT_YARD_VALVE)
    rain_delay = entity_id(hass, "switch", RAIN_DELAY_SWITCH)
    valve_entity = hass.data["valve"].get_entity(valve)

    with (
        patch.object(
            valve_entity,
            "enable_rain_delay",
            side_effect=HomeAssistantError("valve failed"),
        ),
        pytest.raises(HomeAssistantError, match="valve failed"),
    ):
        await hass.services.async_call(
            DOMAIN,
            "enable_rain_delay",
            {"entity_id": [valve, rain_delay], "hours": 24},
            blocking=True,
        )

    assert cloud.socket.commands() == [
        {"event": "rain_delay", "device_id": SPRINKLER_ID, "delay": 24}
    ]


# Lifecycle


async def test_unload_closes_websocket_for_good(
    hass: HomeAssistant, cloud: FakeOrbitCloud, freezer: FrozenDateTimeFactory
) -> None:
    """Unloading closes the websocket and does not reconnect it."""
    entry = await setup_entry(hass)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await settle(hass)
    await advance(hass, freezer, timedelta(minutes=10))

    assert cloud.socket.closed
    assert len(cloud.sockets) == 1


async def test_setup_retries_once_the_internet_is_back(
    hass: HomeAssistant, cloud: FakeOrbitCloud, freezer: FrozenDateTimeFactory
) -> None:
    """Home Assistant starting without internet must not leave B-hyve failed."""
    cloud.offline = True
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=USERNAME,
        data={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        options={CONF_DEVICES: [SPRINKLER_ID]},
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await settle(hass)
    assert entry.state is ConfigEntryState.SETUP_RETRY

    cloud.offline = False
    await advance(hass, freezer, timedelta(minutes=2))
    assert entry.state is ConfigEntryState.LOADED


async def test_config_flow_reports_a_failed_device_list(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """A login that works, but no device list, can be tried again."""
    cloud.failures = {"/v1/devices": 500}
    user_input = {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}, data=user_input
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}

    cloud.failures = {}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["step_id"] == "device"


async def test_unload_while_the_websocket_is_connecting(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """A connection that opens after the unload is closed, not left running."""
    cloud.websocket_ready.clear()
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=USERNAME,
        data={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        options={CONF_DEVICES: [SPRINKLER_ID]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    for _ in range(3):
        await asyncio.sleep(0)
    assert cloud.sockets == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    cloud.websocket_ready.set()
    for _ in range(5):
        await asyncio.sleep(0)

    assert [socket.closed for socket in cloud.sockets] == [True]
    assert cloud.socket.sent == []


async def test_a_malformed_message_keeps_the_connection(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """Events after a message that can't be read still arrive."""
    await setup_entry(hass)

    for text in ("not json", "[]", "null"):
        cloud.socket.push_text(text)
    cloud.socket.push({"event": "rain_delay", "device_id": SPRINKLER_ID, "delay": 24})
    await settle(hass)

    assert len(cloud.sockets) == 1
    assert not cloud.socket.closed
    entity_id = er.async_get(hass).async_get_entity_id(
        "switch", DOMAIN, RAIN_DELAY_SWITCH
    )
    assert hass.states.get(entity_id).state == "on"


async def test_unload_logs_no_warnings(
    hass: HomeAssistant, cloud: FakeOrbitCloud, caplog: pytest.LogCaptureFixture
) -> None:
    """Stopping on purpose, as at every shutdown, isn't a problem to report."""
    entry = await setup_entry(hass)
    caplog.clear()
    # Ends the wait for a message while the websocket is already stopped
    cloud.socket.push({"event": "ping"})
    assert await hass.config_entries.async_unload(entry.entry_id)
    await settle(hass)

    assert [r.getMessage() for r in caplog.records if r.levelname == "WARNING"] == []


def own_log(caplog: pytest.LogCaptureFixture) -> str:
    """Return what the integration logged, without Home Assistant's own messages."""
    return "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("custom_components.bhyve")
    )


async def test_logs_hide_the_account_and_address(
    hass: HomeAssistant, cloud: FakeOrbitCloud, caplog: pytest.LogCaptureFixture
) -> None:
    """Neither the options nor a failed login log who or where the user is."""
    cloud.device(SPRINKLER_ID)["address"] = {"line_1": "1 Private Street"}
    entry = await setup_entry(hass)

    with caplog.at_level(logging.DEBUG, "custom_components.bhyve"):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "init"

        cloud.password = "changed"
        await hass.config_entries.async_reload(entry.entry_id)
        await settle(hass)

    assert "Orbit rejected the login" in own_log(caplog)
    assert "Private Street" not in own_log(caplog)
    assert USERNAME not in own_log(caplog)


async def test_soil_moisture_log_hides_the_picture(
    hass: HomeAssistant, cloud: FakeOrbitCloud, caplog: pytest.LogCaptureFixture
) -> None:
    """A landscape's picture can be a photo of the user's garden."""
    cloud.device(SPRINKLER_ID)["zones"][0]["smart_watering_enabled"] = True
    cloud.landscapes[SPRINKLER_ID] = [dict(LANDSCAPE)]
    await setup_entry(hass)

    with caplog.at_level(logging.DEBUG, "custom_components.bhyve"):
        await set_soil_moisture(hass, 50)

    assert "Landscape data" in own_log(caplog)
    assert LANDSCAPE["image_url"] not in own_log(caplog)
    assert cloud.landscape_updates() == [1.5]


async def test_every_poll_reaches_orbit(
    hass: HomeAssistant, cloud: FakeOrbitCloud, freezer: FrozenDateTimeFactory
) -> None:
    """A poll that comes just under 5 minutes after the last still fetches."""
    entry = await setup_entry(hass)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    before = cloud.count("get", "/v1/devices")

    for _ in range(3):
        freezer.tick(EARLY_POLL)
        await coordinator.async_refresh()

    assert cloud.count("get", "/v1/devices") == before + 3


async def test_landscapes_are_fetched_hourly(
    hass: HomeAssistant, cloud: FakeOrbitCloud, freezer: FrozenDateTimeFactory
) -> None:
    """Settings that rarely change don't cost a request at every poll."""
    path = f"/v1/landscape_descriptions/{SPRINKLER_ID}"
    entry = await setup_entry(hass)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    fetched = []

    for _ in range(12):
        before = cloud.count("get", path)
        freezer.tick(EARLY_POLL)
        await coordinator.async_refresh()
        fetched.append(cloud.count("get", path) - before)

    assert fetched == [0] * 11 + [1]


async def test_soil_moisture_uses_the_current_settings(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """The level sent is worked out from the settings as they are now."""
    cloud.device(SPRINKLER_ID)["zones"][0]["smart_watering_enabled"] = True
    cloud.landscapes[SPRINKLER_ID] = [dict(LANDSCAPE)]
    await setup_entry(hass)

    cloud.landscapes[SPRINKLER_ID][0].update(
        replenishment_point=3.0, field_capacity_depth=5.0
    )
    await set_soil_moisture(hass, 100)

    assert cloud.landscape_updates() == [5.0]
