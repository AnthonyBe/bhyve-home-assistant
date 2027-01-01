"""Support for Orbit BHyve irrigation devices."""

import logging
from collections.abc import Awaitable, Callable, Coroutine
from functools import wraps
from typing import Any, Concatenate

from homeassistant.const import (
    CONF_PASSWORD,
    CONF_USERNAME,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.typing import ConfigType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from custom_components.bhyve.pybhyve.typings import BHyveDevice

from .const import (
    CONF_DEVICES,
    DEVICE_BRIDGE,
    DOMAIN,
    EVENT_PROGRAM_CHANGED,
    LOGGER,
    MANUFACTURER,
)
from .coordinator import BHyveConfigEntry, BHyveData, BHyveDataUpdateCoordinator
from .pybhyve import BHyveClient
from .pybhyve.errors import AuthenticationError, BHyveError
from .services import async_setup_services
from .util import filter_configured_devices

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.VALVE,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, _config: ConfigType) -> bool:
    """Set up the actions, which exist even when no account is loaded."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: BHyveConfigEntry) -> bool:
    """Set up BHyve from a config entry."""
    client = BHyveClient(
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        session=async_get_clientsession(hass),
    )

    try:
        await client.login()
    except AuthenticationError as err:
        _LOGGER.warning("Orbit rejected the login: %s", err)
        raise ConfigEntryAuthFailed(err) from err
    except (BHyveError, TimeoutError) as err:
        raise ConfigEntryNotReady(err) from err

    # Create coordinator
    coordinator = BHyveDataUpdateCoordinator(hass, client, entry)

    # Initial data fetch
    await coordinator.async_config_entry_first_refresh()

    # Filter the device list to those that are enabled in options
    try:
        all_devices = await client.devices
    except (BHyveError, TimeoutError) as err:
        raise ConfigEntryNotReady(err) from err
    devices = filter_configured_devices(entry, all_devices)

    # Remove any leaf devices that are no longer selected in options from the
    # device registry. OptionsFlowWithReload triggers a reload after options
    # change, so this runs on every setup and cleans up de-selected devices.
    configured_ids = set(entry.options.get(CONF_DEVICES, []))
    leaf_device_ids = {
        str(d["id"]) for d in all_devices if d.get("type") != DEVICE_BRIDGE
    }
    if removed_device_ids := leaf_device_ids - configured_ids:
        await remove_devices_from_registry(hass, entry.entry_id, removed_device_ids)

    # Register bridges before any platform loads, so child devices can point at
    # a bridge that already exists in the device registry. Record each bridge's
    # gateway topic and registry id for the entities to look up.
    # Bridges are always included by filter_configured_devices.
    device_registry = dr.async_get(hass)
    gateway_to_bridge: dict[str, str] = {}
    bridge_device_ids: dict[str, str] = {}
    for device in devices:
        if device.get("type") != DEVICE_BRIDGE:
            continue
        bridge_id = device.get("id")
        if not bridge_id:
            continue
        bridge_entry = device_registry.async_get_or_create(
            config_entry_id=entry.entry_id, **build_device_fields(device)
        )
        bridge_device_ids[bridge_id] = bridge_entry.id
        if gateway_topic := device.get("device_gateway_topic"):
            gateway_to_bridge[gateway_topic] = bridge_id
    coordinator.gateway_to_bridge = gateway_to_bridge
    coordinator.bridge_device_ids = bridge_device_ids

    entry.runtime_data = BHyveData(
        client=client, coordinator=coordinator, devices=devices
    )

    # WebSocket callback routes to coordinator
    async def async_update_callback(data: dict[str, Any]) -> None:
        event = data.get("event")

        # Route to coordinator - coordinator handles all entity updates
        if event == EVENT_PROGRAM_CHANGED:
            await coordinator.async_handle_program_event(data)
        else:
            await coordinator.async_handle_device_event(data)

    # Start the websocket only once nothing above can raise ConfigEntryNotReady,
    # otherwise a failed setup leaves it running and reconnecting forever.
    client.listen(hass.loop, async_update_callback)
    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, client.stop)
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    return True


async def remove_devices_from_registry(
    hass: HomeAssistant, entry_id: str, device_ids: set[str]
) -> None:
    """Remove this entry's devices from the registry by their B-hyve ids."""
    device_registry = dr.async_get(hass)
    identifiers = {(DOMAIN, device_id) for device_id in device_ids}

    for device in dr.async_entries_for_config_entry(device_registry, entry_id):
        if device.identifiers.isdisjoint(identifiers):
            continue
        _LOGGER.info("Removing device %s from registry", device.identifiers)
        try:
            device_registry.async_remove_device(device.id)
        except HomeAssistantError:
            _LOGGER.exception("Failed to remove device %s from registry", device.id)


