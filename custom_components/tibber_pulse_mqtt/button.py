"""Buttons that send a command to a Pulse: restart it, or ask for its status."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import StatusReply
from .entity import TibberCommandEntity, owned_by_other_entry

if TYPE_CHECKING:
    from .coordinator import TibberPulseConfigEntry

# A button only publishes a message, so Home Assistant needs no limit on updates
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class TibberButtonDescription(ButtonEntityDescription):
    """A button and the command it sends."""

    command: str
    # How the Pulse must have answered on its receive topic to get the button
    replies: frozenset[StatusReply] = frozenset({StatusReply.ANSWERED, StatusReply.UNKNOWN_COMMAND})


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
    added: set[str] = set()

    @callback
    def _pulse_changed(pulse_id: str | None) -> None:
        if pulse_id is None:
            return  # only the availability of all Pulses changed
        known = pulse_id in hub.dispatcher.discovered_pulses
        reply = hub.receive_topic_reply(pulse_id)
        new = []
        for description in BUTTONS:
            button = TibberPulseButton(hub, pulse_id, description)
            unique_id = button.unique_id
            if not known:
                # Deleted by the user: its buttons are created again if it comes back
                added.discard(unique_id)
            elif (
                unique_id not in added
                and reply in description.replies
                and not owned_by_other_entry(hass, entry, "button", unique_id)
            ):
                added.add(unique_id)
                new.append(button)
        if new:
            async_add_entities(new)

    entry.async_on_unload(hub.async_add_pulse_listener(_pulse_changed))
    # A Pulse can answer before this platform is set up
    for pulse_id in hub.dispatcher.discovered_pulses:
        _pulse_changed(pulse_id)


class TibberPulseButton(TibberCommandEntity, ButtonEntity):
    """Sends one command to the Pulse when pressed."""

    entity_description: TibberButtonDescription

    def __init__(self, hub, pulse_id: str, description: TibberButtonDescription) -> None:
        super().__init__(hub, pulse_id)
        self.entity_description = description
        self._attr_unique_id = f"tibber_{pulse_id}_{description.key}"

    async def async_press(self) -> None:
        await self._hub.async_send_command(self._pulse_id, self.entity_description.command)
