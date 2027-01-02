# EV charger load balancing

The phase currents of your Pulse show how much of the main fuse is in use. The blueprint **EV charger load balancing** uses them to set the current limit of an EV charger, so that the house and the car together never exceed the main fuse. It works with single- and three-phase chargers, including chargers that switch between one and three phases.

## Import the blueprint

[![Open your Home Assistant instance and show the blueprint import dialog with a specific blueprint pre-filled.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fmrhedstrom%2Fha-tibber-pulse-mqtt%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Ftibber_pulse_mqtt%2Fev_charger_load_balancing.yaml)

Or import it manually in **Settings → Automations & scenes → Blueprints → Import blueprint** with this URL:
```
https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/blob/main/blueprints/automation/tibber_pulse_mqtt/ev_charger_load_balancing.yaml
```

To get a new version of the blueprint later, open it under **Blueprints** and choose **Re-import blueprint**.

## What you need

- A Pulse whose meter reports the current per phase: the sensors **Current L1**, **Current L2** and **Current L3**. Leave a phase empty if your meter does not have it, for example on a single-phase meter.
- A charger integration with a sensor for the current per phase and a number entity that sets the charger's maximum current. The number entity must accept 0, which is how charging is paused. If your charger has no such entity, you can [use a number helper](#use-a-number-helper) instead.
- Each charger current sensor is entered at the meter phase it is connected to: the sensor for the phase connected to meter L1 as **Charger current L1**, and so on. For a single-phase charger, enter only the phase it is connected to and leave the other two empty. Every phase with a charger sensor also needs its main meter phase; without it, charging is paused as when the meter stops reporting.

## How it works

- The blueprint runs whenever one of the given main meter phases changes, and every 30 seconds. Only the phases with a charger current sensor are taken into account.
- **Lowering** only happens while the car is charging, and only for the phases the car draws current on. When such a phase is above the main fuse minus the safety margin on the main meter, the limit is lowered at once to the current the car draws on that phase minus the excess. If several phases are above, the lowest result is used, since the charger has one limit for all phases. An overload on a phase the car does not use is not lowered for, since a lower limit would not help. While the car is not charging, the limit is never lowered: it would change nothing at the fuse, and many calls can make a charger's cloud service stop responding. A limit above the **Maximum charge current**, for example set in the charger's app, is also lowered while the car is charging. The same overload gives the same limit until the car has followed, so a charger that responds slowly does not make the limit drop step by step.
- **Raising** also happens while the car is not charging. It uses the household load per phase, the meter current minus the charger current. The new limit is the main fuse minus the safety margin minus the household load on the most loaded phase, capped at the fuse size, the **Maximum charge current** and the charger's maximum. The room must last for the whole **Stability time for increases** (default 60 seconds): if the household load leaves less room at any moment during that time, the increase starts over with the lower value. So the limit is only raised to what the house has left room for during the whole time, and a load that dips for a moment does not raise it.
- The charger and the main meter often report at different times, for example a charger that reports through the cloud and a Pulse that reports locally. In between, the household load can look much higher or lower than it is. A too high value only holds back the next increase and never pauses charging. A too low value has to last for the stability time before it raises the limit; if it still does, the overload shows on the meter and the limit is lowered at the next reading.
- **Chargers that switch between one and three phases**, such as some Zaptec models, are supported. A decrease only looks at the phases the car charges on at the moment. An increase leaves room on every phase with a charger sensor, so that the charger can switch to three phases without overloading the others.
- Charging is paused (limit 0) when less than the **Minimum charge current** (default 6 A) is available, or when the meter has not reported for **Main meter data timeout** (default 120 seconds) while the car is charging, for example when the Pulse goes offline. The limit is not raised while the meter data is too old.

## Settings

The settings are grouped in the sections **Main meter**, **Charger**, **Main fuse and limits** and **Advanced**. The last four settings below are in **Advanced**, which is collapsed; their defaults suit most installations.

| Input | Default | Description |
| --- | --- | --- |
| Main meter current L1–L3 | | The **Current L1–L3** sensors of your Pulse. Leave a phase empty if your meter does not have it |
| Charger current L1–L3 | | The current the charger draws per phase. Leave a phase empty if the charger is not connected to it |
| Charger max current | | Number entity or [number helper](#use-a-number-helper) that sets the charger current limit |
| Main fuse size (A) | 16 | Your main fuse |
| Safety margin | 1 A | Kept free on every phase |
| Minimum charge current | 6 A | Below this, charging is paused |
| Maximum charge current | 63 A | The limit is never set higher than this. The default has no effect. See [Maximum charge current](#maximum-charge-current) |
| Charging detection threshold | 0.5 A | The car counts as charging when any charger phase is above this. The limit is only lowered while the car is charging |
| Stability time for increases | 60 s | How long the room for a higher limit must last. The limit is raised to what lasted for the whole time. Decreases are always immediate |
| Main meter data timeout | 120 s | Charging is paused when the meter has not reported for this long while the car is charging |
| Batching list | | Optional. The **Batching** list of your Pulse, to turn batching off while the car is charging. See [Faster readings while charging](#faster-readings-while-charging) |

## Maximum charge current

The blueprint knows the size of your main fuse, but not what the charger's own circuit is made for. If that is less than the main fuse, set it as **Maximum charge current**. For example, with a 25 A main fuse and a charger on a 16 A circuit, set 16 A.

This is an extra safeguard. The electrician who installs the charger must still set its maximum current in the charger itself, and the installation must be safe without Home Assistant.

If you set it lower than the **Minimum charge current**, charging is paused.

## Use a number helper

If your charger has no number entity for its maximum current, for example because its integration has an action for it instead, choose a number helper (`input_number`) as **Charger max current**. The blueprint then only sets the value of the helper, and an automation of your own has to send it to the charger.

1. Create the helper in **Settings → Devices & services → Helpers → Create helper → Number**. Set the minimum to 0, since the blueprint sets 0 to pause charging, the maximum to the highest current of your charger and the step size to 1.
2. Create an automation that runs when the helper changes and sends the value to the charger. It must also pause charging at 0, if the charger does not do that by itself.

**Make sure that the value reaches the charger.** The blueprint only sees the helper. If your automation fails to set the limit, the blueprint takes it as already set and does not send the same value again, so an overload may remain.

## Faster readings while charging

A Pulse normally collects several meter readings per message. If you choose its [Batching](supported-functions.md#batching) list as **Batching list**, the blueprint turns batching off while the car is charging, so that each reading arrives at once and an overload can be seen sooner. The input is empty by default, and batching is then never changed.

- **How much it helps depends on your meter**, and some meters get no faster readings at all. It is not yet confirmed during a real charging session, so please [tell us](https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/issues) how it works on yours.
- Batching is turned off within about 30 seconds after the charger reports that the car is charging, or later if the limit is being changed. It is turned on again when the car has not charged for 10 minutes, so it does not follow every short pause.
- The 10 minutes are counted from when the current of every charger phase fell to the **Charging detection threshold** or below. A sensor that varies below the threshold does not start them over. If your charger shows more than the threshold while the car is not charging, raise the threshold.
- If Home Assistant is restarted during the 10 minutes, or the Pulse does not confirm the change, batching is turned on up to about 25 minutes later instead.
- The limit always comes first. Batching is only turned off when the limit needs no change. A decrease can be delayed by about two seconds while the Pulse confirms a change of batching.
- **The Pulse keeps batching off until it is turned on again.** If you turn off or remove the automation while the car is charging, set **Batching** to **On** yourself.
- Leave the input empty if you want batching to be off all the time, since the blueprint turns it on after charging.
- We recommend not having batching off for a long time while Tibber Cloud forwarding is on, so leave the input empty if your car often charges for many hours. While batching is off, every reading becomes a message to Tibber Cloud, see [Batching](pulse-commands.md#batching).
- The list only exists for a Pulse that answers commands and reports the setting. While it is unavailable, it is left alone.

## Limitations

- A car that starts charging is only limited once the charger reports its current. A charger that reports through the cloud can take a while. If the household load has grown since the limit was set, a phase can be overloaded until then.
- When a three-phase charger charges on one phase only, a high household load on one of the other phases holds back increases, since the charger may switch to three phases. When it does switch, a phase it has not reported current on yet is not watched for overload until it does.
- How often the Pulse reports depends on your meter. The blueprint reacts to measured currents and does not replace the overload protection of the charger or the fuse.
