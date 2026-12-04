# Telegram fixtures

Plain-text OBIS telegrams that were reported by users but are **not** raw MQTT captures. They are
used for parser-level and dispatcher-level tests until a real raw capture of the same meter is
available. Raw captures from real devices belong in [`../raw/`](../raw/README.md); when one exists
for a meter listed here, add it there and keep the telegram only if it still adds coverage.

Notes that apply to every file in this folder:

- The files use `\n` line endings. Tests convert them to the `\r\n` the meters send.
- Meter identifiers were replaced with dummy values. The CRC after `!` is the original one and
  therefore no longer matches the content. The integration does not validate it.

| File | Source | Meter / Pulse | What it demonstrates |
|------|--------|---------------|----------------------|
| `kaifa-ma304-gas-issue-51.txt` | Issue #51, telegram as it reaches the integration (`log_obis`) | Kaifa MA304, DSMR 5.0, Pulse P1 firmware 1.0.8 | M-Bus gas device on channel 1: `0-1:24.1.0` (device type), `0-1:96.1.0` (equipment identifier) and `0-1:24.2.1` with a leading timestamp group before the value |
