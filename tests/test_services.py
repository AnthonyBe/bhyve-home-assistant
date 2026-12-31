"""Test the integration's actions, with the real integration and a fake cloud."""

from __future__ import annotations

import json
import re
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
import voluptuous as vol
import yaml
from homeassistant.auth.const import GROUP_ID_READ_ONLY
from homeassistant.core import Context
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
    UnknownUser,
)
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockUser

from custom_components.bhyve.const import DOMAIN
from custom_components.bhyve.services import ACTIONS

from .fake_orbit import PROGRAM_ID, SPRINKLER_ID, FakeOrbitCloud
from .test_integration import (
    FRONT_YARD_VALVE,
    LANDSCAPE,
    PROGRAM_SWITCH,
    RAIN_DELAY_SWITCH,
    advance,
    cloud,
    connect_to_cloud,
    entity_id,
    setup_entry,
)
from .test_standards import PACKAGE

if TYPE_CHECKING:
    from freezegun.api import FrozenDateTimeFactory
    from homeassistant.core import HomeAssistant

__all__ = ["cloud", "connect_to_cloud"]


async def call(
    hass: HomeAssistant,
    action: str,
    entities: str | list[str],
    context: Context | None = None,
    **data: Any,
) -> None:
    """Call one of the integration's actions."""
    await hass.services.async_call(
        DOMAIN, action, {"entity_id": entities, **data}, blocking=True, context=context
    )


async def test_actions_exist_without_a_loaded_account(hass: HomeAssistant) -> None:
    """Automations can be checked, and say what's wrong, with no account loaded."""
    assert await async_setup_component(hass, DOMAIN, {})

    assert set(hass.services.async_services_for_domain(DOMAIN)) == set(ACTIONS)
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, "stop_watering", "valve.front_yard_zone")
    assert err.value.translation_key == "entity_not_found"


def test_actions_match_their_descriptions() -> None:
    """The automation editor offers the fields that each action takes."""
    described = yaml.safe_load((PACKAGE / "services.yaml").read_text("utf-8"))

    assert {
        name: {
            field: about.get("required", False) for field, about in d["fields"].items()
        }
        for name, d in described.items()
    } == {
        name: {
            "entity_id": True,
            **{str(field): isinstance(field, vol.Required) for field in action.fields},
        }
        for name, action in ACTIONS.items()
    }


def test_editor_limits_match_the_actions() -> None:
    """The automation editor stops at the same numbers as the action."""
    described = yaml.safe_load((PACKAGE / "services.yaml").read_text("utf-8"))
    checked = 0
    for name, action in ACTIONS.items():
        for field, validate in action.fields.items():
            limits = described[name]["fields"][str(field)]["selector"].get("number")
            if limits is None:
                continue
            schema = vol.Schema(validate)
            assert schema(limits["min"]) == limits["min"]
            with pytest.raises(vol.Invalid):
                schema(limits["min"] - 1)
            if "max" in limits:
                assert schema(limits["max"]) == limits["max"]
                with pytest.raises(vol.Invalid):
                    schema(limits["max"] + 1)
            checked += 1
    assert checked == 5


def test_every_error_has_a_message() -> None:
    """An error without a message would show its key to the user."""
    raised = {
        key
        for path in PACKAGE.glob("*.py")
        for key in re.findall(
            r"translation_domain=DOMAIN,\s*translation_key=\"(\w+)\"",
            path.read_text("utf-8"),
        )
    }
    for name in ("strings.json", "translations/en.json"):
        messages = json.loads((PACKAGE / name).read_text("utf-8"))["exceptions"]
        assert set(messages) == raised


async def test_none_does_nothing(hass: HomeAssistant, cloud: FakeOrbitCloud) -> None:
    """A template that picks no zone is not an error."""
    await setup_entry(hass)

    await call(hass, "start_watering", "none", minutes=5)

    assert cloud.socket.commands() == []


