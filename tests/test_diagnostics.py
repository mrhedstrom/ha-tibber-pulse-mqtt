"""Diagnostics download: every raw capture through the real dispatcher and SensorManager.

The checks look at the JSON a user would attach to an issue: no Pulse ID, thing name, login or
network detail may be in it, while firmware, model and the sensors must be.
"""
from __future__ import annotations

import asyncio
import base64
import json
from types import SimpleNamespace

import pytest
from homeassistant.components.diagnostics import REDACTED

from custom_components.tibber_pulse_mqtt import sensor as sensor_module
from custom_components.tibber_pulse_mqtt.const import (
    CONF_BROKER_MODE,
    CONF_CLIENT_ID,
    CONF_CLOUD_HOST,
    CONF_CLOUD_PUBLISH_TOPIC,
    CONF_DEBUG_LOG_COMPONENT,
    CONF_HOST,
    CONF_LOCAL_TOPIC,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_PULSE_ID,
    CONF_PULSE_RECEIVE_TOPIC,
    CONF_SUBSCRIBE,
    CONF_USERNAME,
    SUBENTRY_TYPE_CLOUD_FORWARDING,
    SUBENTRY_TYPE_PULSE_SETTINGS,
)
from custom_components.tibber_pulse_mqtt.diagnostics import (
    async_get_config_entry_diagnostics,
    async_get_device_diagnostics,
)
from custom_components.tibber_pulse_mqtt.dispatcher import TibberDispatcher
from custom_components.tibber_pulse_mqtt.entity import pulse_device_identifiers
from custom_components.tibber_pulse_mqtt.raw_capture import is_sensitive_obis
from custom_components.tibber_pulse_mqtt.sensor import SensorManager
from custom_components.tibber_pulse_mqtt.util.status import status_get
from tests.test_raw_fixtures import RAW_FIXTURES, _is_status_record, _load_fixture_records

BROKER = {
    CONF_BROKER_MODE: "external",
    CONF_HOST: "broker.home.example",
    CONF_PORT: 1883,
    CONF_USERNAME: "alice",
    CONF_PASSWORD: "s3cret-password",
    CONF_CLIENT_ID: "alice-ha",
}


@pytest.fixture(autouse=True)
def _no_entity_registry(monkeypatch):
    registry = SimpleNamespace(async_get_entity_id=lambda *args: None)
    monkeypatch.setattr(sensor_module.er, "async_get", lambda hass: registry)
    monkeypatch.setattr(
        sensor_module,
        "async_generate_entity_id",
        lambda entity_id_format, name, hass: entity_id_format.format(name),
    )


def _thing(topic: str) -> str:
    return topic.split("tibber-pulse-", 1)[-1].split("/", 1)[0]


def _with_status_fields(records: list[dict], **fields) -> list[dict]:
    """The records with extra fields in every STATUS message."""
    changed = []
    for record in records:
        if _is_status_record(record):
            message = json.loads(base64.b64decode(record["payload"]))
            message["status"].update(fields)
            record = {**record, "payload": base64.b64encode(json.dumps(message).encode()).decode()}
        changed.append(record)
    return changed


def _entry(tmp_path, topic: str, subentries: dict | None = None) -> SimpleNamespace:
    data = {**BROKER, CONF_SUBSCRIBE: topic}
    return SimpleNamespace(
        entry_id="e1",
        title=f"{BROKER[CONF_HOST]} ({topic})",
        version=1,
        minor_version=2,
        data=data,
        options={CONF_DEBUG_LOG_COMPONENT: True},
        subentries=subentries or {},
    )


async def _hub_from_records(tmp_path, records: list[dict], entry) -> SimpleNamespace:
    """The real dispatcher and SensorManager after receiving the records, in order."""
    loop = asyncio.get_running_loop()
    tasks: list[asyncio.Task] = []
    hass = SimpleNamespace(
        config=SimpleNamespace(path=lambda *parts: str(tmp_path.joinpath(*parts))),
        loop=SimpleNamespace(call_soon_threadsafe=lambda cb, *args: cb(*args), call_soon=lambda cb, *args: cb(*args)),
        async_create_task=lambda coro: tasks.append(loop.create_task(coro)),
        data={},
        states=SimpleNamespace(async_available=lambda entity_id: True),
    )
    manager = SensorManager(hass, entry, lambda entities: None)
    cloud_states = {}
    hub = SimpleNamespace(
        sensor_manager=manager,
        broker_connected=True,
        cloud_state=lambda pulse_id: cloud_states.get(pulse_id, "disabled"),
        cloud_enabled=lambda pulse_id: True,
        cloud_states=cloud_states,
        pulse_receive_topic=lambda pulse_id: next(
            (
                subentry.data.get(CONF_PULSE_RECEIVE_TOPIC)
                for subentry in entry.subentries.values()
                if subentry.subentry_type == SUBENTRY_TYPE_PULSE_SETTINGS
                and subentry.data.get(CONF_PULSE_ID) == pulse_id
            ),
            None,
        ),
    )
    entry.runtime_data = hub
    hub.dispatcher = TibberDispatcher(hass, entry)
    for record in records:
        topic = record["topic"]
        hub.dispatcher._process_payload_sync(_thing(topic), topic, base64.b64decode(record["payload"]))
        while tasks:
            await tasks.pop(0)
    return hub


