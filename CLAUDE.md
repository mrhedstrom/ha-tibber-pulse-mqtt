# Claude Project Guide (CLAUDE.md)

## Project Overview

Home Assistant custom integration (`tibber_pulse_mqtt`, "Tibber Pulse MQTT", repo `ha-tibber-pulse-mqtt`) for Tibber Pulse devices in MQTT mode: Pulse P1, HAN and KM. It receives MQTT payloads, extracts OBIS data and creates Home Assistant sensors dynamically. It is independent of Tibber Cloud, Pulse Bridge and Pulse IR, and works fully locally. Users may optionally forward a Pulse's MQTT traffic to Tibber Cloud with the built-in forwarding (see Tibber Cloud Forwarding). The old external broker bridge only remains documented in `docs/legacy-mosquitto-bridge.md`.

Targets Home Assistant Core, Home Assistant OS and HACS installations.

## Commands

- Run all tests: `pytest`
- Run one file: `pytest tests/test_file.py`
- Show stdout: `pytest -s`
- Run hassfest and the `quality_scale.yaml` rules locally (no Docker): `python scripts/run_hassfest.py` (checks the tier of the manifest; `--tier platinum` checks another). The first run downloads Core into `.hassfest/`.
- Run the tests with coverage and check every module: `pytest --cov --cov-report=json --cov-report=term-missing:skip-covered`, then `python scripts/check_coverage.py`.

## Critical Rules

- Pulse ID from the STATUS payload is the canonical identifier for devices and entities. Never base permanent identifiers on MQTT topics or topic suffixes. The only use of a topic suffix is the Tibber Cloud connection setting described under Tibber Cloud Forwarding; it is never an identifier.
- Never change an existing `unique_id` format without migration support. Never generate a new `unique_id` for an existing sensor or create duplicate entities for the same OBIS value.
- Never hardcode OBIS codes. All OBIS settings live in `obis/full_db.py`.
- Preserve unknown OBIS values in parsed data, diagnostics and raw captures. Only drop data when sanitizing sensitive information or when data is invalid/corrupted. Unknown OBIS codes still create sensors dynamically.
- Always prefer real raw captures over synthetic data. Never write parser logic from assumptions, and never assume behavior seen in one capture applies to all meters of the same type.
- Do not verify the checksums of telegrams (CRC), in any format. They only protect the link between the meter and the Pulse, which the Pulse checks itself (`crcerr` in STATUS), and MQTT runs over TCP. A check would reject meters that send no checksum or a wrong one, and captures with redacted values. Check the structure instead, such as the length of a frame.
- Do not hardcode assumptions specific to Pulse P1; support future Pulse variants without code changes.
- Preserve backward compatibility: existing entities, unique IDs, MQTT topics, config entries and previously supported meters must keep working. Existing behavior is intentional unless stated otherwise. Add migration logic when behavior must change.
- Follow existing Home Assistant and repository patterns before introducing abstractions. Prefer extending existing code over parallel implementations; avoid new managers, coordinators or helpers without a clear architectural need. Explain why before proposing large refactors.
- Keep changes focused and minimal. Do not refactor unrelated code or modify unrelated files.

## Code Style

- PEP 8, explicit type hints on all function signatures.
- All code, comments and log messages in English regardless of the language of the prompt.
- Prefer `asyncio` for I/O; await all coroutines.
- Logging: `_LOGGER = logging.getLogger(__name__)`. Log level is configurable via the options flow. Never leave debug prints in production code.
- Be defensive with incoming payloads.
- Avoid hidden side effects, duplicate MQTT subscriptions, global state and custom polling loops.

## Architecture

Message flow: MQTT message → `TibberLocalHub` (`coordinator.py`, hands it to the Tibber Cloud forwarders first) → `dispatcher.py` → parser selection → `ParsedMessage` → `SensorManager` (`sensor.py`) → HA entities. Every telegram in a message is decoded, but only the latest reading of each OBIS code is applied (`_latest_readings`), since Home Assistant would store them all with the same time. Never use just the last telegram: those of a HAN meter can hold different codes.

All paths below are under `custom_components/tibber_pulse_mqtt/`:

