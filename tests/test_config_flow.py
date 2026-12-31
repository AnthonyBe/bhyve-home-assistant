"""Test BHyve config flow."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant import data_entry_flow
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.bhyve.config_flow import (
    BHyveConfigFlow as ConfigFlow,
)
from custom_components.bhyve.const import CONF_DEVICES, DEVICE_BRIDGE, DOMAIN
from custom_components.bhyve.coordinator import BHyveData
from custom_components.bhyve.pybhyve.errors import AuthenticationError, BHyveError

# Test constants
TEST_USERNAME = "test@example.com"
TEST_PASSWORD = "test_password"
TEST_DEVICE_ID = "test-device-123"
TEST_DEVICE_NAME = "Test Sprinkler"
TEST_BRIDGE_DEVICE_ID = "bridge-456"

MOCK_DEVICES = [
    {
        "id": TEST_DEVICE_ID,
        "name": TEST_DEVICE_NAME,
        "type": "sprinkler_timer",
    },
    {
        "id": "device-789",
        "name": "Garden Sprinkler",
        "type": "sprinkler_timer",
    },
    {
        "id": TEST_BRIDGE_DEVICE_ID,
        "name": "Bridge Device",
        "type": DEVICE_BRIDGE,
    },
]


def client_whose_devices_raise(err: Exception) -> MagicMock:
    """Mock a BHyve client whose device list raises err."""
    client = MagicMock()

    async def devices_property() -> list[dict[str, str]]:
        raise err

    type(client).devices = property(lambda _: devices_property())
    return client


@pytest.fixture
def mock_bhyve_client() -> MagicMock:
    """Mock BHyve client."""
    client = MagicMock()
    client.login = AsyncMock(return_value=True)

    # Mock async properties - these need to be coroutines that can be awaited
    async def devices_property() -> list[dict[str, str]]:
        return MOCK_DEVICES

    async def timer_programs_property() -> list:
        return []

    # Set the properties to return the coroutines
    type(client).devices = property(lambda _: devices_property())
    type(client).timer_programs = property(lambda _: timer_programs_property())

    return client


class TestConfigFlow:
    """Test the config flow."""

    async def test_user_flow_success(
        self, hass: HomeAssistant, mock_bhyve_client: MagicMock
    ) -> None:
        """Test successful user flow."""
        with (
            patch(
                "custom_components.bhyve.config_flow.BHyveClient",
                return_value=mock_bhyve_client,
            ),
            patch.object(ConfigFlow, "async_set_unique_id"),
            patch.object(ConfigFlow, "_abort_if_unique_id_configured"),
        ):
            flow = ConfigFlow()
            flow.hass = hass

            # Test user step form
            result = await flow.async_step_user()
            assert result["type"] == data_entry_flow.FlowResultType.FORM
            assert result["step_id"] == "user"

            # Test user step with valid credentials
            result = await flow.async_step_user(
                {
                    CONF_USERNAME: TEST_USERNAME,
                    CONF_PASSWORD: TEST_PASSWORD,
                }
            )

            assert result["type"] == data_entry_flow.FlowResultType.FORM
            assert result["step_id"] == "device"

            # Test device selection step
            result = await flow.async_step_device(
                {CONF_DEVICES: [TEST_DEVICE_ID, "device-789"]}
            )

            assert result["type"] == data_entry_flow.FlowResultType.CREATE_ENTRY
            assert result["title"] == TEST_USERNAME
            assert result["data"] == {
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: TEST_PASSWORD,
            }
            assert result["options"] == {CONF_DEVICES: [TEST_DEVICE_ID, "device-789"]}

    async def test_user_flow_invalid_credentials(self, hass: HomeAssistant) -> None:
        """Test user flow with invalid credentials."""
        mock_client = MagicMock()
        mock_client.login = AsyncMock(
            side_effect=AuthenticationError("Invalid credentials")
        )

        with patch(
            "custom_components.bhyve.config_flow.BHyveClient",
            return_value=mock_client,
        ):
            flow = ConfigFlow()
            flow.hass = hass

            result = await flow.async_step_user(
                {
                    CONF_USERNAME: TEST_USERNAME,
                    CONF_PASSWORD: "wrong_password",
                }
            )

            assert result["type"] == data_entry_flow.FlowResultType.FORM
            assert result["step_id"] == "user"
            assert result["errors"] == {"base": "invalid_auth"}

    async def test_user_flow_connection_error(self, hass: HomeAssistant) -> None:
        """Test user flow with connection error."""
        mock_client = MagicMock()
        mock_client.login = AsyncMock(side_effect=Exception("Connection failed"))

        with patch(
            "custom_components.bhyve.config_flow.BHyveClient",
            return_value=mock_client,
        ):
            flow = ConfigFlow()
            flow.hass = hass

            result = await flow.async_step_user(
                {
                    CONF_USERNAME: TEST_USERNAME,
                    CONF_PASSWORD: TEST_PASSWORD,
                }
            )

            assert result["type"] == data_entry_flow.FlowResultType.FORM
            assert result["step_id"] == "user"
            assert result["errors"] == {"base": "cannot_connect"}

    async def test_user_flow_show_form(self, hass: HomeAssistant) -> None:
        """Test user flow shows initial form."""
        flow = ConfigFlow()
        flow.hass = hass

        result = await flow.async_step_user()

        assert result["type"] == data_entry_flow.FlowResultType.FORM
        assert result["step_id"] == "user"
        assert result["errors"] is None

    async def test_device_step_filters_bridge_devices(
        self, hass: HomeAssistant, mock_bhyve_client: MagicMock
    ) -> None:
        """Test device step filters out bridge devices."""
        with patch(
            "custom_components.bhyve.config_flow.BHyveClient",
            return_value=mock_bhyve_client,
        ):
            flow = ConfigFlow()
            flow.hass = hass
            flow.devices = MOCK_DEVICES

            result = await flow.async_step_device()

            # Check that bridge device is filtered out in device options
            device_schema = result["data_schema"].schema[CONF_DEVICES]
            device_options = device_schema.options

            assert TEST_BRIDGE_DEVICE_ID not in device_options
            assert TEST_DEVICE_ID in device_options
            assert "device-789" in device_options

    async def test_unique_id_already_configured(
        self, hass: HomeAssistant, mock_bhyve_client: MagicMock
    ) -> None:
        """Test that duplicate entries are aborted."""
        with (
            patch(
                "custom_components.bhyve.config_flow.BHyveClient",
                return_value=mock_bhyve_client,
            ),
            patch.object(ConfigFlow, "_abort_if_unique_id_configured"),
        ):
            flow = ConfigFlow()
            flow.hass = hass

            # Mock setting unique id
            with patch.object(flow, "async_set_unique_id"):
                result = await flow.async_step_user(
                    {
                        CONF_USERNAME: TEST_USERNAME,
                        CONF_PASSWORD: TEST_PASSWORD,
                    }
                )

            assert result["type"] == data_entry_flow.FlowResultType.FORM
            assert result["step_id"] == "device"

    async def test_reauth_flow_success(
        self, hass: HomeAssistant, mock_bhyve_client: MagicMock
    ) -> None:
        """Test successful reauth flow."""
        with (
            patch(
                "custom_components.bhyve.config_flow.BHyveClient",
                return_value=mock_bhyve_client,
            ),
            patch.object(ConfigFlow, "async_set_unique_id") as mock_set_unique,
            patch("homeassistant.config_entries.ConfigEntries.async_update_entry"),
            patch("homeassistant.config_entries.ConfigEntries.async_reload"),
        ):
            flow = ConfigFlow()
            flow.hass = hass

            # Mock existing entry
            mock_entry = MagicMock()
            mock_set_unique.return_value = mock_entry

            # Start reauth with username
            result = await flow.async_step_reauth({CONF_USERNAME: TEST_USERNAME})

            assert result["type"] == data_entry_flow.FlowResultType.FORM
            assert result["step_id"] == "reauth"

            # Complete reauth with password
            result = await flow.async_step_reauth({CONF_PASSWORD: "new_password"})

            assert result["type"] == data_entry_flow.FlowResultType.ABORT
            assert result["reason"] == "reauth_successful"

    async def test_reauth_flow_invalid_auth(self, hass: HomeAssistant) -> None:
        """Test reauth flow with invalid auth."""
        mock_client = MagicMock()
        mock_client.login = AsyncMock(side_effect=AuthenticationError("Invalid"))

        with patch(
            "custom_components.bhyve.config_flow.BHyveClient",
            return_value=mock_client,
        ):
            flow = ConfigFlow()
            flow.hass = hass
            flow._reauth_username = TEST_USERNAME

            result = await flow.async_step_reauth({CONF_PASSWORD: "wrong_password"})

            assert result["type"] == data_entry_flow.FlowResultType.FORM
            assert result["step_id"] == "reauth"
            assert result["errors"] == {"base": "invalid_auth"}


@pytest.mark.usefixtures("enable_custom_integrations")
class TestOptionsFlow:
    """Test the options flow, opened the way Home Assistant opens it."""

    @staticmethod
    def loaded_entry(hass: HomeAssistant, client: MagicMock) -> MockConfigEntry:
        """Return a loaded account that uses the client."""
        entry = MockConfigEntry(domain=DOMAIN, options={CONF_DEVICES: [TEST_DEVICE_ID]})
        entry.add_to_hass(hass)
        entry.mock_state(hass, ConfigEntryState.LOADED)
        entry.runtime_data = BHyveData(
            client=client, coordinator=MagicMock(), devices=[]
        )
        return entry

    async def test_options_flow_success(
        self, hass: HomeAssistant, mock_bhyve_client: MagicMock
    ) -> None:
        """Picking other devices saves them and reloads the account."""
        entry = self.loaded_entry(hass, mock_bhyve_client)

        form = await hass.config_entries.options.async_init(entry.entry_id)

        assert form["type"] == data_entry_flow.FlowResultType.FORM
        assert form["step_id"] == "init"
        # The running client renews its own session; a login here would only
        # replace the live token.
        mock_bhyve_client.login.assert_not_awaited()

        with patch.object(hass.config_entries, "async_schedule_reload") as reload:
            result = await hass.config_entries.options.async_configure(
                form["flow_id"], {CONF_DEVICES: ["device-789"]}
            )

        assert result["type"] == data_entry_flow.FlowResultType.CREATE_ENTRY
        assert entry.options == {CONF_DEVICES: ["device-789"]}
        reload.assert_called_once_with(entry.entry_id)

    @pytest.mark.parametrize(
        ("error", "reason"),
        [
            (AuthenticationError("Invalid"), "invalid_auth"),
            (BHyveError("Connection failed"), "cannot_connect"),
            (TimeoutError(), "cannot_connect"),
        ],
    )
    async def test_options_flow_reports_errors(
        self, hass: HomeAssistant, error: Exception, reason: str
    ) -> None:
        """The flow says why it can't list the devices."""
        entry = self.loaded_entry(hass, client_whose_devices_raise(error))

        result = await hass.config_entries.options.async_init(entry.entry_id)

        assert result["type"] == data_entry_flow.FlowResultType.ABORT
        assert result["reason"] == reason

    async def test_options_flow_config_not_loaded(self, hass: HomeAssistant) -> None:
        """The flow stops when the account isn't loaded."""
        entry = MockConfigEntry(domain=DOMAIN)
        entry.add_to_hass(hass)

        result = await hass.config_entries.options.async_init(entry.entry_id)

        assert result["type"] == data_entry_flow.FlowResultType.ABORT
        assert result["reason"] == "unknown"

    async def test_options_flow_filters_devices(
        self, hass: HomeAssistant, mock_bhyve_client: MagicMock
    ) -> None:
        """Hubs aren't offered, and a device that is gone isn't ticked."""
        entry = self.loaded_entry(hass, mock_bhyve_client)
        hass.config_entries.async_update_entry(
            entry, options={CONF_DEVICES: [TEST_DEVICE_ID, "gone"]}
        )

        result = await hass.config_entries.options.async_init(entry.entry_id)

        [(field, choices)] = result["data_schema"].schema.items()
        assert set(choices.options) == {TEST_DEVICE_ID, "device-789"}
        assert field.default() == [TEST_DEVICE_ID]


