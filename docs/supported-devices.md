# Supported devices

Tibber Pulse MQTT works with Tibber Pulse devices that publish over MQTT: Pulse P1, Pulse HAN and Pulse KM. Tibber Pulse IR and Tibber Pulse Bridge are not supported; for Pulse IR, see [marq24/ha-tibber-pulse-local](https://github.com/marq24/ha-tibber-pulse-local).

The integration does not depend on a list of known meters. It recognizes the message format and reads the OBIS codes in it, so many other Pulse variants, meters and firmware versions work as well. They are only not tested.

## Tested devices

The devices below have a raw capture in the automated tests. Every release replays these captures, so a change that breaks one of them is found before it is released.

| Pulse | Meter | Format | Pulse firmware |
| --- | --- | --- | --- |
| Pulse P1 (TLC01) | Landis+Gyr E360 | Compressed protobuf with OBIS text | 1.0.8 |
| Pulse P1 (TLC01) | Landis+Gyr E360 | Uncompressed protobuf with OBIS text | 1.0.8 |
| Pulse P1 (TLC01) | Landis+Gyr E360 | Plain OBIS text | 1.0.8 |
| Pulse P1 (TLC01) | Unknown DSMR meter, Netherlands | Compressed protobuf with OBIS text | 1.0.8 |
| Pulse P1 (TLC01) | Aidon 6534 | Compressed protobuf with DLMS/COSEM | 1.0.8 |
| Pulse P1 (TLC01) | Aidon 6534 | Uncompressed protobuf with DLMS/COSEM | 1.0.8 |
| Pulse P1 (TLC01) | Aidon 6534 | Raw DLMS/COSEM | 1.0.8 |
| Pulse HAN (Hw F) | Aidon 6534 | DLMS/COSEM | 1.2.5 |
| Pulse HAN (Hw F) | Kaifa MA105H2E, single-phase, Norway | DLMS/COSEM, Kaifa lists | 1.2.5 |
| Pulse HAN (Hw F) | Kaifa MA304H3E, three-phase, Norway | DLMS/COSEM, Kaifa lists | 1.2.5 |
| Pulse HAN | Kamstrup V0001 | DLMS/COSEM, flat structure | 1.2.5 |
| Pulse KM (TGD01) | Kamstrup OMNIPOWER, three-phase | Plain OBIS text | esp_version 171 |

The captures are in [tests/fixtures/raw](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/tree/main/tests/fixtures/raw), where the README describes each one.

## Devices that are not tested

Many other Pulse variants and meters are expected to work, but they are not tested and not covered by the regression tests. A later release may therefore change how they are read without anyone noticing.

To get a device officially supported, [share a raw capture](../README.md#sharing-raw-device-data). A reviewed capture is added to the table above and to the automated tests, and from then on every release is checked against it. A diagnostics file is not enough for this, since it does not contain the messages the Pulse sent.

If a meter sends a format the integration cannot read, most of its messages fail to decode. The integration then starts a raw capture by itself and shows a Repairs notice that explains how to report the meter.

## Not supported

- Tibber Pulse IR and Tibber Pulse Bridge.
- A Pulse that only talks to Tibber Cloud. The Pulse must publish to an MQTT broker that Home Assistant can reach, see [Configure Tibber Pulse to use a local Mosquitto broker](../README.md#configure-tibber-pulse-to-use-a-local-mosquitto-broker).
