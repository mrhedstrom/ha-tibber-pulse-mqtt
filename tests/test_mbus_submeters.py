"""M-Bus sub-meters in DSMR telegrams: the device type (0-n:24.1.0) decides name, class and attributes.

The telegram of issue #51 (a gas meter on M-Bus channel 1) is the base. Tests rewrite its
three M-Bus lines so that device type code, unit and value format always change together.
"""
import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass

import custom_components.tibber_pulse_mqtt.sensor as sensor_module
from custom_components.tibber_pulse_mqtt.obis.full_db import mbus_device_types, obis_meta
from custom_components.tibber_pulse_mqtt.parsers.obis_text import parse_obis_text
from custom_components.tibber_pulse_mqtt.sensor import SensorManager
from tests.test_obis_text import KAIFA_GAS_TELEGRAM, PULSE_ID, _load_telegram, _telegram_records
from tests.test_raw_fixtures import _order_fixture_records, _replay_fixture

DEV = "test-0000000000000001"
SERIAL_HEX = "3232323241424344313233343536373839"

COMPONENT = Path(sensor_module.__file__).parent
LOCALES = ["da", "de", "en", "fi", "nl", "no", "sv"]

# (device type, unit, reading as sent, translation key suffix, device class, shown unit)
SUBMETERS = [
    pytest.param(1, "m3", "00012.345", "oil", SensorDeviceClass.VOLUME, "m³", id="001-oil"),
    pytest.param(2, "kWh", "00010.500", "electricity", SensorDeviceClass.ENERGY, "kWh", id="002-electricity"),
    pytest.param(3, "m3", "02045.886", "gas", SensorDeviceClass.GAS, "m³", id="003-gas"),
    pytest.param(4, "GJ", "01234,56", "heat", SensorDeviceClass.ENERGY, "GJ", id="004-heat-outlet"),
    pytest.param(5, "GJ", "00077.100", "steam", None, "GJ", id="005-steam"),
    pytest.param(6, "m3", "00033.250", "hot_water", SensorDeviceClass.WATER, "m³", id="006-hot-water"),
    pytest.param(7, "m3", "00123.456", "water", SensorDeviceClass.WATER, "m³", id="007-water"),
    pytest.param(8, "m3", "00005.000", "heat_cost_allocator", None, "m³", id="008-heat-cost-allocator"),
    pytest.param(9, "m3", "00099.900", "compressed_air", SensorDeviceClass.VOLUME, "m³", id="009-compressed-air"),
    pytest.param(10, "GJ", "00456,78", "cooling", SensorDeviceClass.ENERGY, "GJ", id="010-cooling-outlet"),
    pytest.param(11, "GJ", "00321,09", "cooling", SensorDeviceClass.ENERGY, "GJ", id="011-cooling-inlet"),
    pytest.param(12, "GJ", "01234,56", "heat", SensorDeviceClass.ENERGY, "GJ", id="012-heat-inlet"),
    pytest.param(13, "GJ", "00888,88", "heat_cooling", SensorDeviceClass.ENERGY, "GJ", id="013-heat-cooling"),
    pytest.param(22, "m3", "00044.400", "cold_water", SensorDeviceClass.WATER, "m³", id="022-cold-water"),
    pytest.param(23, "m3", "00055.500", "dual_water", SensorDeviceClass.WATER, "m³", id="023-dual-water"),
]


def _telegram(type_line: str | None, unit: str, reading: str, serial: str | None = SERIAL_HEX,
              channel: int = 1, reading_first: bool = False) -> str:
    """The issue #51 telegram with its M-Bus lines replaced."""
    base = _load_telegram(KAIFA_GAS_TELEGRAM)
    head, _, _tail = base.partition("0-1:24.1.0")
    lines = []
    if type_line is not None:
        lines.append(f"0-{channel}:24.1.0({type_line})")
    if serial is not None:
        lines.append(f"0-{channel}:96.1.0({serial})")
    reading_line = f"0-{channel}:24.2.1(261108192009W)({reading}*{unit})"
    lines = [reading_line] + lines if reading_first else lines + [reading_line]
    return head + "\r\n".join(lines) + "\r\n!5E9F\r\n"


@pytest.fixture(autouse=True)
def _mock_registry(monkeypatch):
    registry = SimpleNamespace(async_get_entity_id=lambda *args: None)
    monkeypatch.setattr(sensor_module.er, "async_get", lambda hass: registry)
    monkeypatch.setattr(
        sensor_module,
        "async_generate_entity_id",
        lambda entity_id_format, name, hass: entity_id_format.format(name),
    )


