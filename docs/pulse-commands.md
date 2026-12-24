# Pulse commands

A Pulse listens for plain-text commands on its receive topic, the `mqtt_topic_sub` value on its setup page. Tibber Cloud uses this topic to control the Pulse, for example when the Tibber app is opened. You can send the same commands yourself.

> [!WARNING]
> Tibber does not document these commands. Everything on this page was found by testing and can change with a new Pulse firmware. Some commands restart the Pulse. Try one command at a time and never send a command you do not understand.

## Where to send commands

- **Topic:** the receive topic of the Pulse, whatever you entered as `mqtt_topic_sub` on its setup page. Normally it is `tibber-pulse-<your device id>/receive`. If it is another topic, set it in [Pulse settings](../README.md#pulse-settings), so that Tibber Cloud forwarding publishes the messages from Tibber Cloud there too.
- **Payload:** the command as plain text, for example `status`.
- **Never retained.** A retained command is delivered again every time the Pulse connects, so a retained `reboot` makes the Pulse restart over and over. If you sent one by mistake, clear it by publishing an empty retained message to the same topic.

The Pulse answers on its publish topic (`mqtt_topic`): as a `Debug:` text, as JSON or as a STATUS message. The integration writes `Debug:` texts to the Home Assistant log only when debug logging is enabled; to see every answer, follow the publish topic in an MQTT client, for example `mosquitto_sub -t 'tibber-pulse-<your device id>/publish' -v`.

To send a command from Home Assistant, go to **Developer tools → Actions** and run:

```yaml
action: mqtt.publish
data:
  topic: tibber-pulse-<your device id>/receive
  payload: status
  retain: false
```

This works when the Pulse uses the same broker as the Home Assistant MQTT integration. With an external broker, publish with an MQTT client connected to that broker.

## How commands are read

- Commands are **case-sensitive**: `status` works, `STATUS` and `Status` do not.
- The Pulse only checks that the message **starts with** a known command, so `status 1` works like `status`, and `compression_disable` like `compression`. A shortened command such as `stat` does not work.
- Anything else is answered with `Debug: Unknown command '<message>'`.

## Commands

Tested on a Pulse P1 (firmware 1.0.8):

| Command | Answer | What it does |
|---|---|---|
| `status` | A STATUS message | Sends STATUS right away instead of at the next periodic one. |
| `reboot` | `Debug: Rebooting` | Restarts the Pulse. |
| `batching_disable <seconds>` | JSON with `"batching": "disabled"` and the timeout | Turns batching off for the given number of seconds. See [Batching](#batching). |
| `batching_enable` | `{"batching": "enabled"}` | Turns batching on again. |
| `compression` | `Debug: compression:<0 or 1>` | Shows whether batched data is compressed. |
| `compression:<value>` | `Debug: Data compression:<0 or 1> (rebooting ...)` | Changes the compression setting and **restarts the Pulse**. See [Compression](#compression). |

### Batching

After it starts, a Pulse sends one meter telegram per message. After some time it starts batching: it collects several telegrams and sends them together in one message. `batching_disable` stops that for the given number of seconds; other users report `900`, `1800` and `-1`, where `-1` lasts a long time but not for ever. The Tibber app sends `batching_disable` itself when it is opened.

On a Pulse P1, `batching_disable 900` did not make messages arrive more often: the Pulse sent the meter telegrams as plain OBIS text instead of compressed envelopes, at the same rate. `batching_enable` switched it back. Other users report one message per second while batching is off, so this seems to depend on the meter or the firmware. The integration reads both formats and gives them the same sensors.

### Compression

`compression` without a value only shows the setting. `compression:` with a value changes it and restarts the Pulse; the setting is kept after the restart. In tests, sending `compression:0` twice gave `0` the first time and `1` the second, so the command seems to switch the setting regardless of the value. Check the result with `compression` afterwards.

The STATUS message shows the setting as `mdb_zlib` (`1` when compressed). It is included in [diagnostics](../README.md#diagnostics) and raw captures, so a shared capture shows which setting the Pulse had.

## Reported by others, not tested here

| Command | Reported answer |
|---|---|
| `update` | `Debug: Update in progress`, then `Debug: Firmware update failed: -1` when `update_url` was wrong. It starts a firmware update from the `update_url` set on the setup page. |
