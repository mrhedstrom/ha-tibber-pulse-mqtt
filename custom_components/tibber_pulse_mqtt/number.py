"""How long a pause of batching lasts when the user starts one."""
from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.number import NumberDeviceClass, NumberMode, RestoreNumber
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import MAX_BATCHING_PAUSE, MIN_BATCHING_PAUSE, TOPIC_CONFIRMED
from .entity import TibberCommandEntity, async_add_command_entities

if TYPE_CHECKING:
    from .coordinator import TibberPulseConfigEntry

# The number is only kept in the hub, so Home Assistant needs no limit on updates
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TibberPulseConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the pause length of each Pulse that has the batching list."""
    hub = entry.runtime_data

    def _supported(pulse_id: str) -> list[TibberBatchingPauseLength]:
        if hub.receive_topic_reply(pulse_id) not in TOPIC_CONFIRMED or hub.batching_mode(pulse_id) is None:
            return []
        return [TibberBatchingPauseLength(hub, pulse_id)]

    async_add_command_entities(hass, entry, async_add_entities, "number", _supported)


class TibberBatchingPauseLength(TibberCommandEntity, RestoreNumber):
    """Used the next time "paused" is chosen. Nothing is sent when it is changed.

    The Pulse does not store it, so Home Assistant restores the value after a restart.
    """

    _attr_translation_key = "batching_pause_length"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_native_min_value = MIN_BATCHING_PAUSE
    _attr_native_max_value = MAX_BATCHING_PAUSE
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX

    def __init__(self, hub, pulse_id: str) -> None:
        super().__init__(hub, pulse_id)
        self._attr_unique_id = f"tibber_{pulse_id}_batching_pause_length"

    @property
    def native_value(self) -> int:
        return self._hub.batching_pause(self._pulse_id)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last is not None and last.native_value is not None:
            self._hub.set_batching_pause(self._pulse_id, int(last.native_value))

    async def async_set_native_value(self, value: float) -> None:
        self._hub.set_batching_pause(self._pulse_id, int(value))
        self.async_write_ha_state()
