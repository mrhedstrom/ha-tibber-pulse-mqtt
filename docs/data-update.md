# How data is updated

The integration never polls. The Pulse reads the meter and publishes each reading to your MQTT broker, and the integration updates the sensors as soon as a message arrives.

```
Meter ──▶ Tibber Pulse ──▶ MQTT broker ──▶ Tibber Pulse MQTT ──▶ Home Assistant sensors
```

## How often

As often as the meter sends. This differs between meters:

- **P1 and KM meters** usually send a complete reading every one to ten seconds.
- **HAN meters** often send in lists. A Norwegian Kaifa meter, for example, sends the power every few seconds, voltage and current less often, and the energy totals only once an hour. Energy sensors of such a meter therefore change once an hour, which is normal.

A sensor gets a new value with every message that contains its OBIS code.

## Messages from the Pulse

Every Pulse sends two kinds of messages on its topic:

- **STATUS**, a short JSON message that the Pulse sends regularly. It holds the Pulse ID, model, firmware and Wi-Fi details. The Pulse ID identifies the device in Home Assistant.
- **Data**, the meter readings, in a format that depends on the Pulse and the meter: compressed or uncompressed protobuf with OBIS text, plain OBIS text, or DLMS/COSEM.

Readings that arrive before the first STATUS message are kept and applied as soon as STATUS arrives. A new Pulse, and the sensors of a Pulse after Home Assistant has restarted, therefore appear when the Pulse has sent its next STATUS message.

## Asking a Pulse for its status

Once after every start, the integration asks each Pulse for its STATUS with the `status` command on its receive topic: the topic in its [Pulse settings](../README.md#pulse-settings), or `tibber-pulse-<your device id>/receive` when it has none. It asks twice, with a pause of 1 second in between, and waits up to 5 seconds for each answer. Two answers, or the answer that the Pulse does not know the command, show that the Pulse listens there.

- A Pulse that publishes on `tibber-pulse-<your device id>/publish`, or on the topic of its Tibber Cloud forwarding, is asked at its first message. Its answer is a STATUS message, so its sensors appear within seconds instead of at its next periodic STATUS.
- Any other Pulse is asked after its first STATUS message. Other devices on the same broker are never sent the command.
- If the Pulse does not answer, Repairs shows **Pulse … does not answer commands**, unless it has Pulse settings. Open it to enter the topic, or ignore it. The notice goes away when the Pulse answers after a later start or when Pulse settings are added.

## Batching

A Pulse normally collects several meter telegrams per message, so the sensors can be behind the meter by up to about ten seconds. The [Batching](supported-functions.md#batching) list turns that off or pauses it, so that every telegram arrives at once. How often a telegram comes is up to the meter.

## History and database size

Home Assistant saves a row in its history each time a sensor gets a new value. A meter that sends data every second can give a few hundred thousand rows per day. This is the same with [batching](supported-functions.md#batching) on or off, since the integration reads every telegram in a batch.

Home Assistant deletes history after 10 days by default. Long-term statistics are saved once per hour, so they do not grow with how often the meter sends.

To save space, set `purge_keep_days` of the [recorder](https://www.home-assistant.io/integrations/recorder/) to fewer days, or exclude sensors you don't need history for, such as the current and voltage of each phase. An excluded sensor gets no long-term statistics either, so do not exclude the energy sensors you use in the Energy dashboard.

## New sensors

A sensor is created the first time its OBIS code arrives. If the meter starts to send a new value later, for example after a firmware update, its sensor is added then, without a restart.

## When data stops

A sensor shows **unavailable** when:

- the connection to the MQTT broker is lost: the Home Assistant MQTT integration, or the integration's own connection to an external broker. The sensors are available again when the connection is back and the Pulse sends again.
- a Pulse has sent nothing for 10 minutes. Its sensors become available again with its next message.

The [buttons](supported-functions.md#buttons), the [batching](supported-functions.md#batching) and [compression](supported-functions.md#compression) entities of a Pulse are unavailable at the same times, and until the Pulse has answered on its receive topic after a start.

Both are written once to the Home Assistant log, when they start and when they end.

## Tibber Cloud forwarding

With [Tibber Cloud forwarding](../README.md#forward-data-to-tibber-cloud), every message from the Pulse is passed on to Tibber Cloud unchanged, before the integration reads it. Messages from Tibber Cloud, such as firmware updates, are published back to the Pulse on its receive topic: the topic in its [Pulse settings](../README.md#pulse-settings), or `tibber-pulse-<your device id>/receive` when it has none.

If the connection to Tibber Cloud is lost, the integration reconnects by itself, waiting from 5 seconds up to 2 minutes between attempts. Up to 200 messages are kept while it is down and sent when it is back; messages beyond that are dropped. The local sensors are not affected.

Certificates are checked once a day. A certificate that expires within 30 days gives a Repairs notice.
