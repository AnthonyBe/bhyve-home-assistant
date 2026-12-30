# Changelog

This version is a fork of [sebr/bhyve-home-assistant](https://github.com/sebr/bhyve-home-assistant). Its earlier changes are in [sebr's release notes](https://github.com/sebr/bhyve-home-assistant/releases).

## Unreleased

- The diagnostics download no longer shows your postcode, account ID, device MAC addresses and notes, or the IDs of your hub and weather data. If you posted diagnostics from an older version, you may want to edit it
- Debug logs hide the same details, and opening the options no longer logs your devices with their address. The integration's own warning about a failed login no longer includes your email address, but Home Assistant's still does, because the account is named after it
- If there is no internet or DNS when Home Assistant starts, the integration tries again by itself. It used to fail until you reloaded it
- Changing a program or smart watering while offline shows an error that says why, instead of "unknown error"
- Adding an account shows "cannot connect" when Orbit accepts the login but doesn't return the devices, so you can try again
- Unloading or reloading the integration while it connects no longer leaves a second connection running in the background
- A message from Orbit that can't be read is skipped, instead of dropping the connection
- Shutting down Home Assistant no longer logs a "Websocket is stopped" warning
- Stop the three `DeviceInfo` warnings at startup on Home Assistant 2026.12, where reading device info like a dictionary is deprecated (it stops working in 2027.12)

## 4.1.4-beta1

- The last version from sebr/bhyve-home-assistant that this one is based on
