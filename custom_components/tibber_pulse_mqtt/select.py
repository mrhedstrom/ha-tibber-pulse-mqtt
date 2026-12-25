"""The batching mode of a Pulse: on, off or paused."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import TOPIC_CONFIRMED, BatchingMode
from .entity import TibberCommandEntity, async_add_command_entities

if TYPE_CHECKING:
    from .coordinator import TibberPulseConfigEntry

# The list only talks to the hub, so Home Assistant needs no limit on updates
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TibberPulseConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the batching list of each Pulse that answers commands and reports the setting."""
    hub = entry.runtime_data

    def _supported(pulse_id: str) -> list[TibberBatchingSelect]:
        if hub.receive_topic_reply(pulse_id) not in TOPIC_CONFIRMED or hub.batching_mode(pulse_id) is None:
            return []
        return [TibberBatchingSelect(hub, pulse_id)]

    async_add_command_entities(hass, entry, async_add_entities, "select", _supported)


class TibberBatchingSelect(TibberCommandEntity, SelectEntity):
    """Whether the Pulse collects several meter telegrams per message.

    Shows what the Pulse reports in STATUS. The Tibber app pauses batching when it is
    opened, so the mode also changes without anyone choosing it here.
    """

    _attr_translation_key = "batching"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = [mode.value for mode in BatchingMode]

    def __init__(self, hub, pulse_id: str) -> None:
        super().__init__(hub, pulse_id)
        self._attr_unique_id = f"tibber_{pulse_id}_batching"

    @property
    def current_option(self) -> str | None:
        return self._hub.batching_mode(self._pulse_id)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        # A time and not the seconds left, which would be out of date until the next STATUS
        return {"paused_until": self._hub.batching_paused_until(self._pulse_id)}

    async def async_select_option(self, option: str) -> None:
        await self._hub.async_set_batching(self._pulse_id, BatchingMode(option))
