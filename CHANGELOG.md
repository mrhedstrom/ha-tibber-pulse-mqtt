# Changelog

## [0.7.0] - future release

Holiday update! This release focused on reaching the Home Assistant integration quality scale **Gold**: automated tests for every module, diagnostics, translated errors, Repairs and documentation of supported devices, functions and known limitations. Home Assistant does not verify the level for custom integrations.

### Before you update
- **Home Assistant 2026.11 or later is required.** Repairs notices now belong to the integration entry: they are hidden while it is disabled and removed with it, and notices about Tibber Cloud forwarding also with the forwarding.
- **Sensors now show unavailable when data stops**, instead of keeping their last value for ever: those of a Pulse that has been silent for 10 minutes, or of every Pulse when the connection to the MQTT broker is lost. They are available again with the next message. Automations and statistics that assumed the last value stays will now see `unavailable`.
- **The MQTT connection is now changed with Reconfigure** in the menu of the entry, and a new connection is tested before it is saved. **Configure** now only holds the debug logging and raw data capture settings. Existing entries are moved over automatically.
- **Reactive power and energy sensors are disabled by default for new installations**, since few users need them; enable them on the device page if you do. They are now reactive sensors in Home Assistant, so they can be shown in other units, such as kvar. Sensors you already have stay as they are, and their statistics continue.
- Reminder: before you add Tibber Cloud forwarding for a Pulse, remove any existing MQTT bridge for the same Pulse. Both use the same Tibber client ID, so the connection keeps dropping if both run.

