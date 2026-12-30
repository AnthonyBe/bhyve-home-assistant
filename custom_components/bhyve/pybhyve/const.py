"""Define constants for the BHyve component."""

API_HOST = "https://api.orbitbhyve.com"
WEB_HOST = "https://techsupport.orbitbhyve.com"
WS_HOST = "wss://api.orbitbhyve.com/v1/events"

LOGIN_PATH = "/v1/session"
DEVICES_PATH = "/v1/devices"
DEVICE_HISTORY_PATH = "/v1/watering_events/{}"
TIMER_PROGRAMS_PATH = "/v1/sprinkler_timer_programs"
LANDSCAPE_DESCRIPTIONS_PATH = "/v1/landscape_descriptions"

# Requests closer together than this share one answer. Keep it well under the
# coordinator's 5 minutes, or a poll that comes slightly early is skipped.
API_POLL_PERIOD = 240
# Soil and sprinkler settings only change when someone edits them. Just under an
# hour, so the twelfth poll fetches them even when it's slightly early.
LANDSCAPE_POLL_PERIOD = 3540

# Keys whose values say who or where the user is, or identify their hardware.
# Device, zone and program ids stay, as they tie the data together.
TO_REDACT = {
    "address",
    "device_gateway_topic",
    "email",
    "et_id",
    "full_location",
    "image_url",
    "location",
    "location_name",
    "mac_address",
    "mesh_id",
    "notes",
    "orbit_api_key",
    "orbit_session_token",
    "password",
    "reference",
    "smart_watering_device_group_id",
    "user_id",
    "weather_forecast_location_id",
    "weather_station_id",
    "zip_code",
}