class TestConfigFlowHelpers:
    """Test config flow helper methods."""

    async def test_async_auth_helper_success(
        self, hass: HomeAssistant, mock_bhyve_client: MagicMock
    ) -> None:
        """Test async_auth helper with successful authentication."""
        with patch(
            "custom_components.bhyve.config_flow.BHyveClient",
            return_value=mock_bhyve_client,
        ):
            flow = ConfigFlow()
            flow.hass = hass

            user_input = {
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: TEST_PASSWORD,
            }

            result = await flow.async_auth(user_input)

            assert result is None
            assert flow.client is not None

    async def test_async_auth_helper_invalid_auth(self, hass: HomeAssistant) -> None:
        """Test async_auth helper with invalid authentication."""
        mock_client = MagicMock()
        mock_client.login = AsyncMock(side_effect=AuthenticationError("Invalid"))

        with patch(
            "custom_components.bhyve.config_flow.BHyveClient",
            return_value=mock_client,
        ):
            flow = ConfigFlow()
            flow.hass = hass

            user_input = {
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: "wrong_password",
            }

            result = await flow.async_auth(user_input)

            assert result == {"base": "invalid_auth"}

    async def test_async_auth_helper_connection_error(
        self, hass: HomeAssistant
    ) -> None:
        """Test async_auth helper with connection error."""
        mock_client = MagicMock()
        mock_client.login = AsyncMock(side_effect=Exception("Connection failed"))

        with patch(
            "custom_components.bhyve.config_flow.BHyveClient",
            return_value=mock_client,
        ):
            flow = ConfigFlow()
            flow.hass = hass

            user_input = {
                CONF_USERNAME: TEST_USERNAME,
                CONF_PASSWORD: TEST_PASSWORD,
            }

            result = await flow.async_auth(user_input)

            assert result == {"base": "cannot_connect"}

    async def test_async_get_options_flow(self) -> None:
        """Test async_get_options_flow static method."""
        mock_entry = MagicMock()

        with patch(
            "custom_components.bhyve.config_flow.BhyveOptionsFlowHandler"
        ) as mock_handler:
            ConfigFlow.async_get_options_flow(mock_entry)
            mock_handler.assert_called_once_with()
