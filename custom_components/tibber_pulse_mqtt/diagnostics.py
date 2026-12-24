"""Diagnostics download for the hub entry and for each Pulse device.

Nothing in it identifies the user or a Pulse: broker login and host, the Pulse ID, the AWS
thing name in topics, Wi-Fi and network details and meter serial numbers are left out or
replaced. Firmware, model, units and the decoding counters are kept, since those are what a
developer needs to look into a problem.
"""
from __future__ import annotations

import re
from typing import Any

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntry

from .const import (
    CONF_CAFILE,
    CONF_CERTFILE,
    CONF_CLIENT_ID,
    CONF_CLOUD_HOST,
    CONF_CLOUD_PUBLISH_TOPIC,
    CONF_CLOUD_RECEIVE_TOPIC,
    CONF_HOST,
    CONF_KEYFILE,
    CONF_LOCAL_TOPIC,
    CONF_PASSWORD,
    CONF_PULSE_ID,
    CONF_SUBSCRIBE,
    CONF_USERNAME,
    SUBENTRY_TYPE_CLOUD_FORWARDING,
)
from .coordinator import TibberLocalHub, TibberPulseConfigEntry
from .entity import pulse_device_identifiers
from .obis.full_db import obis_meta
from .raw_capture import SAFE_STATUS_KEYS, is_sensitive_obis
from .util.status import pulse_model

# Connection settings that identify the user, their network or their files
TO_REDACT = {CONF_HOST, CONF_USERNAME, CONF_PASSWORD, CONF_CLIENT_ID, CONF_CAFILE, CONF_CERTFILE, CONF_KEYFILE}

# Settings that hold an MQTT topic, which may contain the AWS thing name
_TOPIC_KEYS = (CONF_SUBSCRIBE, CONF_LOCAL_TOPIC, CONF_CLOUD_PUBLISH_TOPIC, CONF_CLOUD_RECEIVE_TOPIC)

# The thing name is the topic level after "tibber-pulse-"; a wildcard there is kept
_THING_IN_TOPIC = re.compile(r"(tibber-pulse-)([^/+#][^/]*)")

# Device attributes whose value says nothing about who the user is, such as the DSMR version
_SAFE_DEVICE_ATTRIBUTES = frozenset(
    meta.get("attribute_name", code.replace(":", "_").replace(".", "_"))
    for code, meta in obis_meta.items()
    if meta.get("attribute_only") and not is_sensitive_obis(code)
)


class _Anonymizer:
    """Replaces Pulse IDs and thing names with stable placeholders within one download."""

    def __init__(self) -> None:
        self._names: dict[tuple[str, str], str] = {}

    def _name(self, kind: str, value: str) -> str:
        key = (kind, value)
        if key not in self._names:
            count = sum(1 for known_kind, _ in self._names if known_kind == kind) + 1
            self._names[key] = f"{kind}_{count}"
        return self._names[key]

    def pulse(self, pulse_id: str) -> str:
        return self._name("pulse", pulse_id)

    def topic(self, topic: Any) -> Any:
        if not isinstance(topic, str):
            return topic
        return _THING_IN_TOPIC.sub(lambda match: match.group(1) + self._name("thing", match.group(2)), topic)

    def settings(self, settings: dict[str, Any]) -> dict[str, Any]:
        """Redact the login and host, and anonymize topics and Pulse IDs."""
        result = async_redact_data(dict(settings), TO_REDACT)
        for key in _TOPIC_KEYS:
            if key in result:
                result[key] = self.topic(result[key])
        if CONF_PULSE_ID in result:
            result[CONF_PULSE_ID] = self.pulse(result[CONF_PULSE_ID])
        if CONF_CLOUD_HOST in result:  # only stored when it is not the public Tibber endpoint
            result[CONF_CLOUD_HOST] = REDACTED
        return result


