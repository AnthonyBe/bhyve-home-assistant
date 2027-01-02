# Changelog

This version is a fork of [sebr/bhyve-home-assistant](https://github.com/sebr/bhyve-home-assistant). Its earlier changes are in [sebr's release notes](https://github.com/sebr/bhyve-home-assistant/releases).

## 4.2.0-beta4

- A command is no longer lost without telling you when the connection to B-hyve has died. Home Assistant showed it as done, such as a valve that opened and closed again after 30 seconds without any water, and a stop could be lost the same way. Each command now waits until B-hyve's server has it, which normally takes a moment. If the connection has died, the command is sent again on a new one, or fails with an error within 20 seconds. A command sent while reconnecting waits for the connection too, and a stop always wins over an older start that is still waiting
- The smart watering switch follows the zone's setting in the B-hyve app. After you turned it off there, the switch went back to on within 5 minutes. On a timer with several zones, each zone's switch now shows its own setting
- Turning smart watering on for a zone that was turned off in the B-hyve app now shows an error that says to turn it on there. The switch used to go back to off without saying why. An automation stops at the error unless the step has `continue_on_error: true`, and the setting for the whole timer is still turned on
- Turning smart watering off and on again in Home Assistant normally shows the right state for all of the timer's zones within seconds. It could take up to 5 minutes
- Next watering is `unknown` after smart watering is turned off and nothing else is scheduled. It kept showing the old time
- Next watering still shows during a rain delay if the watering comes after it, as in the B-hyve app
- Next watering is right in the hour when the clocks go back. It could show a watering that had just passed, or hide the next one
- The README explains how quickly changes in the B-hyve app show in Home Assistant, and that the app may not save a change until you leave the page
- Help links, bug reports and the install guide now point to this fork, with steps for switching from sebr's version. Switching in the Marketplace means signing in and choosing your devices again
- B-hyve's actions now fail with a clear error when they can't do what was asked: an entity that isn't found or doesn't support the action, a zone without smart watering or landscape settings, or a program B-hyve no longer returns. Except for `update_program`, these were only logged or ignored. An automation stops at such an error unless the step has `continue_on_error: true`, so check any that relied on it
- Turning a program on or off, or changing it, fails when B-hyve no longer returns the program. It used to send B-hyve only the changed setting
- A valve notices smart watering being turned on or off in the B-hyve app without a restart
- `update_program` still fails if one of its entities is wrong, but now updates the other programs first
- `start_watering` and `set_manual_preset_runtime` now refuse more than 1440 minutes, and `set_smart_watering_soil_moisture` more than 100%. Larger numbers were sent to B-hyve. They always stop an automation, whatever `continue_on_error` says
- B-hyve's actions now refuse users who aren't allowed to control the entity
- B-hyve's actions have proper fields in the automation editor, and automations that use them no longer report an unknown action when Home Assistant starts while B-hyve can't be reached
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

The last version from sebr/bhyve-home-assistant that this one is based on. If you come from 4.1.3, you get these changes of sebr's too:

- Logging in works with the renamed login token that Orbit now sends, and an expired login is renewed by itself instead of asking you to sign in again
- A command that can't be sent, for example while B-hyve is disconnected, now fails with an error. It used to be dropped with only a warning in the log, so an automation carried on as if it had worked
- The state and mode are right after watering. They could show "off" for up to five minutes
- A program deleted in the B-hyve app also removes its switch, straight away or at the next restart. If you delete a timer's only program while Home Assistant isn't running or connected to B-hyve, its switch stays and you can delete it yourself
- A rain delay shows the right start time as soon as it is set
- A connection that has silently died is noticed and replaced
