"""Base class shared by every entity of the integration."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity import DeviceInfo, Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .util.status import pulse_model, status_get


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


@callback
def owned_by_other_entry(hass: HomeAssistant, entry: ConfigEntry, platform: str, unique_id: str) -> bool:
    """True if the entity is registered by another entry that receives the same Pulse."""
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(platform, DOMAIN, unique_id)
    registered = registry.async_get(entity_id) if entity_id else None
    return registered is not None and registered.config_entry_id not in (None, entry.entry_id)


class TibberPulseEntity(Entity):
    """Entity of a Tibber Pulse device. Updates are pushed, never polled."""

    _attr_has_entity_name = True
    _attr_should_poll = False


class TibberHubEntity(TibberPulseEntity):
    """Entity that shows or controls something in the hub, attached to the Pulse device."""

    def __init__(self, hub, pulse_id: str) -> None:
        self._hub = hub
        self._pulse_id = pulse_id

    @property
    def _status(self) -> dict[str, Any]:
        """The latest STATUS of the Pulse, empty until the first one."""
        return self._hub.dispatcher.discovered_pulses.get(self._pulse_id, {}).get("status") or {}

    @property
    def device_info(self) -> DeviceInfo:
        """Attach to the Pulse device, which is keyed by Pulse ID like the OBIS sensors.

        Model, name and software version are only sent once the STATUS message is known,
        so this entity never overwrites what the OBIS sensors have set.
        """
        identifiers = pulse_device_identifiers(self._pulse_id)
        status = self._status
        if not status:
            return DeviceInfo(identifiers=identifiers)
        model = pulse_model(status)
        return DeviceInfo(
            identifiers=identifiers,
            manufacturer="Tibber",
            model=model,
            name=f"Tibber {model} ({self._pulse_id})",
            sw_version=status_get(status, "Build"),
            hw_version=status_get(status, "Hw"),
        )


class TibberCommandEntity(TibberHubEntity):
    """Entity that sends commands to the Pulse; available while the Pulse can get them."""

    @property
    def available(self) -> bool:
        return self._hub.accepts_commands(self._pulse_id)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._hub.async_add_pulse_listener(self._handle_pulse_update))

    @callback
    def _handle_pulse_update(self, pulse_id: str | None) -> None:
        if pulse_id in (None, self._pulse_id):
            self.async_write_ha_state()


@callback
def async_add_command_entities(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    platform: str,
    supported: Callable[[str], Sequence[TibberCommandEntity]],
) -> None:
    """Add the entities of each Pulse when it can use them, now or later.

    ``supported(pulse_id)`` returns the entities a Pulse can use by what it has answered and
    sent so far. It is only asked about Pulses that have sent STATUS.
    """
    hub = entry.runtime_data
    added: dict[str, set[str]] = {}  # Pulse ID -> unique IDs

    @callback
    def _pulse_changed(pulse_id: str | None) -> None:
        if pulse_id is None:
            return  # only the availability of all Pulses changed
        if pulse_id not in hub.dispatcher.discovered_pulses:
            # Deleted by the user: its entities are created again if it comes back
            added.pop(pulse_id, None)
            return
        known = added.setdefault(pulse_id, set())
        new = [
            entity
            for entity in supported(pulse_id)
            if entity.unique_id not in known
            and not owned_by_other_entry(hass, entry, platform, entity.unique_id)
        ]
        if new:
            known.update(entity.unique_id for entity in new)
            async_add_entities(new)

    entry.async_on_unload(hub.async_add_pulse_listener(_pulse_changed))
    # A Pulse can answer before the platform is set up
    for pulse_id in hub.dispatcher.discovered_pulses:
        _pulse_changed(pulse_id)