def _manager() -> SensorManager:
    hass = SimpleNamespace(data={}, states=SimpleNamespace(async_available=lambda entity_id: True))
    return SensorManager(hass, object(), lambda ents: None)


async def _apply(manager: SensorManager, telegram: str, with_types: bool = True) -> None:
    """What the dispatcher does with one parsed frame."""
    obis = parse_obis_text(telegram)
    if with_types:
        types = {
            int(m.group(1)): int(value)
            for code, value in obis.items()
            if (m := re.fullmatch(r"0-(\d+):24\.1\.0", code)) and int(m.group(1)) >= 1
        }
        manager.set_mbus_device_types(DEV, types)
    manager.set_obis_units(obis.get("_units", {}))
    manager.set_obis_buffers(DEV, obis.get("_buffers"))
    for code, value in obis.items():
        if code not in ("_units", "_buffers"):
            await manager.add_or_update(DEV, code, value, {})


def _entity(manager: SensorManager, channel: int = 1):
    return manager._entities[f"tibber_{DEV}_0-{channel}_24_2_1"]


@pytest.mark.parametrize(("code", "unit", "reading", "key", "device_class", "shown_unit"), SUBMETERS)
def test_device_type_decides_name_device_class_and_unit(code, unit, reading, key, device_class, shown_unit):
    async def _run():
        manager = _manager()
        await _apply(manager, _telegram(f"{code:03d}", unit, reading))
        return _entity(manager)

    entity = asyncio.run(_run())

    assert entity._attr_translation_key == f"0-0_24_2_1_{key}"
    assert getattr(entity, "_attr_device_class", None) == device_class
    assert entity._attr_native_unit_of_measurement == shown_unit
    assert entity._attr_state_class == SensorStateClass.TOTAL_INCREASING
    assert entity.native_value == pytest.approx(float(reading.replace(",", ".")))


@pytest.mark.parametrize(("code", "unit", "reading", "key", "device_class", "shown_unit"), SUBMETERS)
def test_reading_before_device_type_in_the_same_frame_gives_the_same_entity(
    code, unit, reading, key, device_class, shown_unit
):
    async def _run():
        manager = _manager()
        await _apply(manager, _telegram(f"{code:03d}", unit, reading, reading_first=True))
        return _entity(manager)

    entity = asyncio.run(_run())

    assert entity._attr_translation_key == f"0-0_24_2_1_{key}"
    assert entity._attr_native_unit_of_measurement == shown_unit


def test_device_type_from_an_earlier_frame_is_remembered():
    async def _run():
        manager = _manager()
        await _apply(manager, _telegram("007", "m3", "00123.456", serial=None))
        manager._entities.clear()  # a later frame carries no device type line
        await _apply(manager, _telegram(None, "m3", "00124.000", serial=None))
        return _entity(manager)

    assert asyncio.run(_run())._attr_translation_key == "0-0_24_2_1_water"


@pytest.mark.parametrize("type_line", [None, "999", "000", "014", "015", "024", "025"])
def test_missing_or_unmapped_device_type_gives_a_generic_named_sensor_at_once(type_line):
    async def _run():
        manager = _manager()
        await _apply(manager, _telegram(type_line, "m3", "00001.234"))
        return _entity(manager)

    entity = asyncio.run(_run())

    assert entity._attr_translation_key == "0-0_24_2_1"
    assert entity._attr_translation_placeholders == {"channel": "1"}
    assert getattr(entity, "_attr_device_class", None) is None
    assert entity._attr_native_unit_of_measurement == "m³"
    assert entity.native_value == pytest.approx(1.234)


def test_a_unit_that_is_invalid_for_the_device_class_gives_no_device_class():
    """A gas meter reporting a unit Home Assistant does not accept for gas must not break the sensor."""

    async def _run():
        manager = _manager()
        await _apply(manager, _telegram("003", "GJ", "00001,500"))
        return _entity(manager)

    entity = asyncio.run(_run())

    assert entity._attr_translation_key == "0-0_24_2_1_gas"
    assert getattr(entity, "_attr_device_class", None) is None
    assert entity._attr_native_unit_of_measurement == "GJ"


