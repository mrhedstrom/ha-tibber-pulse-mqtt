# Pulse commands

A Pulse listens for plain-text commands on its receive topic, the `mqtt_topic_sub` value on its setup page. Tibber Cloud uses this topic to control the Pulse, for example when the Tibber app is opened. You can send the same commands yourself. To see what Tibber Cloud sends to your Pulse, see [Troubleshooting](troubleshooting.md#see-what-tibber-cloud-sends-to-a-pulse).

> [!WARNING]
> Tibber does not document these commands. Everything on this page was found by testing and can change with a new Pulse firmware. Some commands restart the Pulse. Try one command at a time and never send a command you do not understand.

## Where to send commands

- **Topic:** the receive topic of the Pulse, whatever you entered as `mqtt_topic_sub` on its setup page. Normally it is `tibber-pulse-<your device id>/receive`. If it is another topic, set it in [Pulse settings](../README.md#pulse-settings), so that Tibber Cloud forwarding publishes the messages from Tibber Cloud there too.
- **Payload:** the command as plain text, for example `status`.
- The integration itself sends `status` once after every start, to check that the Pulse listens on the topic. See [Asking a Pulse for its status](data-update.md#asking-a-pulse-for-its-status).
- The buttons **Restart Pulse** and **Request status** on the device page of a Pulse send `reboot` and `status` for you. See [Buttons](supported-functions.md#buttons).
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
| `batching_disable <seconds>` | JSON with `"batching": "disabled"` and the timeout | Pauses batching for the given number of seconds. See [Batching](#batching). |
| `batching_enable` | `{"batching": "enabled"}`, or `Debug: Feature not enabled, try mdb:1` when batching is turned off with `mdb:0` | Ends the pause from `batching_disable`. |
| `mdb` | `Debug: mdb:<0 or 1>` | Shows whether batching is turned on. |
| `mdb:<0 or 1>` | `Debug: Meter data batching:<0 or 1>` | Turns batching off or on until you change it again. Takes effect without a restart. See [Batching](#batching). |
| `compression` | `Debug: compression:<0 or 1>` | Shows whether batched data is compressed. |
| `compression:<0 or 1>` | `Debug: Data compression:<0 or 1> (rebooting ...)` | Sets the compression setting and **restarts the Pulse**. See [Compression](#compression). |
| `autobaud` | `Debug: Autobaud:115200 BaudDet:117647 low_p:609 high_p:751, autobaud_state:disabled` (example) | Shows information about the speed of the connection to the meter: apparently the speed in use, the measured speed and whether automatic detection is on. The measured speed differs a little from the real one. `autobauds` in the STATUS message counts these measurements since the previous STATUS. |
| `update_url` | The address | Shows the address the Pulse gets its firmware from. It may contain an ID of your Pulse, so do not share it. |
| `update_url:<url>` | `Debug: update_url changed, write_url for permanent change. NB: write_url disables firmware check at boot.` | Changes the address, but not permanently. There is normally no reason to. |

Do not send `write_url`. According to the answer above, it makes the address permanent and turns off the firmware check at start. It is not tested here, and how to undo it is not known. Also take care with the spelling of `update_url`: a message that only starts with `update` may start a firmware update.

### Batching

After it starts, a Pulse sends one meter telegram per message. After some time it starts batching: it collects several telegrams and sends them together in one message. There are two ways to stop that:

- **For a while:** `batching_disable` pauses batching for the given number of seconds, for example `900`. `-1` means the longest possible time, about 49.7 days, not for ever. `batching_enable` ends the pause. The Tibber app sends `batching_disable` itself when it is opened.
- **Until you change it:** `mdb:0` (meter data batching) turns batching off, also after a restart. `batching_enable` is then refused with `Debug: Feature not enabled, try mdb:1`. Only `mdb:1` turns batching on again, so remember to send it when you have finished testing.

The **Batching** list on the device page sends these commands for you, see [Batching](supported-functions.md#batching).

The STATUS message shows both: `mdb` is the setting (`0` or `1`) and stays `1` during a pause, and `bdtl` is the number of seconds left of the pause (`0` when there is none). Both are included in [diagnostics](../README.md#diagnostics) and raw captures, so a shared capture shows why a Pulse sends its telegrams one by one.

With `mdb:0`, the Pulse sends the meter telegrams as they are, one per message: plain OBIS text or, from a meter that uses it, DLMS/COSEM. If you forward the Pulse to Tibber Cloud, we recommend not having batching off for a long time: every telegram then becomes a message to Tibber Cloud, up to one per second depending on the meter, around the clock. How Tibber handles that is not known, and the forwarding queue of 200 messages covers a much shorter outage, about 3 minutes at one message per second.

On a Pulse P1, `batching_disable 900` did not make messages arrive more often: the Pulse sent the meter telegrams as plain OBIS text instead of compressed envelopes, at the same rate. `batching_enable` switched it back. Other users report one message per second while batching is paused, so this seems to depend on the meter or the firmware. The integration reads both formats and gives them the same sensors.

### Compression

`compression` without a value only shows the setting. `compression:0` turns compression off and `compression:1` turns it on; the answer repeats the value that was set, and the setting is kept after the restart. The Pulse restarts every time, also when the setting already had that value.

The setting only affects batched data. The integration reads both compressed and uncompressed batches and gives them the same sensors. The **Compression (restarts Pulse)** switch, disabled by default, sends the command for you, see [Compression](supported-functions.md#compression).

The STATUS message shows the setting as `mdb_zlib` (`1` when compressed). It is included in [diagnostics](../README.md#diagnostics) and raw captures, so a shared capture shows which setting the Pulse had.

### Not commands

These were answered with `Unknown command` on the same Pulse, so there is no need to try them again on that firmware: `help`, `version`, `info`, `config`, `debug`, `batching`, `dsmr`, `baud`, `bits` and `cSet`.

## Reported by others, not tested here

| Command | Reported answer |
|---|---|
| `update` | `Debug: Update in progress`, then `Debug: Firmware update failed: -1` when `update_url` was wrong. It starts a firmware update from the `update_url` set on the setup page. |
