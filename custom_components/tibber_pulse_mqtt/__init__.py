from __future__ import annotations
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.device_registry import DeviceEntry
    from homeassistant.helpers.typing import ConfigType

    from .coordinator import TibberPulseConfigEntry

from homeassistant.exceptions import ConfigEntryError, HomeAssistantError

from .const import (
    CONF_DEBUG_LOG_COMPONENT,
    CONF_PULSE_ID,
    DOMAIN,
    OPTION_KEYS,
    PULSE_IN_USE_TIME,
    SUBENTRY_TYPE_CLOUD_FORWARDING,
)
from .entity import pulse_id_of_device
from .views import RawCaptureDownloadView

from homeassistant.helpers import config_validation as cv

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[str] = ["button", "number", "select", "sensor", "switch"]

async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up what all entries share. There is no YAML configuration."""
    # Once per start: a view cannot be removed, so registering it with every entry
    # setup would add another route for the same URL at every reload.
    hass.http.register_view(RawCaptureDownloadView(hass))
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: TibberPulseConfigEntry) -> None:
    """Bring an entry stored by an older version up to date."""
    if entry.version > 1:
        # Stored by a newer version of the integration, which this one cannot read
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="entry_from_newer_version",
        )

    if entry.minor_version < 2:
        # Before 1.2 the options flow could change every setting, so options override
        # data. Since then the connection is entry data, changed with Reconfigure, and
        # the options hold only the debug and capture flags.
        merged = {**entry.data, **entry.options}
        hass.config_entries.async_update_entry(
            entry,
            data={key: value for key, value in merged.items() if key not in OPTION_KEYS},
            options={key: value for key, value in merged.items() if key in OPTION_KEYS},
            minor_version=2,
        )
        _LOGGER.debug("Migrated entry %s to version 1.2", entry.entry_id)


async def async_setup_entry(hass: HomeAssistant, entry: TibberPulseConfigEntry) -> None:
    from .coordinator import TibberLocalHub

    # Register update listener (and ensure it is removed on unload).
    unsub_update = entry.add_update_listener(_update_listener)
    entry.async_on_unload(unsub_update)

    # Apply dynamic logging preference from entry data/options.
    cfg = {**entry.data, **entry.options}
    await _apply_component_logging(hass, cfg.get(CONF_DEBUG_LOG_COMPONENT, False))

    # Create and start the hub (exactly once per setup).
    hub = TibberLocalHub(hass, entry)
    entry.runtime_data = hub

    # Start hub BEFORE forwarding platforms so entities can attach to a live backend.
    try:
        await hub.async_start()
    except BaseException:
        # Do not leave a half started hub (dispatcher workers, MQTT clients) behind
        # when Home Assistant retries the setup or gives up.
        await hub.async_stop()
        raise

    # Forward platforms (sensor, …)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def _update_listener(hass: HomeAssistant, entry: TibberPulseConfigEntry) -> None:
    """Handle options/data updates from the config flow."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: TibberPulseConfigEntry) -> None:
    """Unload platforms and stop the hub cleanly."""
    hub = getattr(entry, "runtime_data", None)

    # First unload platforms (entities detach). This raises if a platform could not be
    # unloaded: its entities are still there, so the hub keeps running for them and
    # Home Assistant marks the unload as failed.
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)

    # Then stop the hub. Home Assistant drops entry.runtime_data on unload, so a fresh
    # setup creates a fresh hub.
    if hub:
        await hub.async_stop()


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: TibberPulseConfigEntry, device: DeviceEntry
) -> bool:
    """Let the user delete a Pulse that is gone, but never one that is still in use.

    Devices are never removed automatically: a Pulse may be unplugged for a while.
    """
    pulse_id = pulse_id_of_device(device.identifiers)
    if pulse_id is None:
        return True
    if any(
        subentry.subentry_type == SUBENTRY_TYPE_CLOUD_FORWARDING and subentry.data.get(CONF_PULSE_ID) == pulse_id
        for subentry in entry.subentries.values()
    ):
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="pulse_has_forwarding",
            translation_placeholders={"pulse_id": pulse_id},
        )
    hub = getattr(entry, "runtime_data", None)
    if hub is None:
        return True  # the entry is not running, so nothing is sending to it
    if hub.pulse_is_sending(pulse_id):
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="pulse_still_sending",
            translation_placeholders={"pulse_id": pulse_id, "seconds": str(PULSE_IN_USE_TIME)},
        )
    hub.async_forget_pulse(pulse_id)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: TibberPulseConfigEntry) -> None:
    """Delete what the integration stored for a removed entry."""
    from homeassistant.helpers.storage import Store

    from .cloud_issues import async_remove_issues_of_entry

    # Repairs of a removed hub cannot be fixed or ignored any more, so remove them too.
    async_remove_issues_of_entry(hass, entry.entry_id)
    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.cloud_forwarding").async_remove()


async def _apply_component_logging(hass: HomeAssistant, enable_debug: bool) -> None:
    """Dynamically adjust logger level for this custom component."""
    # Prefer using the logger service if available
    if hass.services.has_service("logger", "set_level"):
        level = "debug" if enable_debug else "info"
        await hass.services.async_call(
            "logger",
            "set_level",
            {f"custom_components.{DOMAIN}": level},
            blocking=False,
        )
    else:
        # Fallback to python logger level on the component logger itself
        level = logging.DEBUG if enable_debug else logging.INFO
        logging.getLogger(f"custom_components.{DOMAIN}").setLevel(level)