- `mqtt_client.py` – subscriptions and `async_publish` for both the HA MQTT and the external broker client
- `dispatcher.py` – routes incoming messages and records discovered Pulse devices (`discovered_pulses`, `on_pulse_discovered`)
- `parsers/` – protocol parsers:
  - `pulse_envelope.py` – P1, compressed protobuf envelopes (`extract_envelope_blob` reads the message itself; the integration has no protobuf dependency, `protobuf/pulse.proto` only documents the format)
  - `obis_text.py` – plain text OBIS messages (some P1)
  - `dlms_cosem.py` – DLMS/COSEM: HAN, and a Pulse P1 on a meter that sends it. Compressed or not, `_decode_dlms_frames` of the dispatcher reads the frames; `split_hdlc_frames` finds them in decompressed data
- `obis/full_db.py` – all OBIS metadata and format-specific mappings; `obis/streaming.py` – OBIS stream handling
- `sensor.py` – `SensorManager` creates and updates entities; also the Tibber Cloud connection sensor
- `button.py` – buttons that send a command to a Pulse (`async_send_command` in the hub, never retained). They are added once the Pulse has answered on its receive topic. `TibberCommandEntity` in `entity.py` is the base of every entity that sends commands: it is available while `accepts_commands` of the hub is true, and hears about changes through `async_add_pulse_listener`; `async_add_command_entities` adds such entities. The batching list (`select.py`, `async_set_batching`) shows only what STATUS says; turning batching on or off waits at most two seconds for the Pulse to confirm, since automations wait for it. The pause length (`number.py`) is kept in the hub and restored by Home Assistant. `_async_confirmed_command` is how a setting is changed: it waits for the answer of the Pulse, else for STATUS. The compression switch (`switch.py`, `async_set_compression`) uses it too. Every `compression:<value>` restarts the Pulse, so it is never sent when STATUS, or a change the Pulse is restarting for, already has the value. A Pulse gets the switch when its STATUS has `mdb_zlib`, whatever data format it sends; no known Pulse HAN reports that field
- `repairs.py`, `views.py` – repairs, HTTP views
- `diagnostics.py` – the diagnostics download; `util/diagnostics.py` – decoding counters and debug logging of missed payloads
- `raw_capture.py` – collects payloads to share with developers; `raw_capture_manager.py` – user-friendly sharing workflow
- Tibber Cloud forwarding:
  - `cloud_forwarder.py` – `CloudForwarder` (one paho client per Pulse), connection test, `CloudForwardingConfig`, shared helpers for staging and replacing credentials
  - `cloud_certs.py` – credential validation and storage
  - `cloud_issues.py` – Repairs issues for forwarding (`CloudIssueReporter`)
  - `cloud_entity.py`, `switch.py`, `sensor.py` – connection sensor and on/off switch
  - `config_flow.py` – also holds the forwarding subentry flow (`CloudForwardingSubentryFlow`)
  - `ca/verisign_class3_g5.pem` – bundled root CA of the Tibber endpoint
- Pulse settings: `config_flow.py` holds the `pulse_settings` subentry flow (`PulseSettingsSubentryFlow`), one per Pulse, with the topic the Pulse listens on (`mqtt_topic_sub`). Its `unique_id` is `<pulse_id>_settings` (`pulse_settings_unique_id`): Home Assistant requires a subentry's `unique_id` to be unique among all types, and forwarding uses the Pulse ID. `TibberLocalHub.async_request_status` asks a Pulse for STATUS on a topic (twice, five seconds each with a one second pause in between since a Pulse drops a request sent right after its answer, never raises) and returns a `StatusReply`: `UNKNOWN_COMMAND` ("Debug: Unknown command 'status'") still confirms the topic, only `NO_ANSWER` does not; the hub drops messages on known receive topics before the dispatcher. Once per receive topic and start the hub probes each Pulse in the background (`_start_probe`): at its first message only when the topic is `tibber-pulse-<x>/publish` or a forwarding's local topic (before the Pulse ID is known, waiters are keyed by the publish topic), otherwise at its first STATUS, so other devices under a wide subscription never get commands. No answer raises the `pulse_no_answer_<pulse_id>` issue (not for Pulses with settings), whose fix flow `PulseTopicRepairFlow` shares `PulseTopicSteps` with the settings flow.
- `docs/legacy-mosquitto-bridge.md` – the old broker bridge, kept as reference only
- `docs/use-cases.md`, `docs/supported-devices.md`, `docs/supported-functions.md`, `docs/data-update.md`, `docs/known-limitations.md`, `docs/troubleshooting.md`, `docs/automation-examples.md` – user documentation required by the quality scale

