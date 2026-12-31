"""Diagnostics support for BHyve."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.diagnostics import async_redact_data

from .pybhyve.const import TO_REDACT

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .coordinator import BHyveConfigEntry


async def async_get_config_entry_diagnostics(
    _hass: HomeAssistant, entry: BHyveConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    bhyve = entry.runtime_data.client

    devices = await bhyve.devices
    programs = await bhyve.timer_programs

    return async_redact_data({"devices": devices, "programs": programs}, TO_REDACT)
