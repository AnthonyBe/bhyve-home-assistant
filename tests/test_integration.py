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
from contextlib import AbstractContextManager, contextmanager, nullcontext
from copy import deepcopy
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.bhyve.const import CONF_DEVICES, DOMAIN
from custom_components.bhyve.pybhyve import websocket
from custom_components.bhyve.pybhyve.client import BHyveClient

from .fake_orbit import (
    PASSWORD,
    PROGRAM_ID,
    SPRINKLER_ID,
    SPRINKLER_MAC,
    USERNAME,
    FakeOrbitCloud,
    default_programs,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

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

    async def call(domain: str, service: str, entity: str) -> None:
        """Call an action, and let its time to send the command run out."""
        action = hass.async_create_task(
            hass.services.async_call(
                domain, service, {"entity_id": entity}, blocking=True
            )
        )
        await asyncio.sleep(0)
        freezer.tick(timedelta(seconds=websocket.SEND_TIMEOUT + 1))
        await action

    with pytest.raises(HomeAssistantError) as err:
        await call("valve", "open_valve", valve)
    assert str(err.value).startswith("Could not send the command to Garden Timer")
    assert hass.states.get(valve).state == "closed"

    with pytest.raises(HomeAssistantError):
        await call("switch", "turn_on", rain_delay)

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
    coordinator = entry.runtime_data.coordinator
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
    coordinator = entry.runtime_data.coordinator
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


SMART_SWITCH = f"{SPRINKLER_MAC}:{SPRINKLER_ID}:{{}}:smart_watering"
NEXT_WATERING = f"{SPRINKLER_MAC}:{SPRINKLER_ID}:next_watering"
SMART_PROGRAM = {
    "id": "program-e",
    "device_id": SPRINKLER_ID,
    "name": "Smart Watering",
    "program": "e",
    "enabled": True,
    "is_smart_program": True,
    "run_times": [{"station": 1, "run_time": 22}],
}


def water_smartly(cloud: FakeOrbitCloud) -> dict[str, Any]:
    """Make smart watering the timer's only schedule, and return the timer."""
    device = cloud.device(SPRINKLER_ID)
    device["water_sense_mode"] = "auto"
    device["zones"][0]["smart_watering_enabled"] = True
    device["status"]["next_start_time"] = "2026-06-04T10:30:00.000Z"
    device["status"]["next_start_programs"] = []
    cloud.programs = [dict(SMART_PROGRAM)]
    return device


def program_event(phase: str) -> dict[str, Any]:
    """Return the event Orbit sends when the app turns smart watering on or off."""
    return {
        "event": "program_changed",
        "lifecycle_phase": phase,
        "device_id": SPRINKLER_ID,
        "program_id": SMART_PROGRAM["id"],
        "program": SMART_PROGRAM,
    }


@pytest.mark.freeze_time("2026-06-02T00:00:00+00:00")
async def test_smart_watering_changed_in_the_app(
    hass: HomeAssistant, cloud: FakeOrbitCloud, freezer: FrozenDateTimeFactory
) -> None:
    """
    Home Assistant follows a zone's smart watering when the app changes it.

    As seen live: turned off in the app, Orbit deletes the smart program and sets
    the zone to off, but keeps the device's setting and its next watering time.
    """
    device = water_smartly(cloud)
    await setup_entry(hass)
    switch = entity_id(hass, "switch", SMART_SWITCH.format(1))
    sensor = entity_id(hass, "sensor", NEXT_WATERING)
    assert hass.states.get(switch).state == "on"
    assert hass.states.get(sensor).state == "2026-06-04T10:30:00+00:00"

    device["zones"][0]["smart_watering_enabled"] = False
    cloud.programs = []
    cloud.socket.push(program_event("destroy"))
    await settle(hass)
    assert hass.states.get(switch).state == "off"
    assert hass.states.get(sensor).state == "unknown"

    # The polls used to turn the switch back on, and bring the old time back
    for _ in range(2):
        await advance(hass, freezer, timedelta(minutes=5))
        assert hass.states.get(switch).state == "off"
        assert hass.states.get(sensor).state == "unknown"

    # On again, with a new time that only a poll brings
    water_smartly(cloud)["status"]["next_start_time"] = "2026-06-05T10:30:00.000Z"
    cloud.socket.push(program_event("create"))
    await settle(hass)
    assert hass.states.get(switch).state == "on"
    assert hass.states.get(sensor).state == "unknown"
    other_zone = entity_id(hass, "switch", SMART_SWITCH.format(2))
    assert hass.states.get(other_zone).state == "off"

    await advance(hass, freezer, timedelta(minutes=5))
    assert hass.states.get(switch).state == "on"
    assert hass.states.get(sensor).state == "2026-06-05T10:30:00+00:00"


async def test_smart_watering_is_shown_for_each_zone(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """A zone without smart watering is off, whatever the device's setting."""
    water_smartly(cloud)
    await setup_entry(hass)

    states = [
        hass.states.get(entity_id(hass, "switch", SMART_SWITCH.format(zone))).state
        for zone in (1, 2)
    ]

    assert states == ["on", "off"]


async def test_smart_watering_turned_off_in_home_assistant(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """The switch shows the change straight away, as no event brings it."""
    water_smartly(cloud)
    await setup_entry(hass)
    switch = entity_id(hass, "switch", SMART_SWITCH.format(1))

    for service, state in (("turn_off", "off"), ("turn_on", "on")):
        await hass.services.async_call(
            "switch", service, {"entity_id": switch}, blocking=True
        )
        assert hass.states.get(switch).state == state


def sent_settings(cloud: FakeOrbitCloud) -> list[str]:
    """Return the timer's smart watering settings sent so far."""
    return [
        request.body["device"]["water_sense_mode"]
        for request in cloud.requests
        if request.method == "put"
    ]


@pytest.mark.parametrize("timer", ["auto", "off"])
async def test_smart_watering_turned_on_for_a_zone_off_in_the_app(
    hass: HomeAssistant, cloud: FakeOrbitCloud, timer: str
) -> None:
    """
    Say where to turn it on, as the timer's setting doesn't change the zone's.

    As seen live, where the switch went back to off without saying why.
    """
    device = water_smartly(cloud)
    device["water_sense_mode"] = timer
    device["zones"][0]["smart_watering_enabled"] = False
    await setup_entry(hass)
    switch = entity_id(hass, "switch", SMART_SWITCH.format(1))

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": switch}, blocking=True
        )

    assert err.value.translation_key == "smart_watering_off_in_app"
    assert err.value.translation_placeholders == {"zone": "Front Yard"}
    assert sent_settings(cloud) == ["auto"]
    assert hass.states.get(switch).state == "off"


async def turn_off_smart_watering(hass: HomeAssistant, cloud: FakeOrbitCloud) -> None:
    """
    Turn off a timer with two smart zones from Home Assistant.

    As seen live: Orbit then deletes the smart program, as it does when the zones
    are turned off in the app, but keeps the zones' settings.
    """
    device = water_smartly(cloud)
    device["zones"][1]["smart_watering_enabled"] = True
    await setup_entry(hass)

    await smart_switch(hass, "turn_off")
    device["water_sense_mode"] = "off"
    cloud.socket.push(program_event("destroy"))
    await settle(hass)
    assert smart_states(hass) == ["off", "off"]


async def smart_switch(hass: HomeAssistant, service: str) -> None:
    """Turn the first zone's smart watering switch on or off."""
    switch = entity_id(hass, "switch", SMART_SWITCH.format(1))
    await hass.services.async_call(
        "switch", service, {"entity_id": switch}, blocking=True
    )


def smart_states(hass: HomeAssistant) -> list[str]:
    """Return the states of both zones' smart watering switches."""
    return [
        hass.states.get(entity_id(hass, "switch", SMART_SWITCH.format(zone))).state
        for zone in (1, 2)
    ]


async def test_smart_watering_turned_off_and_on_in_home_assistant(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """It can be turned on again before the next poll, for all of the zones."""
    await turn_off_smart_watering(hass, cloud)

    await smart_switch(hass, "turn_on")

    assert smart_states(hass) == ["on", "on"]
    assert sent_settings(cloud) == ["off", "auto"]


@contextmanager
def paused_check() -> Iterator[tuple[asyncio.Event, asyncio.Event]]:
    """Hold back the answer about the zone. Yields when it's there, and its release."""
    answered, release = asyncio.Event(), asyncio.Event()
    fetch_device = BHyveClient.fetch_device

    async def slow_fetch(client: BHyveClient, device_id: str) -> Any:
        device = deepcopy(await fetch_device(client, device_id))
        answered.set()
        await release.wait()
        return device

    with patch.object(BHyveClient, "fetch_device", slow_fetch):
        yield answered, release


@pytest.mark.parametrize("zone_on", [True, False])
async def test_smart_watering_turned_off_while_checking_the_zone(
    hass: HomeAssistant,
    cloud: FakeOrbitCloud,
    zone_on: bool,  # noqa: FBT001
) -> None:
    """A newer command doesn't wait for the check, and is the last one sent."""
    await turn_off_smart_watering(hass, cloud)
    cloud.device(SPRINKLER_ID)["zones"][0]["smart_watering_enabled"] = zone_on

    with paused_check() as (answered, release):
        turn_on = hass.async_create_task(smart_switch(hass, "turn_on"))
        await answered.wait()
        await smart_switch(hass, "turn_off")
        release.set()
        # Without an error about the zone, as it no longer matters
        await turn_on

    assert sent_settings(cloud) == ["off", "auto", "off"]
    assert smart_states(hass) == ["off", "off"]


@pytest.mark.parametrize(("phase", "state"), [("create", "on"), ("destroy", "off")])
async def test_smart_watering_changed_in_the_app_while_checking_the_zone(
    hass: HomeAssistant, cloud: FakeOrbitCloud, phase: str, state: str
) -> None:
    """An event is newer than an answer that was already on its way."""
    await turn_off_smart_watering(hass, cloud)
    # The opposite, from before the event
    cloud.device(SPRINKLER_ID)["zones"][0]["smart_watering_enabled"] = state == "off"

    with paused_check() as (answered, release):
        turn_on = hass.async_create_task(smart_switch(hass, "turn_on"))
        await answered.wait()
        cloud.socket.push(program_event(phase))
        for _ in range(20):
            await asyncio.sleep(0)
        release.set()
        await turn_on

    assert smart_states(hass)[0] == state


@pytest.mark.parametrize(
    "event",
    [
        pytest.param({"device_id": "another-timer"}, id="another timer"),
        pytest.param(
            {
                "program": {
                    **SMART_PROGRAM,
                    "run_times": [{"station": 2, "run_time": 22}],
                }
            },
            id="only the timer's other zone",
        ),
    ],
)
async def test_smart_watering_event_that_agrees_the_zone_is_off(
    hass: HomeAssistant, cloud: FakeOrbitCloud, event: dict[str, Any]
) -> None:
    """An event that leaves the zone off doesn't hide the error."""
    await turn_off_smart_watering(hass, cloud)
    cloud.device(SPRINKLER_ID)["zones"][0]["smart_watering_enabled"] = False

    with paused_check() as (answered, release):
        turn_on = hass.async_create_task(smart_switch(hass, "turn_on"))
        await answered.wait()
        cloud.socket.push({**program_event("create"), **event})
        for _ in range(20):
            await asyncio.sleep(0)
        release.set()
        with pytest.raises(ServiceValidationError):
            await turn_on

    assert smart_states(hass) == ["off", "on"]


@pytest.mark.parametrize(
    ("zone_on", "state", "result"),
    [
        pytest.param(True, "on", nullcontext(), id="on since"),
        pytest.param(False, "off", pytest.raises(ServiceValidationError), id="off"),
    ],
)
async def test_smart_watering_polled_while_checking_the_zone(
    hass: HomeAssistant,
    cloud: FakeOrbitCloud,
    zone_on: bool,  # noqa: FBT001
    state: str,
    result: AbstractContextManager[Any],
) -> None:
    """A poll is newer than an answer that was already on its way."""
    await turn_off_smart_watering(hass, cloud)
    device = cloud.device(SPRINKLER_ID)
    device["zones"][0]["smart_watering_enabled"] = not zone_on
    [entry] = hass.config_entries.async_entries(DOMAIN)
    coordinator = entry.runtime_data.coordinator

    with paused_check() as (answered, release):
        turn_on = hass.async_create_task(smart_switch(hass, "turn_on"))
        await answered.wait()
        device["water_sense_mode"] = "auto"
        device["zones"][0]["smart_watering_enabled"] = zone_on
        # As if the last poll was 5 minutes ago
        coordinator.client._last_poll_devices = 0
        await coordinator.async_refresh()
        release.set()
        with result:
            await turn_on

    assert smart_states(hass) == [state, "on"]


async def test_smart_watering_check_fails(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """A command that was sent doesn't fail because the zone can't be checked."""
    await turn_off_smart_watering(hass, cloud)

    with patch.object(BHyveClient, "fetch_device", side_effect=TimeoutError):
        await smart_switch(hass, "turn_on")

    assert sent_settings(cloud) == ["off", "auto"]


@pytest.mark.freeze_time("2026-06-02T00:00:00+00:00")
async def test_next_watering_with_the_timers_smart_watering_off(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """A zone's setting doesn't count while the timer's own is off."""
    water_smartly(cloud)["water_sense_mode"] = "off"
    cloud.programs = []
    await setup_entry(hass)

    sensor = entity_id(hass, "sensor", NEXT_WATERING)
    assert hass.states.get(sensor).state == "unknown"


@pytest.mark.freeze_time("2026-06-02T00:00:00+00:00")
@pytest.mark.parametrize(
    "schedule",
    [
        pytest.param({"programs": [dict(default_programs()[0])]}, id="a program"),
        pytest.param({"next_start_programs": ["b"]}, id="a program only Orbit knows"),
    ],
)
async def test_next_watering_without_smart_watering(
    hass: HomeAssistant, cloud: FakeOrbitCloud, schedule: dict[str, Any]
) -> None:
    """The time stays while anything says that the timer will water."""
    device = water_smartly(cloud)
    device["zones"][0]["smart_watering_enabled"] = False
    cloud.programs = schedule.get("programs", [])
    device["status"]["next_start_programs"] = schedule.get("next_start_programs", [])
    await setup_entry(hass)

    sensor = entity_id(hass, "sensor", NEXT_WATERING)
    assert hass.states.get(sensor).state == "2026-06-04T10:30:00+00:00"


@pytest.mark.freeze_time("2026-06-02T00:00:00+00:00")
@pytest.mark.parametrize(
    ("hours", "started", "state"),
    [
        pytest.param(24, "2026-06-02T00:00:00Z", "2026-06-04T10:30:00+00:00"),
        pytest.param(72, "2026-06-02T00:00:00Z", "unknown"),
        pytest.param(24, None, "unknown"),
    ],
)
async def test_next_watering_during_a_rain_delay(
    hass: HomeAssistant,
    cloud: FakeOrbitCloud,
    hours: int,
    started: str | None,
    state: str,
) -> None:
    """A watering after the rain delay shows, as in the app. One during it doesn't."""
    status = water_smartly(cloud)["status"]
    status.update(rain_delay=hours, rain_delay_started_at=started)
    await setup_entry(hass)

    assert hass.states.get(entity_id(hass, "sensor", NEXT_WATERING)).state == state


@pytest.mark.freeze_time("2026-10-03T00:00:00+00:00")
@pytest.mark.parametrize(
    ("next_start", "state"),
    [
        ("2026-10-04T05:30:00Z", "unknown"),
        ("2026-10-04T06:30:00Z", "2026-10-04T06:30:00+00:00"),
    ],
)
async def test_rain_delay_over_a_clock_change(
    hass: HomeAssistant, cloud: FakeOrbitCloud, next_start: str, state: str
) -> None:
    """A rain delay lasts the same when daylight saving starts during it."""
    await hass.config.async_set_time_zone("Australia/Sydney")
    status = water_smartly(cloud)["status"]
    status.update(
        rain_delay=24,
        rain_delay_started_at="2026-10-03T06:00:00Z",
        next_start_time=next_start,
    )
    await setup_entry(hass)

    assert hass.states.get(entity_id(hass, "sensor", NEXT_WATERING)).state == state


@pytest.mark.parametrize(
    ("now", "minutes"),
    [
        # Watering at 2:59 am, a minute before it is 2:00 am again
        ("2026-04-04T16:00:00+00:00", -1),
        # Watering at 2:10 am the second time, 20 minutes after 2:50 am
        ("2026-04-04T15:50:00+00:00", 20),
    ],
)
async def test_next_watering_when_the_clocks_go_back(
    hass: HomeAssistant,
    cloud: FakeOrbitCloud,
    freezer: FrozenDateTimeFactory,
    now: str,
    minutes: int,
) -> None:
    """Local times that come twice don't show a past watering or hide the next."""
    freezer.move_to(now)
    next_start = (datetime.fromisoformat(now) + timedelta(minutes=minutes)).isoformat()
    await hass.config.async_set_time_zone("Australia/Sydney")
    water_smartly(cloud)["status"]["next_start_time"] = next_start
    await setup_entry(hass)

    state = hass.states.get(entity_id(hass, "sensor", NEXT_WATERING)).state
    assert state == (next_start if minutes > 0 else "unknown")


async def test_replaced_start_keeps_the_stop_visible(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """
    A start that fails after a newer stop doesn't make the valve look open.

    B-hyve still reports the earlier watering until it confirms the stop.
    """
    cloud.device(SPRINKLER_ID)["status"]["watering_status"] = {
        "current_station": 1,
        "stations": [{"station": 1, "run_time": 10}],
    }
    entry = await setup_entry(hass)
    valve = entity_id(hass, "valve", FRONT_YARD_VALVE)
    assert hass.states.get(valve).state == "open"
    connected = entry.runtime_data.coordinator.client._websocket._connected
    connected.clear()

    start, stop = (
        hass.async_create_task(
            hass.services.async_call(
                "valve", service, {"entity_id": valve}, blocking=True
            )
        )
        for service in ("open_valve", "close_valve")
    )
    await asyncio.sleep(0.05)
    connected.set()

    with pytest.raises(HomeAssistantError, match="newer command replaced it"):
        await start
    await stop
    assert hass.states.get(valve).state == "closed"
    assert [c["stations"] for c in cloud.socket.commands()] == [[]]