### Added
- A Pulse you no longer have can be deleted with **Delete** on its device page. The delete is refused, with the reason, while the Pulse has Tibber Cloud forwarding or has sent data within the last minute. Pulse devices are never removed automatically. See [**Removing a Pulse**](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt#removing-a-pulse).
- **Download diagnostics** on the integration entry and on each Pulse device gives a file with firmware, model, sensors and decoding counters, without the broker login, Pulse ID, Tibber Cloud thing name, Wi-Fi details or meter serial numbers. When you report a problem, a raw capture is still the most important thing to attach, since it holds the messages the Pulse actually sent; the diagnostics file is a complement to it. See [**Diagnostics**](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt#diagnostics).
- Safer setup of an external MQTT broker: the connection is tested before it is saved, and a wrong host, port, TLS setting or password is shown in the dialog. A rejected username or password later opens the **Reauthenticate** dialog. The same broker and topic can no longer be added twice, including a wildcard topic that contains another; existing entries are not changed.
- **Pulse settings** for a Pulse that listens on another topic than `tibber-pulse-<your device id>/receive` (`mqtt_topic_sub` on its setup page). Tibber Cloud forwarding then delivers firmware updates and commands from Tibber Cloud to that topic; before, they only reached a Pulse that used the standard topic. The topic is tested by asking the Pulse for its status before it is saved. See [**Pulse settings**](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt#pulse-settings).
- After every start, each Pulse is asked once for its status on the topic it should listen on. A Pulse on the standard `tibber-pulse-…/publish` topic answers with a STATUS message, so its sensors are back within seconds after a restart instead of up to two minutes. A Pulse that does not answer gets the Repairs notice **Pulse … does not answer commands**, where you can enter and test its topic or ignore the notice. Other devices on the broker are never sent the command. See [**Asking a Pulse for its status**](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/blob/main/docs/data-update.md#asking-a-pulse-for-its-status).
- The buttons **Restart Pulse** and **Request status**, on the device page of every Pulse that answers commands. See [**Buttons**](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/blob/main/docs/supported-functions.md#buttons).
- **Faster updates by turning off batching.** A Pulse normally collects several meter readings and sends them in one message. The new **Batching** list turns that on or off or pauses it for a while, so that each reading arrives at once. If your meter sends data every second, the sensors can then update every second instead of about every ten seconds. Use it, for example, to see at once what an appliance draws, or to let EV charger load balancing react sooner. The list also shows when the Tibber app has paused batching and until when, and **Batching pause length**, disabled by default, sets how long your own pauses last. Batching stays on until you change it. Leave batching on for a Pulse with Tibber Cloud forwarding. Not yet tested on a Pulse HAN. See [**Batching**](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/blob/main/docs/supported-functions.md#batching).
- A **Compression (restarts Pulse)** switch for a Pulse P1, which turns compression of the data the Pulse sends on or off. It is disabled by default because there is little use for it: the sensors are the same either way. **Every change restarts the Pulse.** See [**Compression**](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/blob/main/docs/supported-functions.md#compression).
- With debug logging on, the messages Tibber Cloud sends to a forwarded Pulse are written to the log. See [**See what Tibber Cloud sends to a Pulse**](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/blob/main/docs/troubleshooting.md#see-what-tibber-cloud-sends-to-a-pulse).
- A blueprint for EV charger load balancing, which keeps the house and the car within the main fuse. See [**EV charger load balancing**](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/blob/main/docs/ev-charger-load-balancing.md).

### Documentation
- New pages: [**Use cases**](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/blob/main/docs/use-cases.md), [**Supported devices**](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/blob/main/docs/supported-devices.md), [**Supported functions**](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/blob/main/docs/supported-functions.md), [**How data is updated**](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/blob/main/docs/data-update.md), [**Known limitations**](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/blob/main/docs/known-limitations.md), [**Troubleshooting**](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/blob/main/docs/troubleshooting.md), [**Automation examples**](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/blob/main/docs/automation-examples.md) and [**Pulse commands**](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/blob/main/docs/pulse-commands.md), which lists the undocumented commands a Pulse accepts on its receive topic, such as `status` and `reboot`. Many Pulse variants and meters that are not tested yet still work; share a raw capture to get yours officially supported and added to the automated tests.

### Changed
- **Smaller database.** When a Pulse sends several meter readings in one message, each sensor now gets only the latest one. In our captures this gives 85 % fewer history rows for a Pulse P1 with a meter that sends every second, 37–50 % for a Pulse HAN with several readings per message and 12–16 % for a Pulse P1 with a meter that sends every 10 seconds. Before, all readings were saved at the time the message arrived, which was the wrong time for all but the last. If you want every reading at the right time, set the new **Batching** list to **Off**; the database then grows faster. With batching on, a short peak between two messages, up to about ten seconds, is no longer seen by the history, statistics or automations; energy totals are not affected. See [**History and database size**](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/blob/main/docs/data-update.md#history-and-database-size).
- Readings of oil and compressed air meters on M-Bus are now volume sensors, and grid frequency is now a frequency sensor, so they can be shown in other units, such as liters or kHz.
- Sensors without a standard icon, such as grid frequency, reactive power, power failures, voltage sags and swells and meter messages, now have icons of their own, and the Tibber Cloud connection sensor shows its state with its icon. A sensor for an unknown OBIS code has an icon and is named after the code, for example "OBIS 1-0:99.99.0".
- The Pulse device shows the hardware revision of the Pulse as its hardware version, and a Pulse HAN is listed as "Pulse" when you add forwarding instead of by its revision, such as "F". The meter serial number is no longer stored as a connection of the Pulse device, but is still shown as a sensor attribute; existing devices are cleaned up automatically.
- More of the integration is in your language: every field in the setup, options, reauthentication and forwarding dialogs has a help text, and errors from setup, the forwarding switch and Repairs dialogs are translated.
- The integration no longer needs the protobuf package, so a protobuf version that does not match can no longer stop it from starting.
- Raw captures and diagnostics now keep the `mdb`, `bdtl` and `mdb_zlib` fields of the STATUS message, which show whether the Pulse batches its data, how long batching is paused and whether batched data is compressed.

### Fixed
- A Pulse P1 with compression turned off (`compression:0`) is now read. Before, its sensors stopped updating as soon as the Pulse started batching its data.
- If the MQTT integration or the external broker is not available when Home Assistant starts, setup is retried automatically. The integration waits up to 10 seconds for the broker to accept the connection, instead of showing as loaded without any data, and shows the reason on the integration card.
- The answer of a Pulse when batching is paused or resumed, for example by the Tibber app, is no longer counted as a message that could not be decoded.
- A Pulse HAN sensor could show the second latest reading when the meter sent exactly the same data twice in one message with another reading in between.
- An unexpected error while testing a Tibber Cloud certificate or an external broker connection no longer stops the dialog. It shows an error and lets you try again, and the files being tested are removed. The details are written to the Home Assistant log.
- **Save sanitized raw MQTT data for sharing** is now turned off when you finish the capture in Repairs, also when it was turned on in the setup dialog. Before, such a setting stayed on and a new capture started after the next restart.
- Repairs about a hub, such as "Pulse can be forwarded to Tibber Cloud", are now removed together with the hub, also those an earlier version left behind.
- When two entries receive the same Pulse, the second no longer tries to create sensors the first already has. Instead of an error per sensor there is one warning per Pulse.

## [0.6.3]

### Fixed
- A Pulse KM that sends its ID as `id` (lowercase) in the STATUS message now gets its device and sensors created. Before, the readings were decoded but no device or entities appeared, and nothing was logged. STATUS fields such as the ID, hardware model and build are now read regardless of upper or lower case. Reported in issues #75 and #76
- Raw captures now keep the `product` and `esp_version` fields of the STATUS message, which help when troubleshooting a Pulse.
- A Pulse that reports no `hwmodel`, such as the Pulse KM, now gets its device model from the `product` field of the STATUS message instead of the generic name **Pulse**. Capture files are named after it too.

## [0.6.2]

### Fixed
- The Repairs notices for a discovered Pulse, old raw captures and an expiring Tibber Cloud certificate (the early warning) now have an **Ignore** choice inside the repair dialog. Home Assistant hides its own Ignore button for repairs with a fix flow, so these could not be dismissed without pasting credentials, deleting files or replacing the certificate. Opening an ignored notice offers **Stop ignoring**. Thanks @mattiaspilroth for PR #72.

## [0.6.1]

### Fixed
- A working meter is no longer reported as "not yet supported" because the Pulse itself publishes plain-text messages such as `Debug: No HAN data`, `Debug: Reboot reason 7` or `Hello`. These messages are now ignored for the decode statistics and, when debug logging is enabled, written to the log with a note that they come from the Pulse and not from the integration. If you already got the repair, you can dismiss it. Reported in issue #69

## [0.6.0]
<!-- Add sections for new features, fixes, and improvements -->

### Breaking Changes

- The DSMR version (`1-3:0.2.8`) that P1 meters report is now the `dsmr_version` attribute instead of a sensor. An existing DSMR version sensor becomes unavailable after upgrading and can be deleted. Dashboards, automations or templates that use it must read the attribute instead.

### Added
- Sub-meters connected over M-Bus, such as a gas, water or heat meter on a Dutch P1 meter, are now supported. The sensor is named after the kind of meter (for example **Total gas**), gets the matching device class and uses the unit the meter reports, so it works in the Energy dashboard. Oil, electricity, gas, heat, water, cooling and other common meter types are recognized; any other gets **Meter reading (channel n)**. The meter's identifier is shown as an attribute named after its type, for example `gas_meter_serial`.
- Power failure sensors for P1 meters that report them: the number of long and short power failures, voltage sags and swells per phase, and a **Power failure log** whose `events` attribute lists when the latest long failures ended and how long they lasted. The L2 and L3 sensors are not yet verified with a real meter.
- A **Current tariff** sensor for P1 meters that report it, so the tariff can be used in automations.

### Changed
- The identifier of an M-Bus sub-meter no longer replaces the `meter_serial` attribute of the electricity meter. It is shown as `<type>_meter_serial` instead, or `mbus_meter_serial` if the type is unknown.
- The tariff sensor, if you already had it, now has the name **Current tariff** and shows `1` instead of `1.0`.

### Fixed
- Long numeric identifiers, such as the identifier of an M-Bus sub-meter, are no longer rounded.
- Readings from meters connected to the electricity meter over M-Bus, such as a gas meter on a Dutch P1 meter, now show the meter reading instead of the timestamp of the reading. Reported in issue #51
- Repairs no longer cause a deprecation warning in the Home Assistant log and keep working in Home Assistant 2027.12 and later. Reported in issue #61

## [0.5.0]

### ⚠️ Important if you use a Mosquitto (or other broker) bridge to Tibber Cloud
> [!IMPORTANT]
> The new built-in Tibber Cloud forwarding replaces an external MQTT bridge (for example `bridge.conf` in Mosquitto).
> **If you enable built-in forwarding for a Pulse, you must first remove the existing bridge for that Pulse.**
> The bridge and the built-in forwarding use the same Tibber client ID, so if both run at the same time Tibber Cloud keeps disconnecting one of them. The connection then drops over and over and the Tibber app may stop receiving data.
>
> 1. Remove the `connection bridge-to-tibber` section (or the whole `bridge.conf`) from your broker configuration.
> 2. Restart the broker.
> 3. Add Tibber Cloud forwarding for the Pulse in the integration.
>
> If you do not enable built-in forwarding, your existing bridge keeps working exactly as before.

### Added
- Optional built-in Tibber Cloud forwarding per Pulse, so the Tibber app, firmware updates and Tibber cloud features keep working without a broker bridge. Go to **Settings → Devices & services → Tibber Pulse MQTT → Add Tibber Cloud forwarding**, pick the Pulse and paste the `certificate` and `private_key` values from the Pulse setup page. It works with any MQTT broker (Mosquitto, EMQX, HiveMQ and others), and each Pulse is forwarded separately.
- The connection to Tibber Cloud is tested before anything is saved, and the dialog explains what is wrong, for example a certificate that has expired or a key that does not belong to the certificate.
- Advanced settings (CA certificate, topics, address, port and TLS version) are collapsed by default. The defaults match the documented Mosquitto bridge, and the CA certificate Tibber uses is included.
- To replace a certificate later, reconfigure the forwarding from the integration page. Leave the certificate and key empty to only change the settings.
- The certificates are stored in Home Assistant's `.storage` folder, so they are included in backups, and they are removed when the forwarding is removed.
- Each forwarded Pulse gets a diagnostic sensor, **Tibber Cloud connection**, that shows whether it is connected, and a switch, **Tibber Cloud forwarding**, that turns the forwarding off and on. The switch keeps its position after a restart.
- A Repairs notification appears when a certificate is about to expire (30 and 7 days before), has expired, cannot be read, or is rejected by Tibber Cloud. Open it, paste the new `certificate` and `private_key`, and they are tested before they replace the old ones.
- A Repairs notification appears if the connection to Tibber Cloud keeps dropping, which is usually caused by an old bridge that is still running. Remove the bridge and confirm, and forwarding restarts.
- When a new Pulse is found, a one-time Repairs notification offers to set up forwarding for it. If you ignore it, it does not come back.
- After forwarding is set up it can take a few minutes before the Pulse shows data in the Tibber app. While the Pulse points to your local broker without forwarding, the Tibber app shows no new data. This is expected.

### Fixed
- Raw captures now also redact meter identifiers reported by devices connected to the meter on other channels, such as the serial number of a gas meter (`0-1:96.1.0`). Previously these were only redacted on channel 0.
- Decode every frame in repeated protobuf payload fields and support single-phase Kaifa `KFM_001` List 2 measurements. Reported in issue #53
- Fixed excessive Home Assistant Recorder database growth caused by frequent metadata and telemetry updates, reducing unnecessary state and attribute records. Thanks @vsilvar for PR #52
- Increased the number of raw capture samples required before triggering the OBIS decoding repair message from 5 to 20, improving decoding reliability and reducing false positives. A false positive was reported in issue #54.

### Changed
- The README now describes the built-in forwarding, with the certificate extraction as its own optional chapter. The Mosquitto bridge instructions have moved to `docs/legacy-mosquitto-bridge.md` for reference.
- The raw capture help text now warns that unreadable payloads are left unchanged and may contain identifiers such as the meter ID.
- Refactored DLMS parsing to use shared OBIS metadata and registered positional layouts while preserving existing sensor unique IDs.
- Updated installation instructions to reflect that the integration is now a HA Marketplace integration.

## [0.4.7]

### Added
- Added support for flat DLMS structure meters, e.g. `Kamstrup_V0001`. #37
- Added support for multiple channel meters.

### Fixed
- Improved compatibility with forwarded MQTT topics.
- Added translations for Message and Message code OBIS values (0-0:96.13.0 and 0-0:96.13.1) in all supported languages.

### Changed
- Expanded automated testing with Aidon 6534 and Kamstrup V0001 meter captures to help ensure continued meter support in future releases.
- Added OBIS metadata validation to the automated test suite to help prevent decoding regressions.

### Thanks
- Thanks to @supermania for the Kamstrup flat DLMS structure implementation.

## [0.4.6]

### Breaking Changes

- The following OBIS values are now exposed as device attributes instead of sensor entities:
  - `0-0:1.0.0` (Date/Time)
  - `0-0:96.1.0` (Serial Number)
  - `0-0:96.1.1` (Meter ID)
  - `0-0:96.1.7` (Meter Type)
  - `0-0:42.0.0` (Alternative ID)

- Existing entities for these OBIS values will become unavailable after upgrading. Users with dashboards, automations, templates, or other references to these entities must update their configuration accordingly.

### New

- Added automatic detection of unsupported meters.
- Added automatic collection of local diagnostic captures when an unsupported meter is detected.
- Added Repairs that make it easy to:
  - Download diagnostic captures
  - Read documentation
  - Create a pre-filled GitHub issue from data collected in the diagnostic capture
  - When repair is marked as fixed, the local diagnostic capture is deleted and raw captures are disabled.
- Added support for collecting diagnostic captures even from devices that do not provide status messages.
- Added new repair type to clean up old local diagnostic captures that are no longer needed.

> [!NOTE]
> Diagnostic data is never shared automatically. Capture files are stored locally in Home Assistant and are only shared if you explicitly choose to download and attach them to a GitHub issue.

### Improvements

- Reduced the number of entities created per device.
- Reduced unnecessary database growth and history updates caused by date/time, identifier and metadata-only values.
- Improved the workflow for reporting unsupported meters and sharing diagnostic captures.
- Diagnostic capture files remain updated while data is being collected, making it easier to gather useful troubleshooting information before submitting a report.

### Fixes

- Fixed downloading of updated diagnostic captures by preventing stale cached files from being served.

## [0.4.5]
### Added
- Decode the hourly Kaifa HAN list (18 members), adding cumulative import/export energy sensors for 3-phase Kaifa meters. Thanks @sailedev for the PR. (#38)
- Added a raw capture fixture from a Kaifa MA304H3E (Pulse HAN), including an hourly list. Thanks @sailedev for the PR. (#38)

## [0.4.4]
### Fixed
- Distribute releases as HACS zip asset. Thanks @tingdahl for the fix. (#29)

## [0.4.3]
### Fixed
- Sanitize and append subsequent STATUS messages in the same raw capture file, consistently pseudonymizing device IDs and redacting sensitive STATUS fields.
- Limit each raw capture to 100 MQTT messages total, counting STATUS and data messages together and preserving their arrival order.

### Added
- Test both status first and data first messages scenarios with all fixtures.

## [0.4.2]
### Fixed
- Fix sensor creation failures when decoded OBIS updates are scheduled from worker threads; route meter ID, unit, and sensor updates through the thread-safe event-loop helper. (#23)
- Fix thread safety on shutdown and reload to prevent race conditions and exceptions during Home Assistant stop/unload in DLSM/COSEM parser. Thanks @kornelione for the fix. (#18)
- Fix energy spikes due to a unit race condition on boot. The very first OBIS frame was being processed before the raw units map was populated in some cases. Thanks @tingdahl for the fix. (#21)

### Added
- Parse raw HDLC/DLMS frames with positional mapping for Kamstrup HAN meters. Thanks @omBratteng for the PR.
- Added automated pytest coverage for replaying raw MQTT captures through the dispatcher without running Home Assistant.
- Added a GitHub Actions workflow to run the test suite on pushes and pull requests.
- Raw capture fixtures can now be used to verify support for real-world meter and device payloads, including devices not yet supported by the integration.
- Raw capture begins after STATUS and four data messages and continues collecting up to 100 data messages; fixture tests validate decoding across the complete captured sample.

### Raw capture fixtures
- We welcome as many reviewed raw MQTT examples as users can safely share across all supported devices, meters, and firmware versions. These fixtures help expand device support and catch regressions. See the README's [**Sharing raw device data**](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt#sharing-raw-device-data) section for capture, review, and issue-submission instructions.


## [0.4.1]
### Fixed
- Skip state writes for disabled Home Assistant entities.
  - Prevents warnings caused by updates being sent to entities that are disabled in Home Assistant.
  - Adds an early guard in `_schedule_state_write`, covering updates triggered by `set_state`, `set_status`, and `set_meter_id`.
- Added support for Tibber Pulse P1 devices that split a single Zlib stream across multiple protobuf Field-2 entries.
  - Reconstructs and decompresses multi-chunk streams before OBIS decoding.
  - Resolves decode failures and OBIS parsing errors on affected Pulse P1 devices.
  - Automatically activates only when multiple compressed fragments are detected, preserving existing behavior for single-chunk devices.

### Thanks
- Thanks to @db-EV for the multi-chunk implementation.

## [0.4.0]
### Added
- Initial DLMS/COSEM (HAN) support.
  - Supports Tibber Pulse HAN meters (e.g. Aidon V2).
  - Adds a new decoding path for DLMS/COSEM DataNotification messages.
  - Enables extraction of OBIS values including scaler and unit handling.

### Changed
- Decoder pipeline extended to support multiple data formats (P1 and HAN).

### Thanks
- Thanks to @JBerts for the DLMS/COSEM implementation.

### Testing
- Verified with P1 devices without regressions.

## [0.3.3]
### Fixed
- Fixed External MQTT connection crashes with
  `OSError: Int or String expected` caused by invalid or improperly saved
  host/port values. (#9)
- Fixed crash when receiving MQTT messages due to callbacks being handled
  from the MQTT thread instead of the Home Assistant event loop.

### Improved
- MQTT host is now validated and normalized before connecting.
- MQTT port is now safely converted to an integer (handles values like `1883.0`).
- ExternalMQTTClient now correctly uses the Home Assistant event loop when
  dispatching incoming messages.

## [0.3.2]
### Changed
- Documentation updates only
  - Updated HACS installation instructions now that the integration is an official HACS repository
  - Added detailed, self-contained instructions for configuring Tibber Pulse and bridging MQTT traffic to Tibber Cloud

> Note: This release contains documentation changes only. No code changes.

## [0.3.1]
### Fixed
- HACS country removed.

## [0.3.0]
### Added
- New Tibber Pulse icons for Home Assistant Brands integration.
- Extended MQTT `+` wildcard support with regex-based filtering for embedded wildcard patterns.
- Added full Finnish (Suomi) translation.

### Changed
- UI precision settings migrated to OBIS metadata database.
- Translations refactored to use Home Assistant’s native translation system.
  - Removed custom language selection from config flow.
- Updated `requirements.txt` to align with HA 2026.3.0 Brand icon requirements.

### Improved
- mqtt_client: Improved error handling and added shared helper utilities.
- Deterministic sensor registry retrieval order for stable entity creation/update.
- Converted sensor creation/update pipeline to full async to align with HA best practices.
  - Introduced `asyncio.Lock` for thread-safe entity updates.
  - All external-thread calls now properly scheduled via `loop.call_soon_threadsafe`.
- **Async lifecycle & shutdown:**
  - `coordinator.py`: Robust HA stop handling using `async_listen` with self-unsubscribe on first fire; unload callback now a proper async function; idempotent `async_stop`.
  - `dispatcher.py`: Added `async_start/async_stop`, cancel-safe workers with periodic wake-ups, proper `CancelledError` handling, and `task.add_done_callback` to capture worker exceptions.
  - `dispatcher.py`: Introduced `_threadsafe_call_sm` (executor-loop) and `_loop_call_sm` (on-loop) to safely invoke `SensorManager` methods regardless of sync/async implementation.
  - `sensor.py`: Safer `async_write_ha_state` scheduling (immediate on loop; thread-safe scheduling off loop).

### Fixed
- Eliminated race conditions and non-deterministic behavior during sensor creation.
- Resolved warnings such as:
  - “coroutine was never awaited”
  - “hass.async_create_task called from a thread other than the event loop”
- **Resolved shutdown/reload errors:**
  - “Task was destroyed but it is pending!”
  - “Task exception was never retrieved”
  - “Unable to remove unknown job listener … ValueError: list.remove(x): x not in list”
  - “TypeError: a coroutine was expected, got <Task finished …>”

### Compatibility
- Compatible with all previous configurations.
- Home Assistant **2026.3.0+** recommended for complete Brand icon support.