def _status(status: dict[str, Any]) -> dict[str, Any]:
    """The STATUS fields that are safe to share, as raw captures keep them."""
    return {key: value for key, value in status.items() if str(key).casefold() in SAFE_STATUS_KEYS}


def _pulse(hub: TibberLocalHub, pulse_id: str, anonymizer: _Anonymizer) -> dict[str, Any]:
    discovered = hub.dispatcher.discovered_pulses.get(pulse_id, {})
    status = discovered.get("status") or {}
    result: dict[str, Any] = {
        "topic": anonymizer.topic(discovered.get("topic")),
        # From the Pulse settings, None when the Pulse has none
        "receive_topic": anonymizer.topic(hub.pulse_receive_topic(pulse_id)),
        "model": pulse_model(status),
        "status": _status(status),
        "decoded_messages": hub.dispatcher.decode_counters(pulse_id),
    }
    if hub.sensor_manager is not None:
        sensors = hub.sensor_manager.diagnostics(pulse_id)
        result["available"] = sensors["available"]
        result["sensors"] = [
            {**sensor, "value": REDACTED if is_sensitive_obis(sensor["obis"]) else sensor["value"]}
            for sensor in sensors["sensors"]
        ]
        result["device_attributes"] = {
            name: value if name in _SAFE_DEVICE_ATTRIBUTES else REDACTED
            for name, value in sensors["device_attributes"].items()
        }
    return result


def _cloud_forwardings(
    hub: TibberLocalHub, entry: TibberPulseConfigEntry, anonymizer: _Anonymizer, pulse_id: str | None = None
) -> list[dict[str, Any]]:
    forwardings = []
    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_TYPE_CLOUD_FORWARDING:
            continue
        subentry_pulse = subentry.data.get(CONF_PULSE_ID)
        if pulse_id is not None and subentry_pulse != pulse_id:
            continue
        forwardings.append(
            {
                "settings": anonymizer.settings(dict(subentry.data)),
                "state": hub.cloud_state(subentry_pulse),
                "enabled": hub.cloud_enabled(subentry_pulse),
            }
        )
    return forwardings


def _pulse_ids(hub: TibberLocalHub, entry: TibberPulseConfigEntry) -> list[str]:
    ids = set(hub.dispatcher.discovered_pulses)
    ids.update(
        subentry.data[CONF_PULSE_ID]
        for subentry in entry.subentries.values()
        if subentry.subentry_type == SUBENTRY_TYPE_CLOUD_FORWARDING and CONF_PULSE_ID in subentry.data
    )
    return sorted(ids)


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: TibberPulseConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for the hub entry: its settings, every Pulse and every forwarding."""
    hub = entry.runtime_data
    anonymizer = _Anonymizer()
    return {
        "entry": {
            "version": entry.version,
            "minor_version": entry.minor_version,
            "data": anonymizer.settings(dict(entry.data)),
            "options": dict(entry.options),
        },
        "broker_connected": hub.broker_connected,
        "pulses": {anonymizer.pulse(pulse_id): _pulse(hub, pulse_id, anonymizer) for pulse_id in _pulse_ids(hub, entry)},
        "cloud_forwarding": _cloud_forwardings(hub, entry, anonymizer),
    }


async def async_get_device_diagnostics(
    hass: HomeAssistant, entry: TibberPulseConfigEntry, device: DeviceEntry
) -> dict[str, Any]:
    """Return diagnostics for one Pulse device."""
    hub = entry.runtime_data
    anonymizer = _Anonymizer()
    pulse_id = next(
        (pulse for pulse in _pulse_ids(hub, entry) if pulse_device_identifiers(pulse) & device.identifiers),
        None,
    )
    if pulse_id is None:
        return {"pulse": None}
    return {
        "pulse": {anonymizer.pulse(pulse_id): _pulse(hub, pulse_id, anonymizer)},
        "broker_connected": hub.broker_connected,
        "cloud_forwarding": _cloud_forwardings(hub, entry, anonymizer, pulse_id),
    }
