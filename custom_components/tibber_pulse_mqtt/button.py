"""Buttons that send a command to a Pulse: restart it, or ask for its status."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import TOPIC_CONFIRMED, StatusReply
from .entity import TibberCommandEntity, async_add_command_entities

if TYPE_CHECKING:
    from .coordinator import TibberPulseConfigEntry

# A button only publishes a message, so Home Assistant needs no limit on updates
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class TibberButtonDescription(ButtonEntityDescription):
    """A button and the command it sends."""

    command: str
    # How the Pulse must have answered on its receive topic to get the button
    replies: frozenset[StatusReply] = TOPIC_CONFIRMED


BUTTONS = (
    TibberButtonDescription(
        key="reboot",
        translation_key="restart",
        device_class=ButtonDeviceClass.RESTART,
        entity_category=EntityCategory.CONFIG,
        command="reboot",
    ),
    TibberButtonDescription(
        key="status",
        translation_key="request_status",
        entity_category=EntityCategory.DIAGNOSTIC,
        command="status",
        replies=frozenset({StatusReply.ANSWERED}),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TibberPulseConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the buttons of each Pulse once it has answered on its receive topic."""
    hub = entry.runtime_data

    def _supported(pulse_id: str) -> list[TibberPulseButton]:
        reply = hub.receive_topic_reply(pulse_id)
        return [
            TibberPulseButton(hub, pulse_id, description)
            for description in BUTTONS
            if reply in description.replies
        ]

    async_add_command_entities(hass, entry, async_add_entities, "button", _supported)


class TibberPulseButton(TibberCommandEntity, ButtonEntity):
    """Sends one command to the Pulse when pressed."""

    entity_description: TibberButtonDescription

    def __init__(self, hub, pulse_id: str, description: TibberButtonDescription) -> None:
        super().__init__(hub, pulse_id)
        self.entity_description = description
        self._attr_unique_id = f"tibber_{pulse_id}_{description.key}"

    async def async_press(self) -> None:
        await self._hub.async_send_command(self._pulse_id, self.entity_description.command)