All devices periodically send a STATUS message (plain JSON). Data message formats vary by Tibber device, meter manufacturer and firmware. Before adding functionality, check whether an existing parser, dispatcher or entity flow can be extended.

## Tibber Cloud Forwarding

Optional, built-in replacement for an external broker bridge. It forwards what a Pulse publishes locally to Tibber Cloud (AWS IoT) and delivers cloud messages (firmware updates, remote control) back to the Pulse. Extend these pieces rather than adding parallel ones.

### Identity and configuration
- One config subentry (`cloud_forwarding`) per Pulse under the existing hub entry, not one config entry per Pulse. Its `unique_id` is the Pulse ID. It stores only `pulse_id`, `local_topic` and deviations from the defaults, never certificate data.
- The AWS client ID and topics come from the Pulse's MQTT topic (`tibber-pulse-<thing>/publish`, the AWS thing name). The thing name is **not** the Pulse ID from the STATUS message. Never derive one from the other. The thing name is connection configuration only, never an identifier.
- Settings use the field names of the Pulse setup page: `certificate`, `private_key`, `ca_cert`, `mqtt_url` (host only), `mqtt_port`, `mqtt_topic`, `mqtt_topic_sub`.
- Only store deviations from the defaults, so a changed default reaches existing users.
- Use fake IDs and generated certificates in tests, docs and logs. Never commit a real thing name, Pulse ID or certificate.

### Forwarding behavior
- Forwarding is a byte-for-byte pass-through of the local message, STATUS included, handed over by the hub before parsing. Never decode, filter or change it.
- Cloud messages are published locally on the topic from the Pulse's settings subentry, else on the publish topic with `/receive`. The cloud subscription always follows the thing name, never that local topic.
- The forwarder must never block setup or the local sensors: connect in the background, build the TLS context in the executor, and keep a bounded queue. paho callbacks run on its own thread and must move to the event loop with `call_soon_threadsafe` before touching Home Assistant.
- Mirror the documented bridge: MQTT 3.1.1, TLS 1.2, clean session, QoS 1 both ways.
- The cloud allows one connection per client ID. A running forwarder must step aside while a connection is tested, and an old bridge with the same client ID makes both fight. Documentation, CHANGELOG, setup dialogs and Repairs must keep warning that an existing bridge is removed first.
- The CA the endpoint chains to is not in certifi, so it is bundled and used unless the user pastes another.
- The daily certificate expiry check uses `async_track_time_interval`. That is the one allowed timer; do not add polling loops.

### Credentials
- Stored in `<config>/.storage/tibber_pulse_mqtt/certs/<pulse_id>/`, not under `custom_components` (a HACS update would delete them), so they survive updates and are included in backups.
- Validate, stage, test against the cloud, then commit. Never replace working credentials with untested ones. Certificate and private key are always replaced together. A custom CA is kept when only the certificate is replaced.
- Credentials of a removed forwarding are deleted at the next start, except directories younger than ten minutes.

