# Supported functions

Each Pulse becomes a device in Home Assistant. Its entities are created when the Pulse sends a value for them, so a device only gets the sensors its meter actually reports. Which values a meter sends depends on the meter, its configuration and the network operator.

## Device

The device is identified by the Pulse ID from the Pulse STATUS message. Its model, software version and hardware version come from the same message:

- **Model**: `hwmodel` (such as `TLC01`), or `product` if the Pulse has no `hwmodel`, otherwise **Pulse**.
- **Software version**: `Build`.
- **Hardware version**: `Hw`, the hardware revision (such as `C` or `F`).

## Sensors

Values are converted to the units below before they reach Home Assistant, so a meter that reports Wh still gives a sensor in kWh. Energy sensors have the state class *total increasing* and work in the Energy dashboard. Power, voltage, current and frequency have the state class *measurement*. All of them get long-term statistics.

**Tested with** names the Pulse types whose [tested captures](supported-devices.md#tested-devices) contain the value. A meter of another type may send it as well; whether it does depends on the meter.

### Energy

| Sensor | OBIS | Unit | Description | Tested with |
| --- | --- | --- | --- | --- |
| Total energy import | 1-0:1.8.0 | kWh | Energy drawn from the grid, as counted by the meter. | P1, HAN, KM |
| Total energy export | 1-0:2.8.0 | kWh | Energy delivered to the grid, for example from solar panels. | P1, HAN, KM |
| Energy import (T1), Energy import (T2) | 1-0:1.8.1, 1-0:1.8.2 | kWh | Energy drawn from the grid per tariff, for meters that count the tariffs separately. | P1 (Netherlands) |
| Energy export (T1), Energy export (T2) | 1-0:2.8.1, 1-0:2.8.2 | kWh | Energy delivered to the grid per tariff. | P1 (Netherlands) |

### Power, voltage, current and frequency

| Sensor | OBIS | Unit | Description | Tested with |
| --- | --- | --- | --- | --- |
| Active power (total) | 1-0:1.7.0 | kW | Power drawn from the grid right now. | P1, HAN, KM |
| Active power out (total) | 1-0:2.7.0 | kW | Power delivered to the grid right now. | P1, HAN, KM |
| Active power L1, L2, L3 | 1-0:21.7.0, 1-0:41.7.0, 1-0:61.7.0 | kW | Power drawn per phase. | P1, HAN, KM |
| Active power out L1, L2, L3 | 1-0:22.7.0, 1-0:42.7.0, 1-0:62.7.0 | kW | Power delivered per phase. | P1, HAN, KM |
| Voltage L1, L2, L3 | 1-0:32.7.0, 1-0:52.7.0, 1-0:72.7.0 | V | Voltage per phase. | P1, HAN, KM |
| Current L1, L2, L3 | 1-0:31.7.0, 1-0:51.7.0, 1-0:71.7.0 | A | Current per phase. | P1, HAN, KM |
| Grid frequency | 1-0:14.7.0 | Hz | Frequency of the grid. | Not in a tested capture yet |

A single-phase meter only sends the values of its phase. The phase sensors in the table were seen with three-phase meters.

### Reactive power and energy

These sensors are created but **disabled by default**, since few users need them. Enable them on the device page if you want them. A sensor you have already enabled stays enabled.

| Sensor | OBIS | Unit | Description | Tested with |
| --- | --- | --- | --- | --- |
| Reactive energy import, Reactive energy export | 1-0:3.8.0, 1-0:4.8.0 | kvarh | Reactive energy in each direction, as counted by the meter. | P1, HAN, KM |
| Reactive power (in), Reactive power (out) | 1-0:3.7.0, 1-0:4.7.0 | kvar | Reactive power in each direction right now. | P1, HAN, KM |
| Reactive power L1, L2, L3 (in) | 1-0:23.7.0, 1-0:43.7.0, 1-0:63.7.0 | kvar | Reactive power per phase, in. | P1, HAN, KM |
| Reactive power L1, L2, L3 (out) | 1-0:24.7.0, 1-0:44.7.0, 1-0:64.7.0 | kvar | Reactive power per phase, out. | P1, HAN, KM |

### Power quality and meter messages

The power failure and voltage counters are diagnostic sensors; the meter counts them since it was installed.

| Sensor | OBIS | Description | Tested with |
| --- | --- | --- | --- |
| Long power failures, Short power failures | 0-0:96.7.9, 0-0:96.7.21 | Number of power failures the meter has counted. | P1 (Netherlands) |
| Voltage sags L1 | 1-0:32.32.0 | Number of times the voltage on L1 dropped below the meter's limit. | P1 (Netherlands) |
| Voltage swells L1 | 1-0:32.36.0 | Number of times the voltage on L1 rose above the meter's limit. | P1 (Netherlands) |
| Voltage sags L2, L3, Voltage swells L2, L3 | 1-0:52.32.0, 1-0:72.32.0, 1-0:52.36.0, 1-0:72.36.0 | The same for L2 and L3. | Not in a tested capture yet |
| Power failure log | 1-0:99.97.0 | Number of long power failures in the meter's log. The failures themselves, with time and duration, are in the `events` attribute. | P1 (Netherlands) |
| Current tariff | 0-0:96.14.0 | The tariff the meter counts in right now, such as 1 or 2. | P1 (Netherlands) |
| Message, Message code | 0-0:96.13.0, 0-0:96.13.1 | A text or code message the meter shows. | Not in a tested capture yet |

### Gas, water and heat meters (M-Bus)

Some meters pass on readings from other meters connected to them over M-Bus, such as a gas or water meter. Such a reading becomes a sensor named after the kind of meter, for example **Total gas** or **Total water**, or **Meter reading (channel 1)** when the kind is not known. It gets the unit the meter sends, and a device class such as gas, water or energy when that unit fits it. No tested capture contains an M-Bus reading yet.

### Other OBIS codes

An OBIS code that the integration has no description for still becomes a sensor, named **OBIS** followed by the code, for example **OBIS 1-0:16.7.0**. Its value is shown as the meter sends it. Please [share a raw capture](../README.md#sharing-raw-device-data) so the code can get a proper name and unit.

### Attributes

Every sensor also has these attributes when the Pulse or the meter provides them:

- From the Pulse STATUS message: model, firmware and hardware version, Wi-Fi network and signal strength, IP address, uptime and similar values.
- From the meter: meter time, meter serial number, meter ID, meter type and DSMR version.

## Buttons

A Pulse that has answered a command since the last start of Home Assistant, see [Asking a Pulse for its status](data-update.md#asking-a-pulse-for-its-status), also gets:

| Entity | Type | Description |
| --- | --- | --- |
| Restart Pulse | Configuration button | Restarts the Pulse device, with the command `reboot`. Home Assistant and the integration are not restarted. |
| Request status | Diagnostic button | Asks the Pulse for a STATUS message right away, with the command `status`. Only for a Pulse that knows the command. |

The buttons work with and without Tibber Cloud forwarding. They are unavailable when the sensors are, and when the Pulse has not answered since the start. The commands are tested on a Pulse P1, see [Pulse commands](pulse-commands.md).

## Batching

A Pulse normally collects several meter telegrams and sends them in one message. With batching off or paused, each telegram is sent at once. Two entities control it. Only a Pulse that answers commands, like for the buttons, and whose STATUS message has the field `mdb` gets them.

| Entity | Type | Description |
| --- | --- | --- |
| Batching | Configuration list | **On**, **Off** or **Paused**, see below. In automations the options are `enabled`, `disabled` and `paused`. |
| Batching pause length | Configuration number, disabled by default | How many minutes a pause lasts that is started with **Paused**: 1 to 1440, 15 by default. A change is used for the next pause. While this entity is disabled, a pause lasts 15 minutes. |

- **On**: the Pulse batches its data. Choosing it also ends a pause.
- **Off**: batching is off until you turn it on again. **The Pulse keeps this**, also after a restart and when the integration is removed.
- **Paused**: batching is off for a while and then comes back by itself. The Tibber app also pauses batching when it is opened, so the list can show **Paused** without anyone choosing it. The attribute `paused_until` has the time the pause ends.

What it gives depends on the meter. If the meter sends a telegram every second, the sensors can update every second instead of about every ten seconds. If it sends one every ten seconds, there is little to gain. With a meter that sends every second, the history of Home Assistant also grows several times faster with batching off, see [History and database size](data-update.md#history-and-database-size).

The list shows what the Pulse reports in its STATUS message. A change shows after a second or two, and the end of a pause within about two minutes. A Pulse that does not know the `status` command shows every change at its next STATUS, within about two minutes.

The blueprint [EV charger load balancing](ev-charger-load-balancing.md#faster-readings-while-charging) can turn batching off while the car is charging and on again afterwards.

**We recommend not having batching off for a long time while Tibber Cloud forwarding is on.** Every telegram then becomes a message to Tibber Cloud, see [Batching](pulse-commands.md#batching) and [Load on Tibber Cloud](#load-on-tibber-cloud). When batching has been **Off** for 24 hours while the forwarding is switched on, Repairs shows a notice that can turn it on, also if the list is disabled. If you want to keep it off, choose **Ignore** and the notice does not come back for that Pulse. A pause gives no notice.

Batching is tested on a Pulse P1 (firmware 1.0.8), but not yet on a Pulse HAN. Please [tell us](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/issues) how it works on yours.

## Compression

A Pulse can compress the data it sends while batching is on. The integration reads compressed and uncompressed data and gives them the same sensors, so there is normally no reason to change it.

| Entity | Type | Description |
| --- | --- | --- |
| Compression (restarts Pulse) | Configuration switch, disabled by default | Turns compression of batched data on or off. **Every change restarts the Pulse.** |

- Only a Pulse that answers commands and whose STATUS message has the field `mdb_zlib` gets the switch. Every tested Pulse P1 has the field, whatever data the meter sends. No tested Pulse HAN has it.
- The switch shows what the Pulse reports in its STATUS message. After a change it shows the old setting until the Pulse has restarted and sent its next STATUS. Until then, choosing the same setting again does nothing, so the Pulse is not restarted twice.
- Choosing the setting the Pulse already has sends nothing.
- The Pulse keeps the setting after a restart and when the integration is removed.
- **For a Pulse with Tibber Cloud forwarding, we recommend leaving compression on.** The data is forwarded as the Pulse sends it. One user reports that the Tibber app worked with compression off, but how Tibber handles it in general is not known. See [Load on Tibber Cloud](#load-on-tibber-cloud).

## Load on Tibber Cloud

This only matters for a Pulse with [Tibber Cloud forwarding](../README.md#forward-data-to-tibber-cloud). Without it, nothing is sent to Tibber.

With batching off, the Pulse sends more messages, and with compression off it sends more data. All of it is forwarded, which probably increases what the cloud service costs Tibber. If this integration made those costs grow, we do not know how Tibber would react, and it could affect forwarding for everyone. Please keep both on unless you need something else, and pause batching rather than turning it off when you only need faster readings for a while.

## Tibber Cloud forwarding entities

A Pulse with [Tibber Cloud forwarding](../README.md#forward-data-to-tibber-cloud) also gets:

| Entity | Type | Description |
| --- | --- | --- |
| Tibber Cloud connection | Diagnostic sensor | The state of the connection to Tibber Cloud: `connected`, `connecting`, `disconnected`, `auth_failed`, `invalid_certificate` or `disabled`. |
| Tibber Cloud forwarding | Configuration switch | Turns the forwarding to Tibber Cloud off and on. |

## Other functions

- **Pulse settings**: the topic a Pulse listens on, tested by asking the Pulse for its status before it is saved. Tibber Cloud forwarding publishes the messages from Tibber Cloud there. See [Pulse settings](../README.md#pulse-settings).
- **Receive topic check**: after every start each Pulse is asked once for its status on its receive topic, which also brings a restarted Pulse's sensors back sooner. Repairs offers to set the topic of a Pulse that does not answer. See [Asking a Pulse for its status](data-update.md#asking-a-pulse-for-its-status).
- **Repairs**: notices when a Tibber Cloud certificate is about to expire or is rejected, when a new Pulse can be forwarded to Tibber Cloud, when the connection to Tibber Cloud keeps dropping, when [batching](#batching) has been off for 24 hours for a forwarded Pulse, and when a raw capture is ready to share.
- **Diagnostics**: a [diagnostics file](../README.md#diagnostics) for the whole integration or for one Pulse.
- **Raw capture**: [saves the messages a Pulse sends](../README.md#sharing-raw-device-data) so they can be shared with the developer.
- **Blueprint**: [EV charger load balancing](ev-charger-load-balancing.md) against the main fuse.

The integration has no actions (services), triggers or conditions of its own. Use the sensors in automations as you would any other sensor.
