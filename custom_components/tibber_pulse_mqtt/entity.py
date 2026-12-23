"""Base class shared by every entity of the integration."""
from __future__ import annotations

from homeassistant.core import HomeAssistant, callback
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import Entity


_PULSE_IDENTIFIER_PREFIX = "tibber_pulse_"

# Connection type an earlier version stored the meter serial (0-0:96.1.1) under. A
# connection is a network address of the device, and the serial belongs to the meter,
# not to the Pulse, so it is no longer set. The serial stays a sensor attribute.
_METER_SERIAL_CONNECTION = "meter_serial"


def pulse_device_identifiers(pulse_id: str) -> set[tuple[str, ...]]:
    """Identifiers of the Pulse device. Never change them: existing devices are keyed by them."""
    return {(f"{_PULSE_IDENTIFIER_PREFIX}{pulse_id}",)}


def pulse_id_of_device(identifiers: set[tuple[str, ...]]) -> str | None:
    """Return the Pulse ID of a device from its identifiers, or None if it is not a Pulse."""
    for identifier in identifiers:
        if len(identifier) == 1 and identifier[0].startswith(_PULSE_IDENTIFIER_PREFIX):
            return identifier[0][len(_PULSE_IDENTIFIER_PREFIX):] or None
    return None


@callback
def async_remove_meter_serial_connections(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove the meter serial an earlier version stored as a device connection."""
    registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        kept = {c for c in device.connections if c[0] != _METER_SERIAL_CONNECTION}
        if kept != device.connections:
            registry.async_update_device(device.id, new_connections=kept)


class TibberPulseEntity(Entity):
    """Entity of a Tibber Pulse device. Updates are pushed, never polled."""

    _attr_has_entity_name = True
    _attr_should_poll = False
