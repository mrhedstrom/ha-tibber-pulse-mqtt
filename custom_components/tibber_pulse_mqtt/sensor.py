from __future__ import annotations

import asyncio
import logging
import math
from functools import partial
from time import monotonic
from typing import TYPE_CHECKING, Any, Callable, Dict

from homeassistant.core import HomeAssistant, callback
from homeassistant.config_entries import ConfigEntry
from homeassistant.components.sensor import (
    DEVICE_CLASS_UNITS,
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.helpers.entity import DeviceInfo, EntityCategory, async_generate_entity_id
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later

from .cloud_entity import TibberCloudEntity, async_remove_stale_cloud_entities
from .const import CLOUD_STATES, DOMAIN, PULSE_IN_USE_TIME, PULSE_SILENCE_TIMEOUT, SUBENTRY_TYPE_CLOUD_FORWARDING
from .entity import TibberPulseEntity, pulse_device_identifiers
from .util.status import filter_status, pulse_model, status_get
from .obis.full_db import (
    MBUS_FALLBACK_ATTRIBUTE_KEY,
    buffer_entry_fields,
    mbus_channel,
    mbus_device_types,
    obis_meta,
    unit_aliases,
)

if TYPE_CHECKING:
    from .coordinator import TibberPulseConfigEntry

_LOGGER = logging.getLogger(__name__)

# Entities are pushed to; Home Assistant never polls them, so it needs no limit on updates
PARALLEL_UPDATES = 0


def _metadata_for_obis(obis_code: str) -> dict:
    """Return metadata for the given OBIS code, falling back to channel 0 if needed."""
    return (
        obis_meta.get(obis_code)
        or obis_meta.get(_force_channel_zero(obis_code))
        or {}
    )

def _translation_key_for_obis(obis_code: str) -> str:
    """Return a translation key for the given OBIS code, always falling back to channel 0."""
    return _force_channel_zero(obis_code).replace(".", "_").replace(":", "_")

# Translation of the name of a sensor for an OBIS code that obis/full_db.py does not know
UNKNOWN_OBIS_TRANSLATION_KEY = "unknown_obis"


def _name_for_obis(obis_code: str) -> tuple[str, dict[str, str] | None]:
    """Return the translation key and placeholders that name the sensor of an OBIS code.

    A code without metadata has no translation of its own, so it is named by the code itself.
    """
    if _metadata_for_obis(obis_code):
        return _translation_key_for_obis(obis_code), None
    return UNKNOWN_OBIS_TRANSLATION_KEY, {"obis": obis_code}

def _force_channel_zero(obis_code: str) -> str:
    """Return the OBIS code with channel set to 0 (e.g., 1-0:1.8.0)."""
    medium_channel, rest = obis_code.split(":", 1)
    medium, _channel = medium_channel.split("-", 1)
    return f"{medium}-0:{rest}"


def _mbus_type_key(device_type: int | None) -> str | None:
    """Translation and attribute key of an M-Bus device type, None if unknown."""
    info = mbus_device_types.get(device_type) if device_type is not None else None
    return info["key"] if info else None


def _mbus_reading_meta(obis_code: str, raw_unit: str | None, device_type: int | None) -> dict:
    """Metadata of a sub-meter reading: the unit comes from the telegram, the class from its type."""
    meta = dict(obis_meta.get(_force_channel_zero(obis_code), {}))
    meta.pop("unit_from_payload", None)
    if not raw_unit:
        return meta
    unit = unit_aliases.get(raw_unit, raw_unit)
    meta["unit"] = unit
    info = mbus_device_types.get(device_type) if device_type is not None else None
    device_class = info.get("device_class") if info else None
    if device_class is not None and unit in DEVICE_CLASS_UNITS.get(device_class, ()):
        meta["device_class"] = device_class
    return meta


def _unique_id_for_obis(dev_id: str, obis_code: str) -> str:
    """Return the stable unique ID used for an OBIS sensor."""
    return f"tibber_{dev_id}_{obis_code.replace(':','_').replace('.','_')}"


def _attribute_name_for_obis(obis_code: str, meta: dict[str, Any]) -> str:
    """Return the attribute key used for an attribute-only OBIS code."""
    return meta.get(
        "attribute_name",
        obis_code.replace(":", "_").replace(".", "_"),
    )


def _whole_number(value: Any) -> Any:
    """Return a float without a fractional part as an int, anything else unchanged."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _buffer_events(buffer: Dict[str, Any]) -> list[Dict[str, Any]]:
    """Turn the decoded entries of an event buffer into attribute entries.

    Entries are named by buffer_entry_fields when the buffer names a known value code and the
    unit matches; otherwise they keep the generic names timestamp, value and unit.
    """
    fields = buffer_entry_fields.get(buffer.get("obis"))
    events: list[Dict[str, Any]] = []
    for entry in buffer.get("entries", []):
        known = fields is not None and entry.get("unit") == fields["unit"]
        event: Dict[str, Any] = {
            (fields["timestamp"] if known else "timestamp"): entry.get("timestamp"),
            (fields["value"] if known else "value"): entry.get("value"),
        }
        if "summer_time" in entry:
            event["summer_time"] = entry["summer_time"]
        if not known and "unit" in entry:
            event["unit"] = entry["unit"]
        events.append(event)
    return events


ALLOWED_STATUS_ATTRIBUTES = (
    "hwmodel",
    "rssi",
    "ssid",
    "Build",
    "Hw",
    "ID",
    "IP",
    "Uptime",
    "baud",
    "ntc",
    "dsmr",
    "heap",
)

def _mbus_attribute_name(device_type_key: str | None) -> str:
    """Attribute that holds the identifier of a sub-meter, named by its type."""
    return f"{device_type_key or MBUS_FALLBACK_ATTRIBUTE_KEY}_meter_serial"


_UNRECORDED_ATTRIBUTES: frozenset[str] = (
    frozenset(ALLOWED_STATUS_ATTRIBUTES)
    .union(
        _attribute_name_for_obis(obis_code, meta)
        for obis_code, meta in obis_meta.items()
        if meta.get("attribute_only")
    )
    .union(_mbus_attribute_name(info["key"]) for info in mbus_device_types.values())
    .union({_mbus_attribute_name(None)})
    .union(
        meta["buffer_attribute"]
        for meta in obis_meta.values()
        if meta.get("buffer_attribute")
    )
)


# --- Unit conversion: OBIS -> target (full_db.py) ---
UNIT_SCALE = {
    ("kWh",  "Wh"):    1000.0,
    ("Wh",   "kWh"):   0.001,
    ("kW",   "W"):     1000.0,
    ("W",    "kW"):    0.001,
    ("kVArh","VArh"):  1000.0,
    ("VArh", "kVArh"): 0.001,
    ("kVAr", "VAr"):   1000.0,
    ("VAr",  "kVAr"):  0.001,
}

def convert_unit_value(value, raw_unit: str | None, target_unit: str | None):
    """Convert a numeric value from its raw OBIS unit into the desired target unit if known."""
    if not isinstance(value, (int, float)):
        return value
    if not raw_unit or not target_unit or raw_unit == target_unit:
        return value
    factor = UNIT_SCALE.get((raw_unit, target_unit))
    return value * factor if factor is not None else value


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TibberPulseConfigEntry,
    async_add_entities: AddEntitiesCallback
) -> None:
    """Home Assistant platform bootstrap for Tibber Local sensors."""
    hub = entry.runtime_data
    manager = SensorManager(hass, entry, async_add_entities)
    manager.set_broker_connected(hub.broker_connected)
    entry.async_on_unload(manager.async_cancel_timers)
    hub.sensor_manager = manager

    # Attached to the Pulse device, not to the subentry. See async_remove_stale_cloud_entities.
    async_remove_stale_cloud_entities(hass, entry, "sensor")
    for subentry in entry.get_subentries_of_type(SUBENTRY_TYPE_CLOUD_FORWARDING):
        async_add_entities([TibberCloudConnectionSensor(hub, subentry)])

    _LOGGER.info("Tibber Local sensor platform initialized")


class SensorManager:
    """Creates and updates Tibber sensors in a race-safe and idempotent way."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback):
        self.hass = hass
        self.entry = entry
        self.async_add_entities = async_add_entities

        # Local cache of entity instances by unique_id
        self._entities: dict[str, TibberSensor] = {}

        # Translation and unit caches
        self._obis_units: dict[str, str] = {}  # OBIS code -> last-seen raw unit

        # Meter serial (0-0:96.1.1) per device (pulse_id)
        self._meter_ids: Dict[str, str] = {}

        self._device_attributes: Dict[str, Dict[str, Any]] = {}

        # M-Bus device type (decimal, 0-n:24.1.0) per device (pulse_id) and channel n
        self._mbus_types: Dict[str, Dict[int, int]] = {}
        # Event buffers (e.g. 1-0:99.97.0) per device (pulse_id) and OBIS code, as attribute entries
        self._obis_buffers: Dict[str, Dict[str, list[Dict[str, Any]]]] = {}

        # Creation guard (prevents duplicate creation in races)
        self._creating: set[str] = set()
        self._create_lock = asyncio.Lock()

        # Pulses another entry already owns the sensors of (warned about once each)
        self._foreign_pulses: set[str] = set()

        # Availability: the broker connection, and Pulses that have stopped sending
        self._broker_connected = True
        self._silent: set[str] = set()
        self._silence_timers: dict[str, Callable[[], None]] = {}
        self._last_message: dict[str, float] = {}  # Pulse ID -> monotonic time of its last message

    # ----------------------------- availability ------------------------------

    def _is_available(self, dev_id: str) -> bool:
        return self._broker_connected and dev_id not in self._silent

    def diagnostics(self, dev_id: str) -> Dict[str, Any]:
        """The sensors of one Pulse as they are now, for diagnostics. Nothing is redacted here."""
        sensors = sorted(
            (ent for ent in self._entities.values() if ent.dev_id == dev_id), key=lambda ent: ent.obis_code
        )
        return {
            "available": self._is_available(dev_id),
            "sensors": [
                {
                    "obis": ent.obis_code,
                    "value": ent.native_value,
                    "unit": ent.meta.get("unit"),
                    "device_class": ent.meta.get("device_class"),
                }
                for ent in sensors
            ],
            "device_attributes": dict(self._device_attributes.get(dev_id, {})),
        }

    def _refresh_availability(self, dev_id: str | None = None) -> None:
        """Push the current availability to the sensors of one Pulse, or of all."""
        for ent in self._entities.values():
            if dev_id is None or ent.dev_id == dev_id:
                ent.set_available(self._is_available(ent.dev_id))

    def set_broker_connected(self, connected: bool) -> None:
        """The MQTT broker connection came or went; the sensors follow it."""
        if self._broker_connected == connected:
            return
        self._broker_connected = connected
        self._refresh_availability()

    def _pulse_seen(self, dev_id: str) -> None:
        """A message from this Pulse arrived: it is alive, and the silence timer starts over."""
        self._last_message[dev_id] = monotonic()
        cancel = self._silence_timers.pop(dev_id, None)
        if cancel is not None:
            cancel()
        if dev_id in self._silent:
            self._silent.discard(dev_id)
            _LOGGER.info("Pulse %s is sending data again", dev_id)
            self._refresh_availability(dev_id)
        self._silence_timers[dev_id] = async_call_later(
            self.hass, PULSE_SILENCE_TIMEOUT, partial(self._pulse_silent, dev_id)
        )

    def _pulse_silent(self, dev_id: str, _now: Any = None) -> None:
        """No message for too long: log it once and mark the sensors unavailable."""
        self._silence_timers.pop(dev_id, None)
        if dev_id in self._silent:
            return
        self._silent.add(dev_id)
        _LOGGER.info(
            "Pulse %s has not sent anything for %d minutes, so its sensors are unavailable "
            "until it sends again",
            dev_id,
            PULSE_SILENCE_TIMEOUT // 60,
        )
        self._refresh_availability(dev_id)

    def is_sending(self, dev_id: str) -> bool:
        """True if the Pulse has sent anything within PULSE_IN_USE_TIME."""
        last = self._last_message.get(dev_id)
        return last is not None and monotonic() - last < PULSE_IN_USE_TIME

    @callback
    def async_forget_pulse(self, dev_id: str) -> None:
        """Drop everything kept for a Pulse whose device the user deleted.

        Its entities are removed with the device, so the objects must go too: if the Pulse
        comes back, its sensors are created again instead of updating removed entities.
        """
        cancel = self._silence_timers.pop(dev_id, None)
        if cancel is not None:
            cancel()
        self._silent.discard(dev_id)
        self._foreign_pulses.discard(dev_id)
        self._last_message.pop(dev_id, None)
        for unique_id in [uid for uid, ent in self._entities.items() if ent.dev_id == dev_id]:
            del self._entities[unique_id]
        for per_pulse in (self._meter_ids, self._device_attributes, self._mbus_types, self._obis_buffers):
            per_pulse.pop(dev_id, None)

    @callback
    def async_cancel_timers(self) -> None:
        """Stop the silence timers; called when the entry is unloaded."""
        for cancel in self._silence_timers.values():
            cancel()
        self._silence_timers.clear()


    def set_obis_units(self, units_map: dict[str, str] | None):
        """Set last-seen raw unit mapping per OBIS code (used for conversion)."""
        if units_map:
            self._obis_units.update(units_map)

    def set_mbus_device_types(self, dev_id: str, types: dict[int, int] | None):
        """Remember the M-Bus device type of each channel (from 0-n:24.1.0)."""
        if types:
            self._mbus_types.setdefault(dev_id, {}).update(types)
    def set_obis_buffers(self, dev_id: str, buffers: dict[str, dict[str, Any]] | None):
        """Remember the entries of each event buffer and pass them to the sensor of the buffer."""
        for obis_code, buffer in (buffers or {}).items():
            events = _buffer_events(buffer)
            known = self._obis_buffers.setdefault(dev_id, {})
            if known.get(obis_code) == events:
                continue
            known[obis_code] = events
            ent = self._entities.get(_unique_id_for_obis(dev_id, obis_code))
            if ent is not None:
                ent.set_events(events)

    def has_entity(self, unique_id: str) -> bool:
        """True if this manager has created the sensor with this unique ID."""
        return unique_id in self._entities

    def _owned_by_other_entry(self, unique_id: str, registered_entity_id: str | None) -> bool:
        """True if a sensor with this unique ID belongs to another config entry.

        That happens when two entries receive the same Pulse, for example Home
        Assistant MQTT and an external broker that is the same broker. The sensors
        of the entry that got there first stay; Home Assistant would otherwise log an
        error for every sensor of the second one.
        """
        own_id = getattr(self.entry, "entry_id", None)
        if registered_entity_id:
            registered = er.async_get(self.hass).async_get(registered_entity_id)
            owner = registered.config_entry_id if registered else None
            if owner and owner != own_id:
                return True
        config_entries = getattr(self.hass, "config_entries", None)
        if config_entries is None:
            return False
        for other in config_entries.async_entries(DOMAIN):
            if other.entry_id == own_id:
                continue
            manager = getattr(getattr(other, "runtime_data", None), "sensor_manager", None)
            if manager is not None and manager.has_entity(unique_id):
                return True
        return False

    async def add_or_update(
        self,
        dev_id: str,           # pulse_id
        obis_code: str,
        value: Any,
        status: Dict[str, Any] | None
    ):
        """
        Add or update one OBIS sensor bound to a canonical device (pulse_id).
        Robust against user-renamed entity_ids.
        """
        unique_id = _unique_id_for_obis(dev_id, obis_code)
        raw_unit = self._obis_units.get(obis_code) if hasattr(self, "_obis_units") else None
        self._pulse_seen(dev_id)

        meta = _metadata_for_obis(obis_code)
        translation_key: str | None = None
        translation_placeholders: dict[str, str] | None = None

        device_types = self._mbus_types.get(dev_id, {})
        identifier_channel = mbus_channel(obis_code, "identifier")
        reading_channel = mbus_channel(obis_code, "reading")
        if identifier_channel is not None:
            # The identifier of a sub-meter, not of the meter itself
            self.update_device_attribute(
                dev_id,
                _mbus_attribute_name(_mbus_type_key(device_types.get(identifier_channel))),
                value,
            )
            return
        if reading_channel is not None:
            device_type = device_types.get(reading_channel)
            meta = _mbus_reading_meta(obis_code, raw_unit, device_type)
            type_key = _mbus_type_key(device_type)
            translation_key = _translation_key_for_obis(obis_code)
            if type_key:
                translation_key = f"{translation_key}_{type_key}"
            else:
                translation_placeholders = {"channel": str(reading_channel)}

        if meta.get("attribute_only"):
            attr_name = _attribute_name_for_obis(obis_code, meta)
            if meta.get("as_integer"):
                value = _whole_number(value)

            self.update_device_attribute(
                dev_id,
                attr_name,
                value,
            )
            return

        # Entity Registry lookup
        reg = er.async_get(self.hass)
        er_entry_entity_id = reg.async_get_entity_id("sensor", DOMAIN, unique_id)

        # Runtime instance lookup
        ent = self._entities.get(unique_id)

        if ent is None and self._owned_by_other_entry(unique_id, er_entry_entity_id):
            if dev_id not in self._foreign_pulses:
                self._foreign_pulses.add(dev_id)
                _LOGGER.warning(
                    "Pulse %s is already received by another Tibber Pulse MQTT entry, so this "
                    "entry (%s) does not create its sensors. Two entries listen to the same "
                    "Pulse, for example Home Assistant MQTT and an external broker that is "
                    "the same broker. Remove or change one of them.",
                    dev_id,
                    getattr(self.entry, "title", None) or getattr(self.entry, "entry_id", "?"),
                )
            return

        # Target unit from entity meta or OBIS database
        target_unit = ent.meta.get("unit") if ent else meta.get("unit")

        # Ignore values until the unit is known (prevents unscaled Wh vs kWh jumps)
        if target_unit and not raw_unit:
            _LOGGER.debug(
                "Skipping update for %s: target unit '%s' requires known raw unit",
                obis_code,
                target_unit,
            )
            return

        # Compute scaled value
        scaled_value = convert_unit_value(value, raw_unit, target_unit)

        # Create or recreate entity if not yet in runtime cache
        if ent is None:
            async with self._create_lock:
                # Double-check after locking
                ent = self._entities.get(unique_id)
                if ent is None:
                    ent = TibberSensor(
                        unique_id=unique_id,
                        dev_id=dev_id,
                        obis_code=obis_code,
                        meta=meta,
                        status=status or {},
                        meter_id=self._meter_ids.get(dev_id),
                        device_attributes=self._device_attributes.get(dev_id),
                        translation_key=translation_key,
                        translation_placeholders=translation_placeholders,
                        events=self._obis_buffers.get(dev_id, {}).get(obis_code),
                    )
                    ent.set_state(scaled_value)
                    ent.set_available(self._is_available(dev_id))

                    if not er_entry_entity_id:
                        # First-time creation, generate suggested entity_id
                        ent.entity_id = async_generate_entity_id(
                            "sensor.{}",
                            unique_id,
                            hass=self.hass,
                        )

                    self._entities[unique_id] = ent
                    self.async_add_entities([ent])
                    return

        # Update existing entity
        ent.set_status(status or {})
        ent.set_state(scaled_value)

    def update_device_attribute(
        self,
        dev_id: str,
        attr_name: str,
        value: Any,
    ):
        """Store a device-level attribute and propagate it to all entities."""
        attrs = self._device_attributes.setdefault(dev_id, {})
        if attrs.get(attr_name) == value:
            return
        attrs[attr_name] = value

        for ent in self._entities.values():
            if getattr(ent, "_dev_id", None) == dev_id:
                ent.set_device_attributes(attrs)

    def update_status_for_device(self, dev_id: str, status: Dict[str, Any]):
        """Propagate status attributes to all entities of the device (dev_id = pulse_id)."""
        self._pulse_seen(dev_id)
        for ent in self._entities.values():
            if getattr(ent, "_dev_id", None) == dev_id:
                ent.set_status(status)

    def update_meter_id_for_device(self, pulse_id: str, meter_id: str):
        """
        Set the meter serial (OBIS 0-0:96.1.1) for the device and propagate to its entities.
        """
        if self._meter_ids.get(pulse_id) == meter_id:
            return
        self._meter_ids[pulse_id] = meter_id
        for ent in self._entities.values():
            if getattr(ent, "_dev_id", None) == pulse_id:
                ent.set_meter_id(meter_id)


class TibberSensor(TibberPulseEntity, SensorEntity):
    _unrecorded_attributes = _attr_unrecorded_attributes = _UNRECORDED_ATTRIBUTES

    def __init__(
        self,
        unique_id: str,
        dev_id: str,     # pulse_id
        obis_code: str,
        meta: Dict[str, Any],
        status: Dict[str, Any],
        meter_id: str | None = None,
        device_attributes: Dict[str, Any] | None = None,
        translation_key: str | None = None,
        translation_placeholders: Dict[str, str] | None = None,
        events: list[Dict[str, Any]] | None = None,
    ):
        self._attr_unique_id = unique_id
        if translation_key is None:
            translation_key, translation_placeholders = _name_for_obis(obis_code)
        self._attr_translation_key = translation_key
        if translation_placeholders:
            self._attr_translation_placeholders = translation_placeholders

        self._dev_id = dev_id          # Canonical device key = pulse_id
        self._obis = obis_code
        self._status = status or {}

        self.meta = meta or _metadata_for_obis(obis_code)

        self._state = None
        self._meter_id = meter_id
        self._device_attributes = dict(device_attributes) if device_attributes else {}
        self._events = events
        self._added_to_hass = False
        self._attr_available = True

        # Target unit from OBIS metadata
        unit = self.meta.get("unit")
        if unit:
            self._attr_native_unit_of_measurement = unit

        # UI precision
        display_precision = self.meta.get("display_precision")
        if display_precision is not None:
            self._attr_suggested_display_precision = display_precision

        if "device_class" in self.meta:
            self._attr_device_class = self.meta["device_class"]
        if "state_class" in self.meta:
            self._attr_state_class = self.meta["state_class"]
        if "entity_category" in self.meta:
            self._attr_entity_category = self.meta["entity_category"]
        if "entity_registry_enabled_default" in self.meta:
            self._attr_entity_registry_enabled_default = self.meta["entity_registry_enabled_default"]

    @property
    def device_info(self) -> DeviceInfo:
        """Return info for the parent device (keyed by pulse_id)."""
        identifiers = pulse_device_identifiers(self._dev_id)

        model = pulse_model(self._status)

        di: Dict[str, Any] = {
            "identifiers": identifiers,
            "manufacturer": "Tibber",
            "model": model,
            "name": f"Tibber {model} ({self._dev_id})",
            "sw_version": status_get(self._status, "Build"),
            "hw_version": status_get(self._status, "Hw"),
        }

        # Optional: expose meter serial (0-0:96.1.1) as a "connection"
        if self._meter_id:
            di["connections"] = {("meter_serial", str(self._meter_id))}

        return DeviceInfo(**di)

    @property
    def native_value(self):
        return self._state

    @property
    def extra_state_attributes(self):
        """Expose status fields and shared OBIS device attributes."""
        attrs = {}

        if self._status:
            attrs.update(
                filter_status(self._status, ALLOWED_STATUS_ATTRIBUTES)
            )

        attrs.update(self._device_attributes)

        buffer_attribute = self.meta.get("buffer_attribute")
        if buffer_attribute and self._events is not None:
            attrs[buffer_attribute] = self._events

        return attrs or None

    def _schedule_state_write(self):
        """Schedule async_write_ha_state on the HA event loop thread-safely."""
        if not self.enabled:
            return
        if getattr(self, "hass", None):
            loop = self.hass.loop
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None
            # If already on the HA loop, write immediately; else schedule thread-safe
            if running_loop is loop:
                try:
                    self.async_write_ha_state()
                except Exception:
                    pass
            else:
                try:
                    loop.call_soon_threadsafe(self.async_write_ha_state)
                except Exception:
                    # As a last resort, ignore; HA will refresh soon anyway
                    pass

    @property
    def is_cumulative(self) -> bool:
        """Check if this sensor is a cumulative counter based on state_class metadata."""
        if getattr(self, "_attr_state_class", None) == SensorStateClass.TOTAL_INCREASING:
            return True
        if self.meta.get("state_class") == SensorStateClass.TOTAL_INCREASING:
            return True
        return False

    def set_events(self, events: list[Dict[str, Any]]):
        """Set the entries of the event buffer exposed as an attribute; write if they changed."""
        if self._events == events:
            return
        self._events = events
        if getattr(self, "_added_to_hass", False):
            self._schedule_state_write()

    def set_device_attributes(self, attrs: Dict[str, Any]):
        """Set shared device-level attributes."""
        self._device_attributes = dict(attrs) if attrs else {}

    def set_state(self, value: Any):
        """Set internal state; write only after entity is added to HA, on the HA loop."""
        if self.is_cumulative:
            if value is None:
                _LOGGER.debug(
                    "Skipping None update for cumulative sensor %s (retaining: %s)",
                    self._obis,
                    self._state,
                )
                return

            try:
                numeric_val = float(value)
            except (ValueError, TypeError):
                _LOGGER.warning(
                    "Skipping non-numeric update %r for cumulative sensor %s (retaining: %s)",
                    value,
                    self._obis,
                    self._state,
                )
                return

            if math.isnan(numeric_val) or math.isinf(numeric_val):
                _LOGGER.warning(
                    "Skipping invalid numeric reading (%s) for cumulative sensor %s (retaining: %s)",
                    numeric_val,
                    self._obis,
                    self._state,
                )
                return

            if numeric_val < 0:
                _LOGGER.warning(
                    "Skipping negative reading (%s) for cumulative sensor %s (retaining: %s)",
                    numeric_val,
                    self._obis,
                    self._state,
                )
                return

            value = numeric_val

        if self.meta.get("as_integer"):
            value = _whole_number(value)

        if self._state == value and type(self._state) is type(value):
            return

        self._state = value
        if getattr(self, "_added_to_hass", False):
            self._schedule_state_write()

    def set_status(self, status: Dict[str, Any]):
        """Set internal status attributes."""
        self._status = status or {}

    def set_meter_id(self, meter_id: str):
        """Set meter serial (0-0:96.1.1)."""
        self._meter_id = meter_id

    @property
    def dev_id(self) -> str:
        """Pulse ID of the device this sensor belongs to."""
        return self._dev_id

    @property
    def obis_code(self) -> str:
        """OBIS code this sensor shows."""
        return self._obis

    def set_available(self, available: bool) -> None:
        """Mark the sensor available or not; write the state if that changed it."""
        if self._attr_available == available:
            return
        self._attr_available = available
        if getattr(self, "_added_to_hass", False):
            self._schedule_state_write()

    async def async_added_to_hass(self):
        """Mark entity as added and perform the first write if state is buffered."""
        self._added_to_hass = True
        if self._state is not None:
            # We are on the HA loop here; safe to call directly
            try:
                self.async_write_ha_state()
            except Exception:
                pass


class TibberCloudConnectionSensor(TibberCloudEntity, SensorEntity):
    """Diagnostic sensor showing the state of a Pulse's Tibber Cloud connection."""

    _attr_translation_key = "cloud_connection"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_options = list(CLOUD_STATES)

    def __init__(self, hub, subentry) -> None:
        super().__init__(hub, subentry)
        self._attr_unique_id = f"tibber_{self._pulse_id}_cloud_connection"

    @property
    def native_value(self) -> str:
        return self._hub.cloud_state(self._pulse_id)
