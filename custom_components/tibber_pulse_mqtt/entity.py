"""Base class shared by every entity of the integration."""
from __future__ import annotations

from homeassistant.helpers.entity import Entity


_PULSE_IDENTIFIER_PREFIX = "tibber_pulse_"


def pulse_device_identifiers(pulse_id: str) -> set[tuple[str, ...]]:
    """Identifiers of the Pulse device. Never change them: existing devices are keyed by them."""
    return {(f"{_PULSE_IDENTIFIER_PREFIX}{pulse_id}",)}


def pulse_id_of_device(identifiers: set[tuple[str, ...]]) -> str | None:
    """Return the Pulse ID of a device from its identifiers, or None if it is not a Pulse."""
    for identifier in identifiers:
        if len(identifier) == 1 and identifier[0].startswith(_PULSE_IDENTIFIER_PREFIX):
            return identifier[0][len(_PULSE_IDENTIFIER_PREFIX):] or None
    return None


class TibberPulseEntity(Entity):
    """Entity of a Tibber Pulse device. Updates are pushed, never polled."""

    _attr_has_entity_name = True
    _attr_should_poll = False
