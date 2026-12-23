"""Tests for the sensor entity itself: device info, attributes and state writes."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass

from custom_components.tibber_pulse_mqtt import entity as entity_module
from custom_components.tibber_pulse_mqtt import sensor as sensor_module
from custom_components.tibber_pulse_mqtt.sensor import SensorManager, TibberSensor
from tests.cloud_helpers import FakeDeviceRegistry

DEV = "aabbccddeeff"


def make(obis="1-0:1.8.0", meta=None, status=None, **kwargs) -> TibberSensor:
    return TibberSensor(f"uid_{obis}", DEV, obis, meta, status or {}, **kwargs)


def test_a_reading_without_a_unit_uses_the_plain_obis_metadata():
    meta = sensor_module._mbus_reading_meta("1-0:1.8.0", None, None)
    assert "unit_from_payload" not in meta


def test_metadata_can_leave_an_entity_disabled_by_default():
    assert make(meta={"entity_registry_enabled_default": False})._attr_entity_registry_enabled_default is False


def test_device_info_names_the_pulse_without_a_connection():
    sensor = make(status={"hwmodel": "Pulse P1", "Build": "1.2.3", "Hw": "C"})
    info = sensor.device_info
    assert info["model"] == "Pulse P1" and info["sw_version"] == "1.2.3" and info["hw_version"] == "C"
    assert info["name"] == f"Tibber Pulse P1 ({DEV})"
    assert "connections" not in info, "the meter serial is a sensor attribute, not a connection"


def test_device_info_falls_back_to_a_generic_pulse_without_a_status():
    info = make().device_info
    assert info["model"] == "Pulse" and "connections" not in info


def test_the_meter_serial_an_earlier_version_stored_as_a_connection_is_removed(monkeypatch):
    mac = ("mac", "aa:bb:cc:dd:ee:ff")
    registry = FakeDeviceRegistry([
        SimpleNamespace(id="old", connections={("meter_serial", "12345"), mac}),
        SimpleNamespace(id="clean", connections={mac}),
        SimpleNamespace(id="none", connections=set()),
    ]).patch(monkeypatch, entity_module)

    entity_module.async_remove_meter_serial_connections(None, SimpleNamespace(entry_id="entry"))

    assert registry.updates == [("old", {"new_connections": {mac}})], "other connections are kept"


def test_status_can_be_set_later():
    sensor = make()
    sensor.set_status({"hwmodel": "Pulse KM"})
    sensor.set_status({})
    assert sensor._status == {}


def test_total_increasing_is_detected_from_the_class_or_the_metadata():
    assert make(meta={"state_class": SensorStateClass.TOTAL_INCREASING}).is_cumulative
    assert not make(meta={"state_class": SensorStateClass.MEASUREMENT}).is_cumulative
    sensor = make(meta={"state_class": SensorStateClass.MEASUREMENT})
    sensor._attr_state_class = SensorStateClass.TOTAL_INCREASING
    assert sensor.is_cumulative
    sensor = make(meta={})
    sensor._attr_state_class = None
    sensor.meta = {"state_class": SensorStateClass.TOTAL_INCREASING}
    assert sensor.is_cumulative


class LoopStub:
    def __init__(self) -> None:
        self.scheduled: list = []

    def call_soon_threadsafe(self, func) -> None:
        self.scheduled.append(func)


def attach(sensor: TibberSensor, loop) -> list:
    writes: list = []
    sensor.hass = SimpleNamespace(loop=loop)
    sensor.async_write_ha_state = lambda: writes.append(1)
    return writes


def test_a_disabled_entity_writes_no_state():
    sensor = make()
    loop = LoopStub()
    attach(sensor, loop)
    sensor.registry_entry = SimpleNamespace(disabled=True)
    sensor._schedule_state_write()
    assert loop.scheduled == []


def test_state_is_written_at_once_on_the_event_loop():
    async def scenario():
        sensor = make()
        writes = attach(sensor, asyncio.get_running_loop())
        sensor._schedule_state_write()
        assert writes == [1]

        def broken():
            raise RuntimeError("not ready")

        sensor.async_write_ha_state = broken
        sensor._schedule_state_write()

    asyncio.run(scenario())


def test_state_is_scheduled_when_written_from_another_thread():
    sensor = make()
    loop = LoopStub()
    attach(sensor, loop)
    sensor._schedule_state_write()
    assert loop.scheduled == [sensor.async_write_ha_state]


def test_a_closed_loop_does_not_break_a_state_write():
    sensor = make()

    class Closed:
        def call_soon_threadsafe(self, func):
            raise RuntimeError("closed")

    attach(sensor, Closed())
    sensor._schedule_state_write()


def test_adding_the_entity_writes_a_buffered_state_once():
    async def scenario():
        sensor = make()
        writes = attach(sensor, asyncio.get_running_loop())
        await sensor.async_added_to_hass()
        assert writes == [] and sensor._added_to_hass

        sensor._state = 5
        await sensor.async_added_to_hass()
        assert writes == [1]

        def broken():
            raise RuntimeError("not ready")

        sensor.async_write_ha_state = broken
        await sensor.async_added_to_hass()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("status", "model"),
    [
        ({"hwmodel": "TLC99", "product": "TGD99", "Hw": "Z"}, "TLC99"),
        ({"product": "TGD99", "Hw": "Z"}, "TGD99"),
        ({"Hw": "Z"}, "Pulse"),
    ],
)
def test_a_new_pulse_variant_gets_its_model_without_code_changes(status, model):
    """Models and hardware revisions that no capture contains pass through unchanged."""
    info = make(status={**status, "Build": "9.9.9"}).device_info
    assert info["model"] == model
    assert info["name"] == f"Tibber {model} ({DEV})"
    assert info["hw_version"] == "Z"
    assert info["sw_version"] == "9.9.9"


def test_a_known_obis_code_is_named_by_its_own_translation():
    sensor = make("1-0:1.8.0")
    assert sensor._attr_translation_key == "1-0_1_8_0"
    assert not hasattr(sensor, "_attr_translation_placeholders")


def test_an_obis_code_on_another_channel_uses_the_translation_of_channel_zero():
    assert make("1-1:1.8.0")._attr_translation_key == "1-0_1_8_0"


def test_an_unknown_obis_code_is_named_by_the_code():
    """A code that obis/full_db.py does not know still gets a sensor, named after the code."""
    sensor = make("1-0:99.99.9")
    assert sensor._attr_translation_key == sensor_module.UNKNOWN_OBIS_TRANSLATION_KEY
    assert sensor._attr_translation_placeholders == {"obis": "1-0:99.99.9"}


@pytest.mark.parametrize(
    ("obis", "device_class", "unit"),
    [
        ("1-0:3.7.0", SensorDeviceClass.REACTIVE_POWER, "VAr"),
        ("1-0:3.8.0", SensorDeviceClass.REACTIVE_ENERGY, "VArh"),
    ],
)
def test_reactive_sensors_have_a_device_class_and_start_disabled(obis, device_class, unit):
    """Home Assistant reads VAr and VArh as var and varh, which these device classes accept."""
    sensor = make(obis)
    assert sensor._attr_device_class == device_class
    assert sensor._attr_native_unit_of_measurement == unit
    assert sensor._attr_entity_registry_enabled_default is False


def test_active_power_stays_enabled_by_default():
    assert getattr(make("1-0:1.7.0"), "_attr_entity_registry_enabled_default", True) is True

