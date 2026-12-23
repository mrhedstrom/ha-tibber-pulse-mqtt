# Supported functions

Each Pulse becomes a device in Home Assistant. Its entities are created when the Pulse sends a value for them, so a device only gets the sensors its meter actually reports. Which values a meter sends depends on the meter, its configuration and the network operator.

## Device

The device is identified by the Pulse ID from the Pulse STATUS message. Its model, software version and hardware version come from the same message:

- **Model**: `hwmodel` (such as `TLC01`), or `product` if the Pulse has no `hwmodel`, otherwise **Pulse**.
- **Software version**: `Build`.
- **Hardware version**: `Hw`, the hardware revision (such as `C` or `F`).

## Sensors

Values are converted to the units below before they reach Home Assistant, so a meter that reports Wh still gives a sensor in kWh. Energy sensors have the state class *total increasing* and work in the Energy dashboard. Power, voltage, current and frequency have the state class *measurement*. All of them get long-term statistics.

### Energy

| Sensor | OBIS | Unit |
| --- | --- | --- |
| Total energy import | 1-0:1.8.0 | kWh |
| Energy import (T1), Energy import (T2) | 1-0:1.8.1, 1-0:1.8.2 | kWh |
| Total energy export | 1-0:2.8.0 | kWh |
| Energy export (T1), Energy export (T2) | 1-0:2.8.1, 1-0:2.8.2 | kWh |

T1 and T2 are the tariffs of meters that count low and high tariff separately, such as Dutch DSMR meters.

### Power, voltage, current and frequency

| Sensor | OBIS | Unit |
| --- | --- | --- |
| Active power (total) | 1-0:1.7.0 | kW |
| Active power out (total) | 1-0:2.7.0 | kW |
| Active power L1, L2, L3 | 1-0:21.7.0, 1-0:41.7.0, 1-0:61.7.0 | kW |
| Active power out L1, L2, L3 | 1-0:22.7.0, 1-0:42.7.0, 1-0:62.7.0 | kW |
| Voltage L1, L2, L3 | 1-0:32.7.0, 1-0:52.7.0, 1-0:72.7.0 | V |
| Current L1, L2, L3 | 1-0:31.7.0, 1-0:51.7.0, 1-0:71.7.0 | A |
| Grid frequency | 1-0:14.7.0 | Hz |

### Reactive power and energy

These sensors are created but **disabled by default**, since few users need them. Enable them on the device page if you want them. A sensor you have already enabled stays enabled.

| Sensor | OBIS | Unit |
| --- | --- | --- |
| Reactive energy import, Reactive energy export | 1-0:3.8.0, 1-0:4.8.0 | kvarh |
| Reactive power (in), Reactive power (out) | 1-0:3.7.0, 1-0:4.7.0 | kvar |
| Reactive power L1, L2, L3 (in) | 1-0:23.7.0, 1-0:43.7.0, 1-0:63.7.0 | kvar |
| Reactive power L1, L2, L3 (out) | 1-0:24.7.0, 1-0:44.7.0, 1-0:64.7.0 | kvar |

### Power quality and meter messages

Mostly sent by DSMR meters, such as the Dutch ones. The power failure and voltage counters are diagnostic sensors; the meter counts them since it was installed.

| Sensor | OBIS |
| --- | --- |
| Long power failures, Short power failures | 0-0:96.7.9, 0-0:96.7.21 |
| Voltage sags L1, L2, L3 | 1-0:32.32.0, 1-0:52.32.0, 1-0:72.32.0 |
| Voltage swells L1, L2, L3 | 1-0:32.36.0, 1-0:52.36.0, 1-0:72.36.0 |
| Power failure log (the number of logged long power failures; the failures themselves are in the `events` attribute) | 1-0:99.97.0 |
| Current tariff | 0-0:96.14.0 |
| Message, Message code | 0-0:96.13.0, 0-0:96.13.1 |

### Gas, water and heat meters (M-Bus)

Some meters pass on readings from other meters connected to them over M-Bus, such as a gas or water meter. Such a reading becomes a sensor named after the kind of meter, for example **Total gas** or **Total water**, or **Meter reading (channel 1)** when the kind is not known.

### Other OBIS codes

An OBIS code that the integration has no description for still becomes a sensor, named **OBIS** followed by the code, for example **OBIS 1-0:16.7.0**. Its value is shown as the meter sends it. Please [share a raw capture](../README.md#sharing-raw-device-data) so the code can get a proper name and unit.

### Attributes

Every sensor also has these attributes when the Pulse or the meter provides them:

- From the Pulse STATUS message: model, firmware and hardware version, Wi-Fi network and signal strength, IP address, uptime and similar values.
- From the meter: meter time, meter serial number, meter ID, meter type and DSMR version.

## Tibber Cloud forwarding entities

A Pulse with [Tibber Cloud forwarding](../README.md#forward-data-to-tibber-cloud) also gets:

| Entity | Type | Description |
| --- | --- | --- |
| Tibber Cloud connection | Diagnostic sensor | The state of the connection to Tibber Cloud: `connected`, `connecting`, `disconnected`, `auth_failed`, `invalid_certificate` or `disabled`. |
| Tibber Cloud forwarding | Configuration switch | Turns the forwarding to Tibber Cloud off and on. |

## Other functions

- **Repairs**: notices when a Tibber Cloud certificate is about to expire or is rejected, when a new Pulse can be forwarded to Tibber Cloud, when the connection to Tibber Cloud keeps dropping, and when a raw capture is ready to share.
- **Diagnostics**: a [diagnostics file](../README.md#diagnostics) for the whole integration or for one Pulse.
- **Raw capture**: [saves the messages a Pulse sends](../README.md#sharing-raw-device-data) so they can be shared with the developer.
- **Blueprint**: [EV charger load balancing](ev-charger-load-balancing.md) against the main fuse.

The integration has no actions (services), triggers or conditions of its own. Use the sensors in automations as you would any other sensor.