def _pulse_id(hub) -> str:
    (pulse_id,) = hub.dispatcher.discovered_pulses
    return pulse_id


def _diagnostics(tmp_path, raw_file, records=None, subentries=None):
    records = records or _load_fixture_records(raw_file)
    topic = records[0]["topic"]

    async def _run():
        entry = _entry(tmp_path, topic, subentries)
        hub = await _hub_from_records(tmp_path, records, entry)
        return hub, await async_get_config_entry_diagnostics(None, entry)

    return asyncio.run(_run())


# ----------------------------- every raw capture ------------------------------


@pytest.mark.parametrize("raw_file", RAW_FIXTURES, ids=lambda path: path.name)
def test_diagnostics_of_a_capture_identify_neither_the_user_nor_the_pulse(raw_file, tmp_path):
    hub, diagnostics = _diagnostics(tmp_path, raw_file)
    dumped = json.dumps(diagnostics)  # what Home Assistant writes, without a fallback encoder

    pulse_id = _pulse_id(hub)
    thing = _thing(hub.dispatcher.discovered_pulses[pulse_id]["topic"])
    for secret in (pulse_id, thing, BROKER[CONF_HOST], BROKER[CONF_USERNAME], BROKER[CONF_PASSWORD], BROKER[CONF_CLIENT_ID]):
        assert secret not in dumped

    assert diagnostics["entry"]["data"][CONF_HOST] == REDACTED
    assert diagnostics["entry"]["data"][CONF_SUBSCRIBE] == "tibber-pulse-thing_1/publish"
    assert diagnostics["entry"]["options"] == {CONF_DEBUG_LOG_COMPONENT: True}


@pytest.mark.parametrize("raw_file", RAW_FIXTURES, ids=lambda path: path.name)
def test_diagnostics_of_a_capture_keep_firmware_model_and_sensors(raw_file, tmp_path):
    hub, diagnostics = _diagnostics(tmp_path, raw_file)
    status = hub.dispatcher.discovered_pulses[_pulse_id(hub)]["status"]
    (pulse,) = diagnostics["pulses"].values()

    assert list(diagnostics["pulses"]) == ["pulse_1"]
    assert pulse["topic"] == "tibber-pulse-thing_1/publish"
    assert status_get(pulse["status"], "Build") == status_get(status, "Build")
    assert status_get(pulse["status"], "hwmodel", "product") == status_get(status, "hwmodel", "product")
    assert status_get(pulse["status"], "Hw") == status_get(status, "Hw")
    assert pulse["decoded_messages"]["total"] > 0
    assert pulse["available"] is True
    assert pulse["sensors"], "the capture created no sensors"
    for sensor in pulse["sensors"]:
        if is_sensitive_obis(sensor["obis"]):
            assert sensor["value"] == REDACTED


def test_status_fields_that_identify_the_user_are_left_out(tmp_path):
    records = _with_status_fields(
        _load_fixture_records(RAW_FIXTURES[0]), ssid="HomeWifi", IP="192.0.2.55", bssid="aa:bb:cc:dd:ee:ff"
    )
    _hub, diagnostics = _diagnostics(tmp_path, RAW_FIXTURES[0], records)
    dumped = json.dumps(diagnostics)
    for value in ("HomeWifi", "192.0.2.55", "aa:bb:cc:dd:ee:ff"):
        assert value not in dumped


def test_the_batching_and_compression_settings_of_the_pulse_are_kept(tmp_path):
    settings = {"mdb": 0, "mdb_zlib": 0, "bdtl": 54}
    records = _with_status_fields(_load_fixture_records(RAW_FIXTURES[0]), **settings)
    _hub, diagnostics = _diagnostics(tmp_path, RAW_FIXTURES[0], records)
    status = diagnostics["pulses"]["pulse_1"]["status"]
    assert {name: status.get(name) for name in settings} == settings


@pytest.mark.parametrize("raw_file", RAW_FIXTURES, ids=lambda path: path.name)
def test_device_attributes_keep_only_values_that_identify_no_one(raw_file, tmp_path):
    hub, diagnostics = _diagnostics(tmp_path, raw_file)
    attributes = hub.sensor_manager.diagnostics(_pulse_id(hub))["device_attributes"]
    shown = diagnostics["pulses"]["pulse_1"]["device_attributes"]

    assert set(shown) == set(attributes)
    for name, value in attributes.items():
        assert shown[name] == (value if name in ("meter_type", "dsmr_version") else REDACTED)


def test_the_meter_serial_is_redacted_and_the_meter_type_kept(tmp_path):
    raw_file = next(path for path in RAW_FIXTURES if path.name.startswith("HAN-MA304H3E"))
    hub, diagnostics = _diagnostics(tmp_path, raw_file)
    serial = hub.sensor_manager.diagnostics(_pulse_id(hub))["device_attributes"]["meter_serial"]
    shown = diagnostics["pulses"]["pulse_1"]["device_attributes"]

    assert shown == {"meter_serial": REDACTED, "meter_type": "MA304H3E"}
    assert str(serial) not in json.dumps(diagnostics)