def test_two_channels_with_different_types_become_two_sensors():
    async def _run():
        manager = _manager()
        await _apply(manager, _telegram("003", "m3", "02045.886", channel=1))
        await _apply(manager, _telegram("004", "GJ", "01234,56", channel=2))
        return _entity(manager, 1), _entity(manager, 2)

    gas, heat = asyncio.run(_run())

    assert gas._attr_translation_key == "0-0_24_2_1_gas"
    assert heat._attr_translation_key == "0-0_24_2_1_heat"
    assert gas._attr_native_unit_of_measurement == "m³"
    assert heat._attr_native_unit_of_measurement == "GJ"
    assert gas.unique_id != heat.unique_id


def test_unique_id_is_unchanged_and_no_duplicate_is_created():
    async def _run():
        manager = _manager()
        await _apply(manager, _telegram("003", "m3", "02045.886"))
        await _apply(manager, _telegram("003", "m3", "02046.000"))
        return manager

    manager = asyncio.run(_run())

    assert f"tibber_{DEV}_0-1_24_2_1" in manager._entities
    assert [uid for uid in manager._entities if uid.endswith("_24_2_1")] == [f"tibber_{DEV}_0-1_24_2_1"]
    assert _entity(manager).native_value == pytest.approx(2046.0)


def test_device_type_sensor_behaviour_is_unchanged():
    """0-n:24.1.0 itself is an ordinary code with no M-Bus naming."""
    assert "0-0:24.1.0" not in obis_meta or "unit_from_payload" not in obis_meta["0-0:24.1.0"]


@pytest.mark.parametrize(("code", "unit", "reading", "key", "device_class", "shown_unit"), SUBMETERS)
def test_sub_meter_serial_becomes_an_attribute_named_by_type(code, unit, reading, key, device_class, shown_unit):
    async def _run():
        manager = _manager()
        await _apply(manager, _telegram(f"{code:03d}", unit, reading))
        return manager

    manager = asyncio.run(_run())
    attributes = manager._device_attributes[DEV]

    assert attributes[f"{key}_meter_serial"] == SERIAL_HEX
    assert "meter_serial" not in attributes, "the electricity meter's own attribute is not set by a sub-meter"
    assert not [uid for uid in manager._entities if uid.endswith("96_1_0")]


def test_sub_meter_serial_without_a_type_uses_the_generic_attribute():
    async def _run():
        manager = _manager()
        await _apply(manager, _telegram(None, "m3", "00001.234"))
        return manager

    attributes = asyncio.run(_run())._device_attributes[DEV]

    assert attributes["mbus_meter_serial"] == SERIAL_HEX
    assert "meter_serial" not in attributes


def test_meter_serial_of_the_main_meter_is_unchanged():
    async def _run():
        manager = _manager()
        await manager.add_or_update(DEV, "0-0:96.1.0", "1234567", {})
        return manager

    assert asyncio.run(_run())._device_attributes[DEV] == {"meter_serial": "1234567"}


def test_sub_meter_serial_attributes_are_not_recorded():
    recorded_names = {f"{info['key']}_meter_serial" for info in mbus_device_types.values()}
    recorded_names.add("mbus_meter_serial")

    assert recorded_names <= sensor_module._UNRECORDED_ATTRIBUTES


def test_every_device_type_has_decimal_codes_and_a_translated_name():
    """The type table is keyed by the decimal value of the telegram (F3(0,0)), not by hex."""
    assert {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 22, 23} == set(mbus_device_types)

    strings = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))["entity"]["sensor"]
    keys = {f"0-0_24_2_1_{info['key']}" for info in mbus_device_types.values()} | {"0-0_24_2_1"}
    for lang in LOCALES:
        sensors = json.loads((COMPONENT / "translations" / f"{lang}.json").read_text(encoding="utf-8"))[
            "entity"
        ]["sensor"]
        assert keys <= set(sensors), f"{lang}: missing {sorted(keys - set(sensors))}"
    assert "{channel}" in strings["0-0_24_2_1"]["name"]


@pytest.mark.parametrize("status_first", [True, False], ids=["status-first", "data-first"])
@pytest.mark.parametrize(("code", "unit", "reading", "key", "device_class", "shown_unit"), SUBMETERS[:4])
def test_dispatcher_hands_the_device_type_to_the_sensor_manager(
    code, unit, reading, key, device_class, shown_unit, status_first, tmp_path
):
    telegram = _telegram(f"{code:03d}", unit, reading)
    records = _order_fixture_records(_telegram_records(telegram), status_first=status_first)

    sensor_manager, _records, _updates = _replay_fixture(KAIFA_GAS_TELEGRAM, tmp_path, records=records)

    assert sensor_manager.mbus_types[PULSE_ID] == {1: code}
    assert sensor_manager.units["0-1:24.2.1"] == unit
