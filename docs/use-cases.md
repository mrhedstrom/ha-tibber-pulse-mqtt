# Use cases

Tibber Pulse MQTT reads your electricity meter through a Tibber Pulse and gives you its values in Home Assistant as often as the meter sends them, usually every few seconds, without going through the internet. Some things you can use it for:

## Follow your energy use in the Energy dashboard

Add **Total energy import** as grid consumption in **Settings → Dashboards → Energy**. If you have solar panels or a battery, add **Total energy export** as return to grid. The values are the meter's own readings, the same ones your network operator reads.

## See what uses power right now

**Active power (total)** shows how much the house draws at this moment, and the phase sensors show how it is spread over L1, L2 and L3. Switch an appliance on and off and you see what it uses. If your meter sends data every second, pause [batching](supported-functions.md#batching) to see changes sooner.

## Keep the main fuse from tripping

The phase currents show how much of the main fuse is in use. The blueprint [EV charger load balancing](ev-charger-load-balancing.md) uses them to lower the charging current of an EV charger before the fuse trips. The same sensors can drive your own automations, for example to pause a heat pump or a water heater while the load is high.

## Use energy when it is cheap or when the sun shines

Combine the power sensors with an electricity price integration, or with **Active power out (total)** when your solar panels produce more than you use, to start the dishwasher, the water heater or the car charger at the right time.

## Watch the quality of the grid

Voltage, frequency and, on meters that report them, power failures and voltage sags and swells show how stable your grid connection is. Long-term statistics keep the history, so you can show your network operator what happened.

## Keep the Tibber app working

With the built-in [Tibber Cloud forwarding](../README.md#forward-data-to-tibber-cloud), the Pulse sends its data to Home Assistant and, through Home Assistant, to Tibber Cloud. The Tibber app, firmware updates and Tibber's own features keep working, while Home Assistant gets the data locally.

## Keep working without the internet

The Pulse publishes to a broker on your own network, so the sensors keep updating when the internet connection or Tibber Cloud is down.

See [Supported functions](supported-functions.md) for all sensors and entities, and [Supported devices](supported-devices.md) for the tested Pulse variants and meters.
