# Troubleshooting

## Check what the Pulse sends

Most problems start with the Pulse not publishing where the integration listens. Check this first:

- **Home Assistant MQTT:** go to **Settings → Devices & services → MQTT**, choose **Configure**, enter `#` under **Listen to a topic** and click **Start listening**. `#` shows all messages on the broker. A wildcard inside a topic level, such as `tibber-pulse-+/publish`, is not a valid MQTT subscription, so it cannot be used here; if you know the exact topic of your Pulse, such as `tibber-pulse-<your device id>/publish`, you can enter that instead. Within a minute you should see messages on a topic like `tibber-pulse-<your device id>/publish`, among them a STATUS message in plain JSON.
- **External broker:** connect to the broker with an MQTT client such as MQTT Explorer and subscribe to `#` in the same way.

If nothing arrives, the problem is between the Pulse and the broker. Check the broker address, port, username and password and the topic on the Pulse's setup page, see [Configure Tibber Pulse to use a local Mosquitto broker](../README.md#configure-tibber-pulse-to-use-a-local-mosquitto-broker), and the broker's log for rejected logins.

## Turn on debug logging

Open **Settings → Devices & services → Tibber Pulse MQTT**, choose **Configure** and turn on:

- **Enable component debug logging**: what the integration receives and does.
- **Show OBIS codes in log**: every OBIS code and value that was read.
- **Log missed payloads (Base64)**: messages that could not be decoded.

The log is under **Settings → System → Logs**. Turn the options off again when you are done, since they write a lot.

### See what Tibber Cloud sends to a Pulse

