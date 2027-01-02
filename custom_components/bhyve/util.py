"""Utility functions for the BHyve integration."""

from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.util import dt

from .const import CONF_DEVICES, DEVICE_BRIDGE
from .pybhyve.typings import BHyveDevice

# Orbit returns ~2106-02-07 (epoch max) as a sentinel for "nothing scheduled".
# Treat any timestamp from this year on as that sentinel.
_NEXT_WATERING_SENTINEL_YEAR = 2100


def rain_delay_active(status: dict[str, Any]) -> bool:
    """Return True when the device status has a rain delay in force."""
    return (status.get("rain_delay") or 0) > 0


def next_watering_time(status: dict[str, Any]) -> datetime | None:
    """
    Return the device's next watering time, or None when it is known to be wrong.

    Orbit only refreshes next_start_time on the 5-minute poll, and does not
    always clear it, so hide it when (#430):
    - it is during a rain delay, since Orbit won't water through it;
    - it is Orbit's "nothing scheduled" sentinel;
    - it is in the past, e.g. the skipped run just after a rain delay ends.
    """
    next_start = orbit_time_to_local_time(status.get("next_start_time"))
    if next_start is None or next_start.year >= _NEXT_WATERING_SENTINEL_YEAR:
        return None
    if rain_delay_active(status):
        delay_start = orbit_time_to_local_time(status.get("rain_delay_started_at"))
        if delay_start is None:
            return None
        # In UTC, as local time can jump an hour in between
        delay_end = dt.as_utc(delay_start) + timedelta(hours=status["rain_delay"])
        if next_start < delay_end:
            return None
    # In UTC too, as the same local time comes twice when the clocks go back
    if next_start <= dt.utcnow():
        return None
    return next_start


def orbit_time_to_local_time(timestamp: str | None) -> datetime | None:
    """Convert the Orbit API timestamp to local time."""
    if timestamp is not None:
        parsed = dt.parse_datetime(timestamp)
        if parsed is not None:
            return dt.as_local(parsed)
    return None


def orbit_timestamp_now() -> str:
    """Return the current UTC time in the format Orbit expects in commands."""
    return dt.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")


def filter_configured_devices(
    entry: ConfigEntry, all_devices: list[BHyveDevice]
) -> list[BHyveDevice]:
    """
    Filter the device list to those that are enabled in options.

    Bridge devices are always included since they are not user-selectable
    but are needed to register the hub in Home Assistant.
    """
    configured_devices = entry.options.get(CONF_DEVICES, [])
    filtered_devices = [
        d
        for d in all_devices
        if str(d["id"]) in configured_devices or d.get("type") == DEVICE_BRIDGE
    ]

    # Ensure that all devices have a name
    for device in filtered_devices:
        if device.get("name") is None:
            device["name"] = "Unknown Device"

    return filtered_devices
