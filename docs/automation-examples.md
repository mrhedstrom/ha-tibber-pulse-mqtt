# Automation examples

A few automations built on the sensors of a Pulse. Replace the entity IDs with those of your own sensors: open the Pulse device under **Settings → Devices & services → Tibber Pulse MQTT** and click a sensor to see its entity ID. Replace `notify.notify` with the notification service you use, for example the one of your phone.

To add an example, create a new automation, open the menu (⋮), choose **Edit in YAML** and paste it.

For EV charging, see the blueprint [EV charger load balancing](ev-charger-load-balancing.md).

## Notify when the power on one phase is high

- **Trigger:** the active power on L1, L2 or L3 has been above 5 kW for one minute.
- **Action:** send a notification that names the phase and the power.

<details>
<summary>YAML</summary>

```yaml
alias: High power on one phase
triggers:
  - trigger: numeric_state
    entity_id:
      - sensor.tibber_pulse_active_power_l1
      - sensor.tibber_pulse_active_power_l2
      - sensor.tibber_pulse_active_power_l3
    above: 5
    for:
      minutes: 1
actions:
  - action: notify.notify
    data:
      title: High power
      message: >-
        {{ trigger.to_state.name }} is {{ trigger.to_state.state }} kW.
mode: single
```

</details>

## Turn off a load while the total power is high

- **Trigger:** the total active power has been above 9 kW for 30 seconds, or below 6 kW for 5 minutes.
- **Action:** turn a load, here a floor heating switch, off when the power is high and on again when it has come down.

The gap between the two limits keeps the load from switching on and off all the time.

<details>
<summary>YAML</summary>

```yaml
alias: Turn off floor heating at high power
triggers:
  - trigger: numeric_state
    entity_id: sensor.tibber_pulse_active_power_total
    above: 9
    for:
      seconds: 30
    id: high
  - trigger: numeric_state
    entity_id: sensor.tibber_pulse_active_power_total
    below: 6
    for:
      minutes: 5
    id: normal
actions:
  - choose:
      - conditions:
          - condition: trigger
            id: high
        sequence:
          - action: switch.turn_off
            target:
              entity_id: switch.floor_heating
      - conditions:
          - condition: trigger
            id: normal
        sequence:
          - action: switch.turn_on
            target:
              entity_id: switch.floor_heating
mode: single
```

</details>

## Notify when the voltage is outside the limits

- **Trigger:** the voltage on L1, L2 or L3 has been below 207 V or above 253 V for one minute. These are 230 V minus and plus 10 percent, the usual limits in Europe.
- **Action:** send a notification that names the phase and the voltage.

<details>
<summary>YAML</summary>

```yaml
alias: Voltage outside the limits
triggers:
  - trigger: numeric_state
    entity_id:
      - sensor.tibber_pulse_voltage_l1
      - sensor.tibber_pulse_voltage_l2
      - sensor.tibber_pulse_voltage_l3
    below: 207
    for:
      minutes: 1
  - trigger: numeric_state
    entity_id:
      - sensor.tibber_pulse_voltage_l1
      - sensor.tibber_pulse_voltage_l2
      - sensor.tibber_pulse_voltage_l3
    above: 253
    for:
      minutes: 1
actions:
  - action: notify.notify
    data:
      title: Voltage outside the limits
      message: >-
        {{ trigger.to_state.name }} is {{ trigger.to_state.state }} V.
mode: queued
```

</details>

## Notify when Tibber Cloud forwarding has a problem

Only for a Pulse with [Tibber Cloud forwarding](../README.md#forward-data-to-tibber-cloud).

- **Trigger:** the **Tibber Cloud connection** sensor changes to `auth_failed` or `invalid_certificate`, or has been `disconnected` for 30 minutes.
- **Action:** send a notification, so that the Tibber app does not stop receiving data without anyone noticing.

<details>
<summary>YAML</summary>

```yaml
alias: Tibber Cloud forwarding problem
triggers:
  - trigger: state
    entity_id: sensor.tibber_pulse_tibber_cloud_connection
    to:
      - auth_failed
      - invalid_certificate
  - trigger: state
    entity_id: sensor.tibber_pulse_tibber_cloud_connection
    to: disconnected
    for:
      minutes: 30
actions:
  - action: notify.notify
    data:
      title: Tibber Cloud forwarding
      message: >-
        The connection to Tibber Cloud is {{ trigger.to_state.state }}.
        Check Settings → System → Repairs.
mode: single
```

</details>