### Entities and devices
- The connection sensor and the switch are attached to the Pulse device with its `identifiers` only (model and name are added only once STATUS is known, so the OBIS sensors' values are never overwritten). They are **not** linked to the subentry with `config_subentry_id`: a device linked to both an entry and a subentry moves to another place in the UI once the OBIS sensors appear, and the subentry's entities seem to vanish.
- Because they are not linked to the subentry, Home Assistant does not remove them with it; `async_remove_stale_cloud_entities` does at each setup.
- The switch state is kept in a `Store` in the hub, not in the subentry, since changing the subentry reloads the integration. Remove the store in `async_remove_entry`.

### Repairs
- Every issue is created with `config_entry_id`, and a forwarding issue also with `config_subentry_id`, so Home Assistant hides it while the entry is disabled and removes it with the entry (checked by `tests/test_quality_scale.py`).
- Issue IDs are `<kind>_<pulse_id>` and stay the same across restarts. Escalating a certificate warning uses a different ID, which is new information. Home Assistant keeps an issue dismissed when it is created again with the same ID, which is what keeps an ignored "Pulse discovered" offer from coming back.
- Home Assistant starts a fix flow by calling `async_step_init` with the **issue data** as `user_input`. Never treat it as form input. `async_step_init` must only delegate to a named step, as `CloudCertificateRepairFlow` does with `credentials`.
- `cloud_batching_off_<pulse_id>` comes when batching has been **Off** (a pause does not count) for `BATCHING_OFF_NOTICE_TIME` while the forwarding is switched on. The hub checks it at each STATUS (`_check_batching_off`), without a timer and without the entities, since the user may have disabled them. The start time is kept in the forwarding `Store`, so it survives a restart. `CloudBatchingRepairFlow` turns batching on through the hub or ignores the notice. An ignored notice is never deleted when batching is turned on, since the registry would then forget that it is ignored and it would come back.
- Fix flows that replace credentials use `async_replace_credentials` and `async_stage_and_test` from `cloud_forwarder.py`.

## Metadata Layering

A parser knows how to decode data, not what the data means. Parsers decode payloads, detect formats and extract values; they must not contain meter-specific metadata, OBIS metadata, positional mappings, unit definitions, scaling metadata or manufacturer registries. That belongs in `obis/full_db.py`.

Before adding metadata, ask whether it is a property of the OBIS code, of a payload format, or of a specific meter, and store it in that layer:

- Canonical OBIS metadata (meaning of the code): unit, device class, state class, precision, sensor metadata.
- Format-specific metadata (how a format encodes values): positional mappings, scaling factors, structure definitions, format identifiers. Never store these as canonical OBIS properties.

For a new meter format: first try metadata only; extend parser code only when the payload structure itself is new.

DLMS-specific rules are in `.claude/rules/dlms-parsers.md` and Repairs rules in `.claude/rules/repairs.md`; they load when those files are touched.

## Unit Conversion

Convert units before entities receive values. Support Wh↔kWh, W↔kW, VArh↔kVArh, VAr↔kVAr. Sensors always show the normalized units from `obis/full_db.py`.

## Home Assistant Rules

### Threading and state

- Home Assistant APIs and entity state updates must run on the event loop. Never call HA APIs or update state from worker/executor threads; schedule work onto the loop with thread-safe HA patterns.

### Entity creation and persistence

- Creation must be race-safe: synchronize concurrent attempts, track entities currently being created, and re-check that the entity does not exist immediately before creating it.
- Check the Entity Registry first. If the entity exists, recreate the local object if needed, reuse the existing `unique_id` and let HA reattach it. Reuse existing entities whenever possible.

### Devices

- Pulse ID is the primary `DeviceInfo` identifier. Meter serial from OBIS data may be exposed as a sensor attribute but never replaces Pulse ID, and is not a device connection: connections are network addresses, and the serial belongs to the meter.
- The device model comes from `pulse_model()` in `util/status.py`: `hwmodel`, else `product`, else "Pulse". `Build` is the software version and `Hw` the hardware version. `Hw` is a hardware revision (such as `C` or `F`), never a model. Every entity of a Pulse describes the device with these same values.
- Expose only the standard STATUS attributes already defined in the implementation, not every STATUS field.
- Never remove a Pulse device automatically; a Pulse may be unplugged for a while. The user deletes it (`async_remove_config_entry_device`), which is refused with a translated reason while the Pulse has Tibber Cloud forwarding or has sent data within `PULSE_IN_USE_TIME` (one minute, much shorter than `PULSE_SILENCE_TIMEOUT`). A deleted Pulse is forgotten by the hub (`async_forget_pulse`), so it is created again as new if it sends again.

### Config flow reload

- Update listeners must only trigger a config entry reload. Do not manually stop or start the integration; HA already unloads and sets up on reload.
- The connection (broker mode, topic, broker settings) is entry data, changed with Reconfigure and tested before it is saved. The options hold only the debug and capture flags (`OPTION_KEYS`). Changing where a setting is stored needs a new minor version and a step in `async_migrate_entry`.
- The hub entry has an update listener, which subentry changes and the raw capture also rely on. Reconfigure and reauthentication therefore save with `async_update_and_abort`, not `async_update_reload_and_abort`, and reload only an entry that did not change (`_async_save_and_finish`).

## Translations

All user-facing text (sensor enteties names, config/options flow labels, descriptions, help text, repairs, issues) must be translated.

- Update `strings.json` and every locale in `translations/` (da, de, en, fi, nl, no, sv) together, including both config-flow and options-flow entries where applicable.
- Validate every translation JSON file after editing. `tests/test_translations.py` checks that all locales have the same keys as `strings.json`, that every flow error, abort, entity state and Repairs text exists, and that placeholders are valid.
- Labels of fields the user copies from the Pulse setup page end with that page's field name in parentheses, for example "Client certificate (certificate)". The parenthesized name is identical in every language.
- Every form field has a `data_description` next to its label, in config, options, reauth, subentry and fix flows, including fields in sections (quality scale rule config-flow; checked by `tests/test_translations.py`).
- Subentry flows need `config_subentries` strings, form sections need `sections`, and every step id a fix flow shows needs its own `issues.<key>.fix_flow.step.<step_id>` entry.
- When changing configuration help text, verify `strings.json` and every locale are in sync and contain no stale threshold values; do not only update README/CHANGELOG.
- Blueprints in `blueprints/` cannot be translated: Home Assistant has no translation support for blueprints, so they are in English only.

## Testing

- Use `pytest`; prefer fixtures over setup/teardown.
- Raw captures in `tests/fixtures/raw/` (base64 payloads from real devices, described in the README.md in that folder) are the primary test source. Test them through the dispatcher whenever applicable, to preserve support across device types, meters and firmware versions.
- Create and reuse helpers that replay all raw fixtures and simulate message ordering; do not duplicate fixture loading and dispatch logic. For startup/message-order behavior, test both STATUS-before-data and data-before-STATUS when relevant.
- Tibber Cloud forwarding is tested without a network and without the Home Assistant test harness: `tests/cloud_helpers.py` has the shared fakes (`FakeClient` for paho, `FakeHass`, `FakeStore`, `FakeIssues`) and `make_pems` for generated certificates (RSA PKCS#1, as the Pulse shows them). Reuse them. Forwarder tests replay every raw capture in both message orders and check that the exact bytes reach the cloud topic.
- Test flows the way Home Assistant calls them (a fix flow's first call carries the issue data), and test the real hub rather than a stub where practical.
- Use plain unit tests only when raw-capture testing is not applicable. Use hard-coded synthetic input only when the behavior is independent of payload data.
- New business logic needs high coverage. Every newly supported meter gets a regression test, its capture stored in `tests/fixtures/raw/` and a row in `docs/supported-devices.md`.
- For bug fixes, add a regression test that reproduces the issue before implementing the fix.
- When debugging, replay existing raw captures first and add temporary logging before changing parser behavior; remove it before finishing.

## Documentation Priority

When implementing or modifying code, use information sources in this order:

1. Existing implementation
2. Tests and raw captures
3. This CLAUDE.md
4. CHANGELOG.md
5. README.md

README.md primarily contains installation and user documentation and should not be treated as an implementation specification.

Keep the user documentation up to date in the same change as the code: the README for setup, options and procedures, `docs/supported-functions.md` when entities, sensors, units or other functions change, `docs/supported-devices.md` and the **Tested with** column of `docs/supported-functions.md` when a raw capture is added, `docs/use-cases.md` when a new use becomes possible, `docs/data-update.md` when timing, availability or forwarding behavior changes, `docs/known-limitations.md` when a limitation is added or removed, and `docs/troubleshooting.md` when a new error, Repairs issue or user-facing failure is added. Keep the README short and put details in `docs/`.

## Workflow

Before changing code: read the relevant files completely, search for existing patterns and reuse them, and explain planned changes before editing multiple files.

Before finishing: run the tests when possible, update tests for changed behavior, check translation consistency for user-facing text changes, update CHANGELOG.md and the user documentation (see Documentation Priority), and keep the quality scale level (see Quality Scale).

## Quality Scale

The manifest declares `"quality_scale": "gold"` and `quality_scale.yaml` records the status of every rule. Do not let a change lower the level.

- Run `python scripts/run_hassfest.py` before finishing; it checks the tier of the manifest, and CI runs it too (job `quality-scale` in `tests.yml`). A rule that a change breaks is fixed, not set to `todo`. Use `exempt` only with a reason that is true for this integration, and keep `quality_scale.yaml` and the manifest in step.
- Every module needs more than 95 percent test coverage. CI runs `scripts/check_coverage.py` and fails otherwise. New logic comes with tests in the same change.
- No file is left out of the measurement. Never add an `omit` to `.coveragerc` to reach the limit, and prefer deleting unused code to testing it.
- New code follows the rules already met:
  - The hub is `entry.runtime_data`, and every function Home Assistant calls with the entry types it as `TibberPulseConfigEntry` (checked by `tests/test_quality_scale.py`). Every platform sets `PARALLEL_UPDATES`.
  - Entities become unavailable when the data stops (`SensorManager` timers, broker connection), and the first loss and the recovery are each logged once, at info level. Retries, such as paho's reconnect attempts, are not logged again above debug level.
  - Something that cannot be undone on unload, such as an HTTP view, is registered once in `async_setup`, not per entry. The hub is stopped only when the platforms were unloaded (`async_unload_platforms_or_raise`). `async_setup_entry`, `async_unload_entry` and `async_migrate_entry` return `None` and raise on failure, never a boolean (checked by `tests/test_quality_scale.py`).
  - Rules that hassfest does not check are checked in tests where possible; put such checks in `tests/test_quality_scale.py`.
  - Setup only succeeds once the broker has accepted the connection (`ExternalMQTTClient.start` waits for CONNACK). A rejected login raises `ConfigEntryAuthFailed`, a broker that is down or silent `ConfigEntryNotReady`.
  - Every Home Assistant error the integration raises (`HomeAssistantError` and its subclasses) is shown to the user, so it is raised with `translation_domain=DOMAIN`, a literal `translation_key` and a dict literal of `translation_placeholders`, with the message under `exceptions` in `strings.json` and every locale (checked by `tests/test_quality_scale.py`).
  - An OBIS code whose unit has a Home Assistant device class gets that device class in `obis/full_db.py`, with a unit and state class the device class accepts (checked by `tests/test_quality_scale.py`). Home Assistant reads some spellings as its own units, such as `VAr` as `var`, so keep the units in `obis/full_db.py` and do not migrate statistics for that. Only sensors that few users need are disabled by default with `entity_registry_enabled_default: False`, today the reactive ones (the batching pause length and the compression switch are disabled too, since few users need them); this never changes sensors that are already registered. A sensor for an OBIS code without metadata is named by the `unknown_obis` translation ("OBIS <code>"), never left without a name.
  - Diagnostics (`diagnostics.py`) never contain anything that identifies the user or a Pulse: Pulse IDs and thing names are replaced by placeholders, the broker login and host are redacted, STATUS is limited to `SAFE_STATUS_KEYS` and sensitive OBIS values and device attributes are redacted. Firmware and model are kept. `tests/test_diagnostics.py` checks every raw capture.
  - Icons are set in `icons.json` by translation key, never with `_attr_icon` or an `icon` property (checked by `tests/test_quality_scale.py`). An entity without a device class, or with states, gets an icon there; one with a device class keeps the icon of its device class. The exceptions are reactive power and energy, whose outline icons keep them apart from active power and energy, and M-Bus oil and compressed air readings, which the volume icon would not tell apart (checked by `tests/test_quality_scale.py`). A sensor for an unknown OBIS code has its own icon too. Use only names from the Material Design Icons list, since hassfest checks the `mdi:` prefix but not the name.
  - Login problems start a reauthentication (`async_step_reauth`). A new setup or options field is added to the README parameter tables, in `strings.json` and in every locale.

## CHANGELOG.md

GitHub Actions copies the current release section (the topmost one, e.g. `## [x.y.z] - future release`) into the GitHub release notes. For every user-visible change add user-friendly text there. Do not mention workflow or test changes unless explicitly requested.

Keep each entry to one or two sentences about what the user notices, and link to the documentation for details. "Before you update" only holds what existing users may have to act on or must know about; everything else goes under the other headings.