async def test_start_and_stop_watering(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """Watering starts for the minutes asked for, and stops."""
    await setup_entry(hass)
    valve = entity_id(hass, "valve", FRONT_YARD_VALVE)

    await call(hass, "start_watering", valve, minutes=15)
    await call(hass, "stop_watering", valve)

    start, stop = cloud.socket.commands()
    assert start["stations"] == [{"station": 1, "run_time": 15}]
    assert stop["stations"] == []


@pytest.mark.parametrize(
    ("action", "data"),
    [
        ("start_watering", {"minutes": -1}),
        ("start_watering", {"minutes": 1441}),
        ("start_watering", {}),
        ("set_manual_preset_runtime", {"minutes": -1}),
        ("set_manual_preset_runtime", {"minutes": 1441}),
        ("set_smart_watering_soil_moisture", {"percentage": -1}),
        ("set_smart_watering_soil_moisture", {"percentage": 101}),
        ("enable_rain_delay", {"hours": -1}),
        ("update_program", {"budget": 201}),
        ("update_program", {"start_times": ["6:00"]}),
    ],
)
async def test_refuses_values_out_of_range(
    hass: HomeAssistant, cloud: FakeOrbitCloud, action: str, data: dict[str, Any]
) -> None:
    """A slip such as 1500% never reaches the timer."""
    await setup_entry(hass)

    with pytest.raises(vol.Invalid):
        await call(hass, action, entity_id(hass, "valve", FRONT_YARD_VALVE), **data)

    assert cloud.socket.commands() == []


@pytest.mark.parametrize(
    ("action", "data"),
    [
        ("start_watering", {"minutes": 0}),
        ("start_watering", {"minutes": 1440}),
        ("set_manual_preset_runtime", {"minutes": 0}),
        ("set_manual_preset_runtime", {"minutes": 1440}),
        ("enable_rain_delay", {"hours": 0}),
    ],
)
async def test_accepts_the_limits(
    hass: HomeAssistant, cloud: FakeOrbitCloud, action: str, data: dict[str, Any]
) -> None:
    """The smallest and largest values are sent."""
    await setup_entry(hass)

    await call(hass, action, entity_id(hass, "valve", FRONT_YARD_VALVE), **data)

    assert len(cloud.socket.commands()) == 1


async def test_wrong_entity_does_not_skip_the_others(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """Stopping still reaches every valve when the list has a mistake in it."""
    await setup_entry(hass)
    valve = entity_id(hass, "valve", FRONT_YARD_VALVE)
    rain_delay = entity_id(hass, "switch", RAIN_DELAY_SWITCH)

    with pytest.raises(ServiceValidationError) as err:
        await call(hass, "stop_watering", [rain_delay, "valve.typo", valve])

    assert err.value.translation_key == "action_not_supported"
    assert err.value.translation_placeholders == {
        "entity": rain_delay,
        "action": "bhyve.stop_watering",
    }
    assert len(cloud.socket.commands()) == 1


async def test_ignores_other_integrations_entities(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """An entity that isn't B-hyve's is not found."""
    await setup_entry(hass)
    hass.states.async_set("valve.other", "open")

    with pytest.raises(ServiceValidationError) as err:
        await call(hass, "stop_watering", "valve.other")

    assert err.value.translation_key == "entity_not_found"
    assert cloud.socket.commands() == []


async def test_refuses_users_who_cannot_control_the_valve(
    hass: HomeAssistant, cloud: FakeOrbitCloud, hass_admin_user: MockUser
) -> None:
    """A read-only user can't water the garden, but an admin can."""
    await setup_entry(hass)
    valve = entity_id(hass, "valve", FRONT_YARD_VALVE)
    group = await hass.auth.async_get_group(GROUP_ID_READ_ONLY)
    viewer = MockUser(groups=[group]).add_to_hass(hass)

    with pytest.raises(Unauthorized):
        await call(hass, "start_watering", valve, Context(user_id=viewer.id), minutes=5)
    with pytest.raises(UnknownUser):
        await call(hass, "start_watering", valve, Context(user_id="gone"), minutes=5)
    assert cloud.socket.commands() == []

    await call(
        hass, "start_watering", valve, Context(user_id=hass_admin_user.id), minutes=5
    )
    assert len(cloud.socket.commands()) == 1


async def test_soil_moisture_without_smart_watering(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """Setting the level of a zone that has none fails instead of passing."""
    await setup_entry(hass)
    valve = entity_id(hass, "valve", FRONT_YARD_VALVE)

    with pytest.raises(ServiceValidationError) as err:
        await call(hass, "set_smart_watering_soil_moisture", valve, percentage=50)

    assert err.value.translation_key == "smart_watering_off"
    assert cloud.landscape_updates() == []


async def test_soil_moisture_after_turning_smart_watering_on(
    hass: HomeAssistant, cloud: FakeOrbitCloud, freezer: FrozenDateTimeFactory
) -> None:
    """Smart watering turned on in the B-hyve app needs no restart."""
    cloud.landscapes[SPRINKLER_ID] = [dict(LANDSCAPE)]
    await setup_entry(hass)
    valve = entity_id(hass, "valve", FRONT_YARD_VALVE)
    assert hass.states.get(valve).attributes["smart_watering_enabled"] is False

    cloud.device(SPRINKLER_ID)["zones"][0]["smart_watering_enabled"] = True
    await advance(hass, freezer, timedelta(minutes=5))

    assert hass.states.get(valve).attributes["smart_watering_enabled"] is True
    await call(hass, "set_smart_watering_soil_moisture", valve, percentage=50)
    assert cloud.landscape_updates() == [1.5]


async def test_soil_moisture_without_landscape(
    hass: HomeAssistant, cloud: FakeOrbitCloud
) -> None:
    """Setting the level fails when B-hyve has no settings to work it out from."""
    cloud.device(SPRINKLER_ID)["zones"][0]["smart_watering_enabled"] = True
    cloud.landscapes[SPRINKLER_ID] = [LANDSCAPE | {"station": 9}]
    await setup_entry(hass)
    valve = entity_id(hass, "valve", FRONT_YARD_VALVE)

    with pytest.raises(HomeAssistantError) as err:
        await call(hass, "set_smart_watering_soil_moisture", valve, percentage=50)

    assert err.value.translation_key == "no_landscape"
    assert cloud.landscape_updates() == []


async def test_start_program(hass: HomeAssistant, cloud: FakeOrbitCloud) -> None:
    """A program starts."""
    await setup_entry(hass)

    await call(hass, "start_program", entity_id(hass, "switch", PROGRAM_SWITCH))

    [command] = cloud.socket.commands()
    assert command["device_id"] == SPRINKLER_ID
    assert command["program"]


@pytest.mark.parametrize(
    ("domain", "action", "data"),
    [
        (DOMAIN, "start_program", {}),
        (DOMAIN, "update_program", {"budget": 75}),
        ("switch", "turn_on", {}),
        ("switch", "turn_off", {}),
    ],
)
async def test_missing_program(
    hass: HomeAssistant,
    cloud: FakeOrbitCloud,
    domain: str,
    action: str,
    data: dict[str, Any],
) -> None:
    """A program B-hyve no longer returns is not sent back with one setting."""
    entry = await setup_entry(hass)
    program = entity_id(hass, "switch", PROGRAM_SWITCH)
    del hass.data[DOMAIN][entry.entry_id]["coordinator"].data["programs"][PROGRAM_ID]

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            domain, action, {"entity_id": program, **data}, blocking=True
        )

    assert err.value.translation_key == "program_missing"
    assert cloud.socket.commands() == []
    assert not [r for r in cloud.requests if r.method == "put"]


async def test_update_program(hass: HomeAssistant, cloud: FakeOrbitCloud) -> None:
    """A program's settings are sent to B-hyve."""
    await setup_entry(hass)

    await call(
        hass, "update_program", entity_id(hass, "switch", PROGRAM_SWITCH), budget=75
    )

    [put] = [r for r in cloud.requests if r.method == "put"]
    assert put.body["sprinkler_timer_program"]["budget"] == 75