async def async_unload_entry(hass: HomeAssistant, entry: BHyveConfigEntry) -> bool:
    """Unload a config entry."""
    await entry.runtime_data.client.stop()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


def build_device_fields(device: BHyveDevice) -> dict[str, Any]:
    """
    Return a B-hyve device's registry fields as a plain dict.

    DeviceInfo is a dataclass, so it can't be unpacked into the device
    registry, or have a field added once it's built.
    """
    device_id = device.get("id", "")
    connections: set[tuple[str, str]] = set()
    if mac_address := device.get("mac_address"):
        # Format raw MAC (e.g. "4467552a366e") with colons
        raw = mac_address.replace(":", "").replace("-", "").lower()
        formatted_mac = ":".join(raw[i : i + 2] for i in range(0, len(raw), 2))
        connections.add((CONNECTION_NETWORK_MAC, formatted_mac))

    return {
        "identifiers": {(DOMAIN, device_id)},
        "connections": connections,
        "manufacturer": MANUFACTURER,
        "configuration_url": f"https://techsupport.orbitbhyve.com/dashboard/support/device/{device_id}",
        "name": device.get("name", ""),
        "model": device.get("hardware_version"),
        "hw_version": device.get("hardware_version"),
        "sw_version": device.get("firmware_version"),
    }


class BHyveCoordinatorEntity(CoordinatorEntity[BHyveDataUpdateCoordinator]):
    """Base entity for coordinator-based B-hyve entities."""

    def __init__(
        self,
        coordinator: BHyveDataUpdateCoordinator,
        device: BHyveDevice,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self._device_id = device.get("id", "")
        self._device_type = device.get("type", "")
        self._device_name = device.get("name", "")
        self._mac_address = device.get("mac_address")

        device_fields = build_device_fields(device)

        # Link non-bridge devices to their bridge via device_gateway_topic
        if self._device_type != DEVICE_BRIDGE:
            gateway_topic = device.get("device_gateway_topic")
            gateway_to_bridge = getattr(coordinator, "gateway_to_bridge", {})
            bridge_id = gateway_to_bridge.get(gateway_topic) if gateway_topic else None
            # async_setup_entry registered the bridge, so its id is known.
            bridge_device_ids = getattr(coordinator, "bridge_device_ids", {})
            if bridge_entry_id := bridge_device_ids.get(bridge_id):
                device_fields["via_device_id"] = bridge_entry_id

        self._attr_device_info = DeviceInfo(**device_fields)

        LOGGER.debug(
            "Creating %s: %s - %s",
            self.__class__.__name__,
            self._device_name,
            getattr(self, "_attr_name", None) or self._device_name,
        )

    @property
    def device_data(self) -> dict[str, Any]:
        """Get device data from coordinator."""
        device: dict[str, Any] = (
            self.coordinator.data.get("devices", {})
            .get(self._device_id, {})
            .get("device", {})
        )
        return device

    @property
    def available(self) -> bool:
        """Entity available when device connected."""
        connected: bool = self.device_data.get("is_connected", False)
        return connected


def bhyve_command[EntityT: BHyveCoordinatorEntity, **P](
    func: Callable[Concatenate[EntityT, P], Awaitable[None]],
) -> Callable[Concatenate[EntityT, P], Coroutine[Any, Any, None]]:
    """
    Report a failed B-hyve command as a HomeAssistantError.

    Home Assistant shows a HomeAssistantError's message to the user, but a
    library error only as "unknown error".
    """

    @wraps(func)
    async def wrapper(self: EntityT, /, *args: P.args, **kwargs: P.kwargs) -> None:
        try:
            await func(self, *args, **kwargs)
        except BHyveError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={
                    "device": self._device_name,
                    "error": str(err),
                },
            ) from err

    return wrapper
