"""Deleting a Pulse device: allowed for a Pulse that is gone, refused for one that is in use.

A raw capture is replayed through the real hub, its dispatcher and a real SensorManager, the
way Home Assistant calls async_remove_config_entry_device from the device page.
"""
from __future__ import annotations

import asyncio
import base64
from types import SimpleNamespace

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.tibber_pulse_mqtt import (
    async_remove_config_entry_device,
    cloud_issues,
    coordinator,
)
from custom_components.tibber_pulse_mqtt import sensor as sensor_module
from custom_components.tibber_pulse_mqtt.cloud_issues import ISSUE_PULSE_DISCOVERED, issue_id
from custom_components.tibber_pulse_mqtt.const import (
    CONF_LOCAL_TOPIC,
    CONF_PULSE_ID,
    DOMAIN,
    PULSE_IN_USE_TIME,
    PULSE_SILENCE_TIMEOUT,
    SUBENTRY_TYPE_CLOUD_FORWARDING,
)
from custom_components.tibber_pulse_mqtt.coordinator import TibberLocalHub
from custom_components.tibber_pulse_mqtt.entity import pulse_device_identifiers, pulse_id_of_device
from custom_components.tibber_pulse_mqtt.sensor import SensorManager
from tests.cloud_helpers import FakeHass, FakeIssues, FakeStore
from tests.test_raw_fixtures import RAW_FIXTURES, _load_fixture_records

RAW_FILE = RAW_FIXTURES[0]


class Clock:
    """Stand-in for time.monotonic in sensor.py, moved forward by the tests."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture(autouse=True)
def clock(monkeypatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(sensor_module, "monotonic", fake)
    return fake


@pytest.fixture(autouse=True)
def fake_environment(monkeypatch) -> FakeIssues:
    """Keep the hub away from Home Assistant's storage, issue registry and entity registry."""
    issues = FakeIssues()
    monkeypatch.setattr(coordinator, "Store", FakeStore)
    monkeypatch.setattr(cloud_issues, "ir", issues)
    registry = SimpleNamespace(async_get_entity_id=lambda *args: None)
    monkeypatch.setattr(sensor_module.er, "async_get", lambda hass: registry)
    monkeypatch.setattr(
        sensor_module,
        "async_generate_entity_id",
        lambda entity_id_format, name, hass=None: entity_id_format.format(name),
    )
    return issues


def _entry(subentries=()) -> SimpleNamespace:
    entry = SimpleNamespace(
        entry_id="e1",
        title="hub",
        data={},
        options={},
        subentries={f"s{index}": subentry for index, subentry in enumerate(subentries)},
    )
    entry.get_subentries_of_type = lambda subentry_type: [
        subentry for subentry in entry.subentries.values() if subentry.subentry_type == subentry_type
    ]
    return entry


def _forwarding(pulse_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        subentry_type=SUBENTRY_TYPE_CLOUD_FORWARDING,
        data={CONF_PULSE_ID: pulse_id, CONF_LOCAL_TOPIC: "tibber-pulse-thing/publish"},
    )


def _device(pulse_id: str) -> SimpleNamespace:
    return SimpleNamespace(identifiers=pulse_device_identifiers(pulse_id))


async def _hub(tmp_path, entry) -> TibberLocalHub:
    hass = FakeHass(tmp_path)
    hass.states = SimpleNamespace(async_available=lambda entity_id: True)
    hass.config_entries = SimpleNamespace(async_entries=lambda domain: [entry])
    entry.runtime_data = hub = TibberLocalHub(hass, entry)
    hub.sensor_manager = SensorManager(hass, entry, lambda entities: None)
    return hub


async def _receive_capture(hub: TibberLocalHub) -> str:
    """Replay the capture through the hub's dispatcher and return the Pulse ID it sent."""
    for record in _load_fixture_records(RAW_FILE):
        topic = record["topic"]
        thing = topic.split("tibber-pulse-", 1)[-1].split("/", 1)[0]
        hub.dispatcher._process_payload_sync(thing, topic, base64.b64decode(record["payload"]))
        for _ in range(5):  # let the scheduled SensorManager calls run
            await asyncio.sleep(0)
    (pulse_id,) = hub.dispatcher.discovered_pulses
    return pulse_id


def _sensors_of(hub: TibberLocalHub, pulse_id: str) -> list:
    return [entity for entity in hub.sensor_manager._entities.values() if entity.dev_id == pulse_id]


# ------------------------------------ refused ------------------------------------


def test_a_pulse_that_is_sending_cannot_be_deleted(tmp_path):
    async def scenario():
        entry = _entry()
        hub = await _hub(tmp_path, entry)
        pulse_id = await _receive_capture(hub)
        with pytest.raises(HomeAssistantError) as raised:
            await async_remove_config_entry_device(hub.hass, entry, _device(pulse_id))
        return hub, pulse_id, raised.value

    hub, pulse_id, error = asyncio.run(scenario())
    assert error.translation_domain == DOMAIN
    assert error.translation_key == "pulse_still_sending"
    assert error.translation_placeholders == {"pulse_id": pulse_id, "seconds": str(PULSE_IN_USE_TIME)}
    assert _sensors_of(hub, pulse_id), "a refused delete must keep the sensors"
    assert pulse_id in hub.dispatcher.discovered_pulses


