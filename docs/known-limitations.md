# Known limitations

## Devices

- Only Tibber Pulse devices that publish over MQTT are supported: Pulse P1, Pulse HAN and Pulse KM. Tibber Pulse IR and Tibber Pulse Bridge are not.
- Only the Pulse variants and meters in [Supported devices](supported-devices.md) are tested. Others often work, but a later release can change how they are read without anyone noticing, until someone shares a raw capture of them.
- Batching and compression are the only settings of the Pulse the integration can change. Compression can only be changed for a Pulse that reports the setting, which no tested Pulse HAN does. Wi-Fi, broker and topics are set on the Pulse's own setup page, see [Configure Tibber Pulse to use a local Mosquitto broker](../README.md#configure-tibber-pulse-to-use-a-local-mosquitto-broker).

## Sensors

- A sensor exists only for values the meter actually sends. Which values that is depends on the meter, its configuration and the network operator. The integration cannot ask the meter for more.
- Some HAN meters send the energy totals only once an hour, so their energy sensors change once an hour. See [How data is updated](data-update.md).
- A Pulse and its sensors appear only after the Pulse has sent a STATUS message. After a restart of Home Assistant, its sensors are unavailable until then.
- An OBIS code the integration has no description for gets a sensor named after the code, without a unit or device class. It cannot be used in the Energy dashboard until the code has been described, which needs a [raw capture](../README.md#sharing-raw-device-data).
- Reactive power and energy sensors are disabled by default and must be enabled on the device page.

## Devices in Home Assistant

- A Pulse device is never removed automatically. Delete it yourself; this is refused while the Pulse has Tibber Cloud forwarding or has sent data within the last minute. See [Removing a Pulse](../README.md#removing-a-pulse).
- If a deleted Pulse sends again, it is added again as a new device.

## MQTT

- The same broker cannot be added twice with topics that overlap, since every message would arrive twice.
- A wildcard topic such as `tibber-pulse-+/publish` is not a valid MQTT subscription by itself. The integration subscribes more broadly and filters the messages itself, which takes slightly more CPU than a topic for one Pulse. See [Topics](../README.md#topics).

## Tibber Cloud forwarding

- The certificates of the Pulse must be extracted from the Pulse setup page before the Pulse is moved to your local broker. The integration cannot get them in any other way.
- Tibber Cloud allows one connection per Pulse. An MQTT bridge to Tibber Cloud for the same Pulse must be removed first, or the two keep disconnecting each other.
- A Pulse can be chosen for forwarding only after it has sent a STATUS message since Home Assistant was last started.
- While the connection to Tibber Cloud is down, at most 200 messages are kept for it; later ones are not sent to Tibber Cloud. The local sensors are not affected.
- Without forwarding, the Tibber app shows no new data and the Pulse gets no firmware updates while it publishes to your local broker.

## Other

- Diagnostics files do not contain the messages the Pulse sent. A raw capture is needed to reproduce a problem with a meter.
- The translations were made with AI help, since the developers do not speak every language. Please report mistakes.
- The integration is unofficial and not supported by Tibber. A firmware update of the Pulse can change its messages.
