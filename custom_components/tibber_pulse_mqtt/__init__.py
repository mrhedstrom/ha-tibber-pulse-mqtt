from __future__ import annotations
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, CONF_DEBUG_LOG_COMPONENT
from .views import RawCaptureDownloadView

from homeassistant.helpers import config_validation as cv

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[str] = ["sensor", "switch"]

async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    # Nothing to do for YAML setup; we use config entries.
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    from .coordinator import TibberLocalHub

    # Register the raw capture download view for serving raw captures.
    hass.http.register_view(
        RawCaptureDownloadView(hass)
    )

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
    return True


async def _update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Handle options/data updates from the config flow."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload platforms and stop the hub cleanly."""
    hub: TibberLocalHub | None = getattr(entry, "runtime_data", None)

    # First unload platforms (entities detach).
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    # Then stop the hub. Home Assistant drops entry.runtime_data on unload, so a fresh
    # setup creates a fresh hub.
    if hub:
        await hub.async_stop()

    return ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete what the integration stored for a removed entry."""
    from homeassistant.helpers.storage import Store

    from .cloud_issues import async_remove_issues_of_entry

    # Repairs of a removed hub cannot be fixed or ignored any more, so remove them too.
    async_remove_issues_of_entry(hass, entry.entry_id)
    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.cloud_forwarding").async_remove()


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Explicit reload helper if you need one in the future."""
    await async_unload_entry(hass, entry)
    await async_setup_entry(hass, entry)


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