# ------------------------------ Tibber Cloud forwarding ------------------------------


def test_forwarding_settings_are_anonymized_like_the_pulse(tmp_path):
    records = _load_fixture_records(RAW_FIXTURES[0])
    topic = records[0]["topic"]
    pulse_id = json.loads(base64.b64decode(next(r for r in records if _is_status_record(r))["payload"]))["status"]
    pulse_id = status_get(pulse_id, "ID")
    subentry = SimpleNamespace(
        subentry_type=SUBENTRY_TYPE_CLOUD_FORWARDING,
        title=f"Pulse {pulse_id}",
        data={
            CONF_PULSE_ID: pulse_id,
            CONF_LOCAL_TOPIC: topic,
            CONF_CLOUD_HOST: "my-own-endpoint.example",
            CONF_CLOUD_PUBLISH_TOPIC: "tibber-pulse-otherthing/publish",
        },
    )
    hub, diagnostics = _diagnostics(tmp_path, RAW_FIXTURES[0], records, {"s1": subentry})
    dumped = json.dumps(diagnostics)

    (forwarding,) = diagnostics["cloud_forwarding"]
    assert forwarding["settings"] == {
        CONF_PULSE_ID: "pulse_1",
        CONF_LOCAL_TOPIC: "tibber-pulse-thing_1/publish",
        CONF_CLOUD_HOST: REDACTED,
        CONF_CLOUD_PUBLISH_TOPIC: "tibber-pulse-thing_2/publish",
    }
    assert forwarding["state"] == "disabled" and forwarding["enabled"] is True
    for secret in (pulse_id, "my-own-endpoint", "otherthing"):
        assert secret not in dumped


def test_a_forwarding_for_a_pulse_that_has_not_sent_status_is_listed(tmp_path):
    subentry = SimpleNamespace(
        subentry_type=SUBENTRY_TYPE_CLOUD_FORWARDING,
        title="Pulse quiet-pulse",
        data={CONF_PULSE_ID: "quiet-pulse", CONF_LOCAL_TOPIC: "tibber-pulse-quiet/publish"},
    )
    _hub, diagnostics = _diagnostics(tmp_path, RAW_FIXTURES[0], subentries={"s1": subentry})
    assert len(diagnostics["pulses"]) == 2
    assert "quiet-pulse" not in json.dumps(diagnostics)


def test_the_receive_topic_from_the_pulse_settings_is_anonymized(tmp_path):
    records = _load_fixture_records(RAW_FIXTURES[0])
    thing = _thing(records[0]["topic"])
    pulse_id = _pulse_id(_diagnostics(tmp_path / "first", RAW_FIXTURES[0])[0])
    settings = SimpleNamespace(
        subentry_type=SUBENTRY_TYPE_PULSE_SETTINGS,
        title=f"Pulse {pulse_id}",
        data={CONF_PULSE_ID: pulse_id, CONF_PULSE_RECEIVE_TOPIC: f"tibber-pulse-{thing}/sub"},
    )
    _hub, diagnostics = _diagnostics(tmp_path, RAW_FIXTURES[0], subentries={"s1": settings})
    (pulse,) = diagnostics["pulses"].values()
    assert pulse["receive_topic"] == "tibber-pulse-thing_1/sub"
    assert thing not in json.dumps(diagnostics)


def test_a_pulse_without_settings_has_no_receive_topic(tmp_path):
    _hub, diagnostics = _diagnostics(tmp_path, RAW_FIXTURES[0])
    (pulse,) = diagnostics["pulses"].values()
    assert pulse["receive_topic"] is None


# ----------------------------------- one device -----------------------------------


def test_device_diagnostics_show_only_that_pulse(tmp_path):
    records = _load_fixture_records(RAW_FIXTURES[0])

    async def _run():
        entry = _entry(tmp_path, records[0]["topic"])
        hub = await _hub_from_records(tmp_path, records, entry)
        device = SimpleNamespace(identifiers=pulse_device_identifiers(_pulse_id(hub)))
        other = SimpleNamespace(identifiers={("tibber_pulse_someone-else",)})
        return (
            hub,
            await async_get_device_diagnostics(None, entry, device),
            await async_get_device_diagnostics(None, entry, other),
        )

    hub, diagnostics, unknown = asyncio.run(_run())
    assert list(diagnostics["pulse"]) == ["pulse_1"]
    assert diagnostics["cloud_forwarding"] == []
    assert _pulse_id(hub) not in json.dumps(diagnostics)
    assert unknown == {"pulse": None}


def test_diagnostics_work_before_the_sensor_platform_is_set_up(tmp_path):
    records = _load_fixture_records(RAW_FIXTURES[0])

    async def _run():
        entry = _entry(tmp_path, records[0]["topic"])
        await _hub_from_records(tmp_path, records, entry)
        entry.runtime_data.sensor_manager = None
        return await async_get_config_entry_diagnostics(None, entry)

    (pulse,) = asyncio.run(_run())["pulses"].values()
    assert "sensors" not in pulse and pulse["model"]
