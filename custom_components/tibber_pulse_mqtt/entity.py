"""Base class shared by every entity of the integration."""
from __future__ import annotations

from homeassistant.helpers.entity import Entity


def pulse_device_identifiers(pulse_id: str) -> set[tuple[str, ...]]:
    """Identifiers of the Pulse device. Never change them: existing devices are keyed by them."""
    return {(f"tibber_pulse_{pulse_id}",)}


class TibberPulseEntity(Entity):
    """Entity of a Tibber Pulse device. Updates are pushed, never polled."""

    _attr_has_entity_name = True
    _attr_should_poll = False
