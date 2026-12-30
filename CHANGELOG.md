# Changelog

This version is a fork of [sebr/bhyve-home-assistant](https://github.com/sebr/bhyve-home-assistant). Its earlier changes are in [sebr's release notes](https://github.com/sebr/bhyve-home-assistant/releases).

## Unreleased

- Home Assistant 2026.11 or newer is now required. The minimum was listed as 2025.1, which the integration no longer worked on
- The diagnostics download no longer shows your postcode, account ID, device MAC addresses, notes, or the codes that link your devices to their hub and weather station. The names and IDs of your devices, zones and programs still show, because they are needed to find a fault. If you posted diagnostics from an older version, you may want to edit it
- Debug logs hide the same details, and opening the options no longer logs your devices with their address. The integration's own warning about a failed login no longer includes your email address, but Home Assistant's still does, because the account is named after it
- Every 5-minute poll now fetches new data. One that came a fraction early was skipped, so changes could take 10 minutes to show
- Fewer requests to Orbit: soil and sprinkler settings are fetched hourly instead of every 5 minutes. A sprinkler type or landscape picture you change in the B-hyve app can take up to an hour to show
- Setting the soil moisture always works out the level from your current soil settings. It could use ones up to 5 minutes old
- If there is no internet or DNS when Home Assistant starts, the integration tries again by itself. It used to fail until you reloaded it
- Changing a program or smart watering while offline shows an error that says why, instead of "unknown error"
- Adding an account shows "cannot connect" when Orbit accepts the login but doesn't return the devices, so you can try again
- Unloading or reloading the integration while it connects no longer leaves a second connection running in the background
- A message from Orbit that can't be read is skipped, instead of dropping the connection
- Shutting down Home Assistant no longer logs a "Websocket is stopped" warning
- Stop the three `DeviceInfo` warnings at startup on Home Assistant 2026.12, where reading device info like a dictionary is deprecated (it stops working in 2027.12)

## 4.1.4-beta1

- The last version from sebr/bhyve-home-assistant that this one is based on