With [Tibber Cloud forwarding](../README.md#forward-data-to-tibber-cloud), **Enable component debug logging** also logs every message Tibber Cloud sends to the Pulse, for example when you open the Tibber app or during a firmware update. Look for lines that start with `Message from Tibber Cloud to Pulse`. They show the length of the message and its text, or hex if it is not text. Messages longer than 1024 bytes are cut in the log; the Pulse always gets the whole message.

Tibber does not document these messages, so read them before you share a log. The line contains your Pulse ID, and a message may contain an address or ID that belongs to your Pulse, such as a firmware address. See [Pulse commands](pulse-commands.md) for the commands that are known.

## Pulse setup page

Seen with a Pulse HAN (TLC01, firmware 1.0.8, hardware C).

| Symptom | Likely cause and fix |
| --- | --- |
| No Pulse Wi‑Fi access point after a 5 second press | Pull the Pulse out of the meter port, hold the side button, and put it back while you hold it. The light blinks white and the access point appears. |
| The fields are empty and **mqtt_port** is back to 8883 after **Apply** | The settings were not stored. Before you click **Apply**, reload the page and check that **ssid**, **mqtt_url**, **mqtt_port** and **mqtt_topic** show your values. |
| The topic gets no messages although the Pulse is online | The topic uses the `ChipID` from the page header. Use the device id from the cloud `mqtt_topic` you saved, in `tibber-pulse-<your device id>/publish`. |
| The Pulse joins your Wi‑Fi, sends nothing and leaves after about 5 minutes | It cannot reach the broker. Check host, port and the firewall between the Wi‑Fi and the broker; the broker log shows no connection attempt. For a local broker without TLS, leave **ca_cert**, **certificate** and **private_key** empty. The status line of the page can show `WiFiErr` until the next successful setup. |
| The setup page closes while you work | Your computer or phone may leave the Pulse access point and rejoin a known network. Connect again and finish the page in one go. |

## Common problems

| Symptom | Likely cause and fix |
| --- | --- |
| The setup dialog says it could not connect to the broker | Check host, port and the TLS settings. With TLS, the port is usually 8883 and the broker's CA file may be needed. |
| The setup dialog says the broker rejected the username or password | Check the login on the broker. For the Mosquitto add-on, use a Home Assistant user, see [Create a dedicated Home Assistant user](../README.md#configure-tibber-pulse-to-use-a-local-mosquitto-broker). |
| The setup dialog says the MQTT integration is not available | Set up the MQTT integration of Home Assistant first, or choose **External MQTT**. |
| The setup dialog says the topic overlaps another entry | Another entry already listens to the same Pulse on the same broker. Use that entry, or use separate topics. |
| The integration keeps retrying its setup | The broker cannot be reached, or the MQTT integration is not ready. Home Assistant retries by itself; check that the broker is running. |
| The integration asks to **Reauthenticate** | The external broker no longer accepts the login. Enter the new username and password. |
| No Pulse device appears | The Pulse does not publish on the topic the integration listens to, see [Check what the Pulse sends](#check-what-the-pulse-sends). A device also appears only after the Pulse has sent its first STATUS message, so wait a few minutes. |
| The log warns that a Pulse is already received by another entry | Two entries receive the same Pulse, for example Home Assistant MQTT and an external broker that is the same broker. Remove or change one of them. |
| All sensors are **unavailable** | The connection to the broker is lost, or the Pulse has sent nothing for 10 minutes. Check the Pulse's power and Wi-Fi, and the broker. See [How data is updated](data-update.md#when-data-stops). |
| All sensors are **unavailable** after a restart | They become available when the Pulse sends its next STATUS message. |
| A sensor is missing | The meter does not send that value; only values the meter sends get a sensor. Reactive power and energy sensors exist but are disabled by default; enable them on the device page. |
| Energy sensors change only once an hour | Normal for HAN meters that send the energy totals once an hour. |
| A sensor is named **OBIS** followed by a code | The integration has no description for that OBIS code yet. [Share a raw capture](../README.md#sharing-raw-device-data) so it can be added. |
| A value or unit is wrong | [Share a raw capture](../README.md#sharing-raw-device-data) and open an issue. |
| **Pulse settings** says the Pulse did not answer | The Pulse did not answer the `status` command on the topic. Check that the topic is the same as `mqtt_topic_sub` on the Pulse setup page and that the Pulse sends data. Some Pulse firmware may not answer the command at all; then save the topic anyway. See [Pulse settings](../README.md#pulse-settings). |
| Repairs says **Pulse … does not answer commands** | The Pulse did not answer the `status` command on `tibber-pulse-<your device id>/receive` after the start. Open the notice and enter the topic from `mqtt_topic_sub` on the Pulse setup page. If the Pulse was offline, or its firmware does not answer the command, choose **Ignore**. See [Asking a Pulse for its status](data-update.md#asking-a-pulse-for-its-status). |
| A Pulse has no **Restart Pulse** or **Request status** button, or they are unavailable | The Pulse has not answered a command since the start. Check its topic in [Pulse settings](../README.md#pulse-settings), then reload the integration while the Pulse is online. A Pulse whose firmware does not know the `status` command gets only **Restart Pulse**, and one that never answers gets no buttons. |
| A Pulse has no **Batching** list | A Pulse that has not answered a command, or whose firmware does not report the setting (`mdb`), does not get it. |
| Repairs says **Batching is off for Pulse … with Tibber Cloud forwarding** | Batching has been off for 24 hours, so every reading is a message of its own to Tibber Cloud. Choose **Turn on batching**, or **Ignore** to keep the fast updates; the notice then does not come back. If the Pulse does not confirm the change, check that it is online and try again. See [Batching](supported-functions.md#batching). |
| Changing **Batching** or **Compression** says that the Pulse did not confirm the command | The Pulse did not answer within 2 seconds. Wait for its next STATUS message, within about two minutes, and see what the entity shows. If it did not change, try again. |
| A Pulse has no **Compression (restarts Pulse)** switch | It is disabled by default; enable it on the device page. A Pulse HAN, and a Pulse whose firmware does not report the setting (`mdb_zlib`), does not get it. |
| **Compression** goes back to the old setting | Normal while the Pulse restarts. The new setting shows with its next STATUS message. |
| Changing **Batching** or **Compression** says that the Pulse does not know the command | The firmware of the Pulse does not support that change. |
| Repairs says **Electricity meter is not yet supported** | Most messages from the meter could not be decoded, so a raw capture was started by itself. Open the notice and follow it to share the capture. |
| Deleting a Pulse device is refused | The Pulse has Tibber Cloud forwarding, or it has sent data within the last minute. See [Removing a Pulse](../README.md#removing-a-pulse). |

For Tibber Cloud forwarding, see [Troubleshooting Tibber Cloud forwarding](../README.md#troubleshooting).

## Reporting a problem

[Open an issue](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/issues) and attach:

1. A [raw capture](../README.md#sharing-raw-device-data). It is the most important part, since it holds the messages the Pulse actually sent and lets the problem be reproduced and added to the automated tests.
2. A [diagnostics file](../README.md#diagnostics), as a complement.
3. The relevant part of the log with debug logging on.

Review what you attach. Debug logs, and raw captures of meters the integration cannot read, may contain identifiers such as the Pulse ID or the meter ID. Debug logs also contain the messages from Tibber Cloud.
