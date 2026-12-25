"""Switches for the Tibber Cloud forwarding and the data compression of a Pulse."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .cloud_entity import TibberCloudEntity, async_remove_stale_cloud_entities
from .const import DOMAIN, SUBENTRY_TYPE_CLOUD_FORWARDING, TOPIC_CONFIRMED
from .entity import TibberCommandEntity, async_add_command_entities

if TYPE_CHECKING:
    from .coordinator import TibberPulseConfigEntry

_LOGGER = logging.getLogger(__name__)

# The switches only talk to the hub, so Home Assistant needs no limit on updates
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TibberPulseConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add a switch per Tibber Cloud forwarding, and one per Pulse with a compression setting."""
    hub = entry.runtime_data
    # Attached to the Pulse device, not to the subentry. See async_remove_stale_cloud_entities.
    async_remove_stale_cloud_entities(hass, entry, "switch")
    for subentry in entry.get_subentries_of_type(SUBENTRY_TYPE_CLOUD_FORWARDING):
        async_add_entities([TibberCloudForwardingSwitch(hub, subentry)])

    def _supported(pulse_id: str) -> list[TibberCompressionSwitch]:
        # How the compressed data of a Pulse HAN (DLMS) looks is not known, so it could not be read
        if (
            hub.receive_topic_reply(pulse_id) not in TOPIC_CONFIRMED
            or hub.compression(pulse_id) is None
            or hub.dispatcher.sends_dlms(pulse_id) is not False
        ):
            return []
        return [TibberCompressionSwitch(hub, pulse_id)]

    async_add_command_entities(hass, entry, async_add_entities, "switch", _supported)


class TibberCloudForwardingSwitch(TibberCloudEntity, SwitchEntity):
    """On: data is forwarded to Tibber Cloud. Off: the connection is closed.

    The choice is kept by the hub, not in the subentry, because changing the subentry
    would reload the whole integration.
    """

    _attr_translation_key = "cloud_forwarding"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, hub, subentry) -> None:
        super().__init__(hub, subentry)
        self._attr_unique_id = f"tibber_{self._pulse_id}_cloud_forwarding"

    @property
    def is_on(self) -> bool:
        return self._hub.cloud_enabled(self._pulse_id)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set(False)

    async def _async_set(self, enabled: bool) -> None:
        try:
            await self._hub.async_set_cloud_enabled(self._pulse_id, enabled)
        except (KeyError, TypeError, ValueError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="cloud_forwarding_change_failed",
                translation_placeholders={"pulse_id": self._pulse_id, "error": str(err)},
            ) from err


class TibberCompressionSwitch(TibberCommandEntity, SwitchEntity):
    """Whether the Pulse compresses batched data. Every change restarts the Pulse.

    Shows what the Pulse reports in STATUS, so a change shows once it has restarted.
    """

    _attr_translation_key = "compression"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False

    def __init__(self, hub, pulse_id: str) -> None:
        super().__init__(hub, pulse_id)
        self._attr_unique_id = f"tibber_{pulse_id}_compression"

    @property
    def is_on(self) -> bool | None:
        return self._hub.compression(self._pulse_id)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._hub.async_set_compression(self._pulse_id, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._hub.async_set_compression(self._pulse_id, False)