def test_a_forwarded_pulse_cannot_be_deleted_even_when_silent(tmp_path, clock):
    async def scenario():
        hub = await _hub(tmp_path, _entry())
        pulse_id = await _receive_capture(hub)
        clock.advance(PULSE_IN_USE_TIME)
        hub.entry.subentries = {"s0": _forwarding(pulse_id)}
        with pytest.raises(HomeAssistantError) as raised:
            await async_remove_config_entry_device(hub.hass, hub.entry, _device(pulse_id))
        return pulse_id, raised.value

    pulse_id, error = asyncio.run(scenario())
    assert error.translation_key == "pulse_has_forwarding"
    assert error.translation_placeholders == {"pulse_id": pulse_id}


def test_a_pulse_is_in_use_until_it_has_been_quiet_for_the_whole_in_use_time(tmp_path, clock):
    async def scenario():
        hub = await _hub(tmp_path, _entry())
        pulse_id = await _receive_capture(hub)
        clock.advance(PULSE_IN_USE_TIME - 1)
        with pytest.raises(HomeAssistantError):
            await async_remove_config_entry_device(hub.hass, hub.entry, _device(pulse_id))
        clock.advance(1)
        return await async_remove_config_entry_device(hub.hass, hub.entry, _device(pulse_id))

    assert asyncio.run(scenario()) is True


def test_the_in_use_time_is_much_shorter_than_the_silence_timeout():
    """Deleting must not wait for the sensors to become unavailable."""
    assert PULSE_IN_USE_TIME <= 60 < PULSE_SILENCE_TIMEOUT


# ------------------------------------ allowed ------------------------------------


def test_a_silent_pulse_is_deleted_and_comes_back_as_new(tmp_path, clock, fake_environment):
    async def scenario():
        hub = await _hub(tmp_path, _entry())
        pulse_id = await _receive_capture(hub)
        old_sensors = _sensors_of(hub, pulse_id)
        clock.advance(PULSE_IN_USE_TIME)  # the Pulse has sent nothing for PULSE_IN_USE_TIME

        assert await async_remove_config_entry_device(hub.hass, hub.entry, _device(pulse_id)) is True
        forgotten = (dict(hub.dispatcher.discovered_pulses), _sensors_of(hub, pulse_id), hub.pulse_is_sending(pulse_id))

        await _receive_capture(hub)  # the Pulse is plugged in again
        return pulse_id, old_sensors, forgotten, _sensors_of(hub, pulse_id), hub.pulse_is_sending(pulse_id)

    pulse_id, old_sensors, forgotten, new_sensors, sending_again = asyncio.run(scenario())
    discovered, sensors_after_delete, sending_after_delete = forgotten
    assert old_sensors, "the capture created no sensors"
    assert discovered == {} and sensors_after_delete == [] and sending_after_delete is False

    assert len(new_sensors) == len(old_sensors)
    assert not {id(entity) for entity in new_sensors} & {id(entity) for entity in old_sensors}
    assert sending_again is True


def test_deleting_a_pulse_removes_its_forwarding_offer(tmp_path, clock, fake_environment):
    async def scenario():
        hub = await _hub(tmp_path, _entry())
        pulse_id = await _receive_capture(hub)
        hub._on_pulse_discovered(pulse_id, hub.dispatcher.discovered_pulses[pulse_id]["topic"])
        offered = (DOMAIN, issue_id(ISSUE_PULSE_DISCOVERED, pulse_id)) in fake_environment.issues
        clock.advance(PULSE_IN_USE_TIME)
        await async_remove_config_entry_device(hub.hass, hub.entry, _device(pulse_id))
        return pulse_id, offered

    pulse_id, offered = asyncio.run(scenario())
    assert offered
    assert (DOMAIN, issue_id(ISSUE_PULSE_DISCOVERED, pulse_id)) not in fake_environment.issues


def test_a_pulse_of_an_entry_that_is_not_running_can_be_deleted():
    entry = _entry()
    assert asyncio.run(async_remove_config_entry_device(None, entry, _device("gone"))) is True


def test_a_device_that_is_not_a_pulse_can_be_deleted():
    device = SimpleNamespace(identifiers={("other_integration", "x")})
    assert asyncio.run(async_remove_config_entry_device(None, _entry(), device)) is True


# ------------------------------------ helpers ------------------------------------


@pytest.mark.parametrize(
    ("identifiers", "pulse_id"),
    [
        (pulse_device_identifiers("abc-123"), "abc-123"),
        ({("tibber_pulse_",)}, None),
        ({("other", "tibber_pulse_x")}, None),
        (set(), None),
    ],
)
def test_the_pulse_id_is_read_from_the_device_identifiers(identifiers, pulse_id):
    assert pulse_id_of_device(identifiers) == pulse_id
