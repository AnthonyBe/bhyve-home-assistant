# Changelog

This version is a fork of [sebr/bhyve-home-assistant](https://github.com/sebr/bhyve-home-assistant). Its earlier changes are in [sebr's release notes](https://github.com/sebr/bhyve-home-assistant/releases).

## Unreleased

- If there is no internet or DNS when Home Assistant starts, the integration tries again by itself. It used to fail until you reloaded it
- Changing a program or smart watering while offline shows an error that says why, instead of "unknown error"
- Adding an account shows "cannot connect" when Orbit accepts the login but doesn't return the devices, so you can try again
- Stop the three `DeviceInfo` warnings at startup on Home Assistant 2026.12, where reading device info like a dictionary is deprecated (it stops working in 2027.12)

## 4.1.4-beta1

- The last version from sebr/bhyve-home-assistant that this one is based on
