"""Actions of the Orbit B-hyve integration."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.const import ATTR_ENTITY_ID, ENTITY_MATCH_NONE, Platform
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
    UnknownUser,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.entity_platform import async_get_platforms

from .const import DOMAIN

if TYPE_CHECKING:
    from collections.abc import Awaitable, Iterable

    from homeassistant.helpers.entity import Entity

ATTR_BUDGET = "budget"
ATTR_FREQUENCY = "frequency"
ATTR_HOURS = "hours"
ATTR_MINUTES = "minutes"
ATTR_PERCENTAGE = "percentage"
ATTR_START_TIMES = "start_times"

BUDGET_MAX = 200
# A day. Far longer than a zone needs, but it stops a slip such as 1500 for 15
# from watering for longer than that.
MINUTES_MAX = 24 * 60

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _validate_time_string(value: Any) -> str:
    """Validate an HH:MM time string."""
    if not isinstance(value, str) or not _TIME_RE.match(value):
        msg = f"Invalid time '{value}', expected HH:MM"
        raise vol.Invalid(msg)
    return value


def _validate_entity_ids(value: Any) -> list[str]:
    """Validate entity IDs, or "none", which templates use to do nothing."""
    if isinstance(value, str) and value.strip().lower() == ENTITY_MATCH_NONE:
        return []
    return cv.entity_ids(value)


FREQUENCY_SCHEMA = vol.Schema(
    {
        vol.Required("type"): cv.string,
        vol.Optional("days"): [vol.All(int, vol.Range(min=0, max=6))],
        vol.Optional("interval"): vol.All(int, vol.Range(min=0)),
        vol.Optional("interval_hours"): vol.All(int, vol.Range(min=0)),
    },
    extra=vol.ALLOW_EXTRA,
)


@dataclass(frozen=True, kw_only=True)
class BHyveAction:
    """An action: the entity method it calls and the fields it takes."""

    method: str
    fields: dict[vol.Marker, Any]


ACTIONS = {
    "enable_rain_delay": BHyveAction(
        method="enable_rain_delay",
        fields={vol.Required(ATTR_HOURS): cv.positive_int},
    ),
    "disable_rain_delay": BHyveAction(method="disable_rain_delay", fields={}),
    "start_watering": BHyveAction(
        method="start_watering",
        fields={
            vol.Required(ATTR_MINUTES): vol.All(
                vol.Coerce(int), vol.Range(min=0, max=MINUTES_MAX)
            )
        },
    ),
    "stop_watering": BHyveAction(method="stop_watering", fields={}),
    "set_manual_preset_runtime": BHyveAction(
        method="set_manual_preset_runtime",
        fields={
            vol.Required(ATTR_MINUTES): vol.All(
                vol.Coerce(int), vol.Range(min=0, max=MINUTES_MAX)
            )
        },
    ),
    "set_smart_watering_soil_moisture": BHyveAction(
        method="set_smart_watering_soil_moisture",
        fields={
            vol.Required(ATTR_PERCENTAGE): vol.All(
                vol.Coerce(int), vol.Range(min=0, max=100)
            )
        },
    ),
    "start_program": BHyveAction(method="start_program", fields={}),
    "update_program": BHyveAction(
        method="async_update_program_config",
        fields={
            vol.Optional(ATTR_START_TIMES): vol.All(
                cv.ensure_list, [_validate_time_string]
            ),
            vol.Optional(ATTR_FREQUENCY): FREQUENCY_SCHEMA,
            vol.Optional(ATTR_BUDGET): vol.All(
                vol.Coerce(int), vol.Range(min=0, max=BUDGET_MAX)
            ),
        },
    ),
}


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the integration's actions."""

    async def async_handle_action(call: ServiceCall) -> None:
        """Call the action's method on each of the entities."""
        method = ACTIONS[call.service].method
        entities = _loaded_entities(hass)
        params = {k: v for k, v in call.data.items() if k != ATTR_ENTITY_ID}

        user = None
        if call.context.user_id:
            user = await hass.auth.async_get_user(call.context.user_id)
            if user is None:
                raise UnknownUser(context=call.context)

        async def async_run(entity_id: str) -> None:
            # Home Assistant only checks this for actions it registers itself
            if user and not user.permissions.check_entity(entity_id, POLICY_CONTROL):
                raise Unauthorized(
                    context=call.context,
                    entity_id=entity_id,
                    permission=POLICY_CONTROL,
                )
            entity = entities.get(entity_id)
            if entity is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="entity_not_found",
                    translation_placeholders={"entity": entity_id},
                )
            if not hasattr(entity, method):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="action_not_supported",
                    translation_placeholders={
                        "entity": entity_id,
                        "action": f"{DOMAIN}.{call.service}",
                    },
                )
            await getattr(entity, method)(**params)

        await async_run_each(
            async_run(entity_id) for entity_id in call.data[ATTR_ENTITY_ID]
        )

    for name, action in ACTIONS.items():
        hass.services.async_register(
            DOMAIN,
            name,
            async_handle_action,
            schema=vol.Schema(
                {vol.Required(ATTR_ENTITY_ID): _validate_entity_ids, **action.fields}
            ),
        )


def _loaded_entities(hass: HomeAssistant) -> dict[str, Entity]:
    """Return this integration's valves and switches by entity ID."""
    return {
        entity_id: entity
        for platform in async_get_platforms(hass, DOMAIN)
        if platform.domain in (Platform.SWITCH, Platform.VALVE)
        for entity_id, entity in platform.entities.items()
    }


async def async_run_each(commands: Iterable[Awaitable[None]]) -> None:
    """
    Await every command, then raise the first HomeAssistantError.

    An action called on several entities still reaches the rest when one fails.
    """
    errors: list[HomeAssistantError] = []
    for command in commands:
        try:
            await command
        except HomeAssistantError as err:
            errors.append(err)
    if errors:
        raise errors[0]
