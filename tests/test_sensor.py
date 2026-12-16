"""Regression tests for cumulative energy spikes after a Home Assistant restart.

Incident (2026-10-10 09:22:37, device cb8158ec4600, sensor 1-0:1.8.0):
the first OBIS frame after a restart was handled before the raw unit map was
populated. Without a unit, 66487.305 kWh was stored as 66487.305 Wh. When the
unit (kWh) arrived 38 ms later, the value jumped to 66487306 Wh, and the HA
recorder logged the whole lifetime reading (~66.4 MWh) as consumption.

Fixes covered here:
  1. Unit readiness guard: updates that need unit conversion are skipped until
     the raw unit is known (SensorManager.add_or_update).
  2. Unit cache persistence: partial frames no longer wipe known units
     (SensorManager.set_obis_units).
  3. Cumulative sanitising: TOTAL_INCREASING sensors ignore None, non-numeric,
     NaN, Inf and negative readings (TibberSensor.set_state).
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from homeassistant.components.sensor import SensorStateClass
from homeassistant.helpers.entity import EntityCategory

from custom_components.tibber_pulse_mqtt import sensor as sensor_module
from custom_components.tibber_pulse_mqtt.obis.full_db import mbus_device_types, obis_meta
from custom_components.tibber_pulse_mqtt.sensor import (
    ALLOWED_STATUS_ATTRIBUTES,
    SensorManager,
    TibberSensor,
)

DEV = "cb8158ec4600"
IMPORT_UID = f"tibber_{DEV}_1-0_1_8_0"


def _sensor(obis: str, meta: dict | None = None) -> TibberSensor:
    return TibberSensor(f"test_{obis}", DEV, obis, meta, {})


def _manager() -> SensorManager:
    hass = SimpleNamespace(
        data={},
        states=SimpleNamespace(async_available=lambda entity_id: True),
    )
    return SensorManager(hass, object(), lambda ents: None)


# ---------------------------------------------------------------------------
# 1. Unit readiness guard
# ---------------------------------------------------------------------------


class TestUnitGuard:
    @pytest.fixture(autouse=True)
    def _mock_entity_registry(self, monkeypatch):
        registry = SimpleNamespace(async_get_entity_id=lambda *args: None)
        monkeypatch.setattr(sensor_module.er, "async_get", lambda hass: registry)
        monkeypatch.setattr(
            sensor_module,
            "async_generate_entity_id",
            lambda entity_id_format, name, hass: entity_id_format.format(name),
        )

    def test_restart_unit_race_produces_no_spike(self):
        """Replay the incident with the values stored in the HA recorder database.

          09:22:37.714  frame handled before set_obis_units: 66487.305 (no unit)
          09:22:37.752  unit map known (kWh), next frame:     66487.306 kWh
          09:23:03      steady state:                         66487.307 kWh

        On the original code this fails with
        "unscaled value exposed: [66487.305, 66487306.0, 66487307.0]".
        """

        async def _run():
            manager = _manager()
            observed = []

            async def _frame(value):
                await manager.add_or_update(DEV, "1-0:1.8.0", value, {})
                ent = manager._entities.get(IMPORT_UID)
                if ent is not None and ent.native_value is not None:
                    observed.append(ent.native_value)

            await _frame(66487.305)
            manager.set_obis_units({"1-0:1.8.0": "kWh"})
            await _frame(66487.306)
            await _frame(66487.307)
            return observed

        observed = asyncio.run(_run())

        assert observed, "entity never received a value"
        assert all(v >= 66_000_000 for v in observed), f"unscaled value exposed: {observed}"
        steps = [b - a for a, b in zip(observed, observed[1:])]
        assert all(abs(s) < 1000 for s in steps), f"spike detected: {steps}"
        assert observed[-1] == pytest.approx(66487307.0)

    def test_new_entity_waits_for_unit(self):
        """No entity is created from a reading whose unit is still unknown."""

        async def _run():
            added = []
            manager = SensorManager(_manager().hass, object(), added.extend)

            await manager.add_or_update(DEV, "1-0:1.8.0", 66487.309, {})
            assert manager._entities == {} and added == []

            manager.set_obis_units({"1-0:1.8.0": "kWh"})
            await manager.add_or_update(DEV, "1-0:1.8.0", 66487.309, {})
            assert len(added) == 1
            assert manager._entities[IMPORT_UID].native_value == pytest.approx(66487309.0)

        asyncio.run(_run())

    def test_existing_entity_keeps_value_when_unit_missing(self):
        """A reading without a unit must not overwrite a correctly scaled value."""

        async def _run():
            manager = _manager()
            manager.set_obis_units({"1-0:1.8.0": "kWh"})
            await manager.add_or_update(DEV, "1-0:1.8.0", 66487.309, {})

            manager._obis_units.clear()
            await manager.add_or_update(DEV, "1-0:1.8.0", 66487.315, {})
            assert manager._entities[IMPORT_UID].native_value == pytest.approx(66487309.0)

        asyncio.run(_run())

    def test_registers_without_target_unit_are_not_blocked(self):
        """OBIS codes with no unit in full_db (e.g. meter id 0-0:96.1.1) update normally."""

        async def _run():
            manager = _manager()
            await manager.add_or_update(DEV, "0-0:96.13.0", "12345678", {})
            assert manager._entities[f"tibber_{DEV}_0-0_96_13_0"].native_value == "12345678"

        asyncio.run(_run())

    def test_channels_share_translation_key_but_keep_distinct_unique_ids(self):
        """OBIS channel does not affect the translated measurement name."""

        async def _run():
            manager = _manager()
            manager.set_obis_units({"1-0:1.7.0": "W", "1-1:1.7.0": "W"})
            await manager.add_or_update(DEV, "1-1:1.7.0", 3574.0, {})
            await manager.add_or_update(DEV, "1-0:1.7.0", 3574.0, {})

            channel_one = manager._entities[f"tibber_{DEV}_1-1_1_7_0"]
            channel_zero = manager._entities[f"tibber_{DEV}_1-0_1_7_0"]
            assert channel_one._attr_translation_key == "1-0_1_7_0"
            assert channel_zero._attr_translation_key == "1-0_1_7_0"
            assert channel_one.unique_id != channel_zero.unique_id
            assert channel_one.meta == obis_meta["1-0:1.7.0"]
            assert channel_one.native_value == pytest.approx(3574.0)
            assert channel_zero.native_value == pytest.approx(3574.0)

        asyncio.run(_run())

    @pytest.mark.parametrize("channel", [0, 1, 2])
    def test_translation_key_uses_only_channel_zero(self, channel):
        obis_code = f"1-{channel}:1.8.0"
        sensor = TibberSensor("test", DEV, obis_code, {}, {})

        assert sensor._attr_translation_key == "1-0_1_8_0"


# ---------------------------------------------------------------------------
# 2. Unit cache persistence
# ---------------------------------------------------------------------------


class TestUnitCache:
    def test_partial_frames_do_not_wipe_known_units(self):
        """Previously set_obis_units replaced the map, so an empty frame dropped all units."""
        manager = SensorManager(None, None, None)

        manager.set_obis_units({"1-0:1.8.0": "kWh"})
        manager.set_obis_units({})
        manager.set_obis_units({"1-0:2.8.0": "kWh"})

        assert manager._obis_units == {"1-0:1.8.0": "kWh", "1-0:2.8.0": "kWh"}


# ---------------------------------------------------------------------------
# 3. Cumulative sanitising
# ---------------------------------------------------------------------------


class TestCumulativeSensor:
    def test_cumulative_is_defined_by_state_class_metadata(self):
        """Cumulative detection uses state_class from full_db, not OBIS code patterns."""
        assert _sensor("1-0:1.8.0").is_cumulative
        assert _sensor("1-0:2.8.0").is_cumulative
        assert _sensor("1-0:3.8.0").is_cumulative
        assert not _sensor("1-0:1.7.0").is_cumulative
        assert not _sensor("1-0:32.7.0").is_cumulative
        # Same OBIS code, decided only by metadata
        assert not _sensor("1-0:1.8.3", {}).is_cumulative
        assert _sensor("1-0:1.8.3", {"state_class": SensorStateClass.TOTAL_INCREASING}).is_cumulative

    @pytest.mark.parametrize(
        "bad", [-10.0, None, "corrupt_value", float("nan"), "nan", float("inf"), float("-inf")]
    )
    def test_invalid_readings_keep_last_value(self, bad):
        sensor = _sensor("1-0:1.8.0")
        sensor.set_state(66413774.0)
        sensor.set_state(bad)
        assert sensor.native_value == 66413774.0

    def test_invalid_first_reading_is_ignored(self):
        sensor = _sensor("1-0:1.8.0")
        for bad in (-5.0, float("nan"), None):
            sensor.set_state(bad)
            assert sensor.native_value is None
        sensor.set_state(100.0)
        assert sensor.native_value == 100.0

    def test_zero_is_valid(self):
        """Export counter 2.8.0 is legitimately 0 in homes without solar."""
        sensor = _sensor("1-0:2.8.0")
        sensor.set_state(0.0)
        assert sensor.native_value == 0.0

    def test_decrease_is_allowed(self):
        """Agreed in review: rejecting decreases would lock the sensor after one bad high reading."""
        sensor = _sensor("1-0:1.8.0")
        sensor.set_state(50000.0)
        sensor.set_state(45000.0)
        assert sensor.native_value == 45000.0

    def test_measurement_sensors_are_not_sanitised(self):
        """Power can drop to 0 and decrease freely; cumulative rules must not apply."""
        sensor = _sensor("1-0:1.7.0")
        for value in (500.0, 0.0, 350.0, 120.0):
            sensor.set_state(value)
            assert sensor.native_value == value

# ---------------------------------------------------------------------------
# 4. Attribute-only OBIS values
# ---------------------------------------------------------------------------

class TestAttributeOnlyObis:
    @pytest.fixture(autouse=True)
    def _mock_entity_registry(self, monkeypatch):
        registry = SimpleNamespace(async_get_entity_id=lambda *args: None)
        monkeypatch.setattr(sensor_module.er, "async_get", lambda hass: registry)
        monkeypatch.setattr(
            sensor_module,
            "async_generate_entity_id",
            lambda entity_id_format, name, hass: entity_id_format.format(name),
        )

    def test_attribute_only_value_creates_no_entity(self):
        """attribute_only OBIS values should be stored as attributes, not entities."""

        async def _run():
            manager = _manager()

            await manager.add_or_update(
                DEV,
                "0-0:1.0.0",
                "261023201220W",
                {},
            )

            assert manager._entities == {}
            assert manager._device_attributes[DEV]["meter_datetime"] == "261023201220W"

        asyncio.run(_run())

    def test_attribute_only_values_are_exposed_on_sensor_attributes(self):
        """Device attributes should be exposed on all entities."""

        async def _run():
            manager = _manager()

            manager.set_obis_units({"1-0:1.8.0": "kWh"})

            await manager.add_or_update(
                DEV,
                "1-0:1.8.0",
                100.0,
                {},
            )

            await manager.add_or_update(
                DEV,
                "0-0:1.0.0",
                "261023201220W",
                {},
            )

            sensor = manager._entities[IMPORT_UID]

            assert (
                sensor.extra_state_attributes["meter_datetime"]
                == "261023201220W"
            )

        asyncio.run(_run())

    def test_multiple_attribute_only_values_are_retained(self):
        """Multiple device attributes should coexist."""

        async def _run():
            manager = _manager()

            await manager.add_or_update(
                DEV,
                "0-0:96.1.1",
                "735999999999999999",
                {},
            )

            await manager.add_or_update(
                DEV,
                "0-0:96.1.7",
                "Kamstrup MA304H3E",
                {},
            )

            attrs = manager._device_attributes[DEV]

            assert attrs["meter_id"] == "735999999999999999"
            assert attrs["meter_type"] == "Kamstrup MA304H3E"

        asyncio.run(_run())


# ---------------------------------------------------------------------------
# 5. Recorder state & attribute deduplication
# ---------------------------------------------------------------------------


class TestRecorderStateDeduplication:
    @pytest.fixture(autouse=True)
    def _mock_entity_registry(self, monkeypatch):
        registry = SimpleNamespace(async_get_entity_id=lambda *args: None)
        monkeypatch.setattr(sensor_module.er, "async_get", lambda hass: registry)
        monkeypatch.setattr(
            sensor_module,
            "async_generate_entity_id",
            lambda entity_id_format, name, hass: entity_id_format.format(name),
        )

    def test_unrecorded_attributes_exclude_device_and_status_metadata(self):
        """Recorder must exclude static/volatile device metadata from state_attributes."""
        expected_obis_attrs = {
            meta.get("attribute_name", obis_code.replace(":", "_").replace(".", "_"))
            for obis_code, meta in obis_meta.items()
            if meta.get("attribute_only")
        }
        expected = frozenset({*ALLOWED_STATUS_ATTRIBUTES, *expected_obis_attrs})
        # Identifiers of M-Bus sub-meters are unrecorded too, but only exposed once a sub-meter reports
        mbus_attrs = {f"{info['key']}_meter_serial" for info in mbus_device_types.values()} | {
            "mbus_meter_serial"
        }
        # Attributes of single sensors (event buffers) are excluded from the recorder too
        buffer_attrs = {
            meta["buffer_attribute"]
            for meta in obis_meta.values()
            if meta.get("buffer_attribute")
        }
        expected_unrecorded = expected | mbus_attrs | buffer_attrs
        assert TibberSensor._unrecorded_attributes == expected_unrecorded
        assert TibberSensor._attr_unrecorded_attributes == expected_unrecorded

        async def _run():
            manager = _manager()
            manager.set_obis_units({"1-0:1.8.0": "kWh"})
            status = {k: f"val_{k}" for k in (*ALLOWED_STATUS_ATTRIBUTES, "ignored_key")}
            await manager.add_or_update(DEV, "1-0:1.8.0", 100.0, status)
            for obis_code, meta in obis_meta.items():
                if meta.get("attribute_only"):
                    await manager.add_or_update(DEV, obis_code, f"val_{obis_code}", status)

            sensor = manager._entities[IMPORT_UID]
            exposed_keys = set(sensor.extra_state_attributes)
            assert exposed_keys == expected
            assert exposed_keys <= sensor._unrecorded_attributes

        asyncio.run(_run())

    def test_unchanged_sensor_value_does_not_schedule_state_write(self):
        """Repeated identical OBIS readings must not call _schedule_state_write."""
        writes = []
        sensor = _sensor("1-0:1.7.0")
        sensor._added_to_hass = True
        sensor._schedule_state_write = lambda: writes.append(sensor.native_value)

        sensor.set_state(500.0)
        sensor.set_state(500.0)
        sensor.set_state(500.0)
        sensor.set_state(525.0)
        sensor.set_state(525.0)

        assert writes == [500.0, 525.0]

    def test_meter_datetime_and_status_updates_do_not_schedule_state_writes(self):
        """1 Hz meter_datetime and periodic status updates must not force state writes."""

        async def _run():
            manager = _manager()
            manager.set_obis_units({"1-0:1.8.0": "kWh"})
            await manager.add_or_update(DEV, "1-0:1.8.0", 100.0, {"hwmodel": "TLC01", "Uptime": 10})

            sensor = manager._entities[IMPORT_UID]
            sensor._added_to_hass = True
            writes = []
            sensor._schedule_state_write = lambda: writes.append(sensor.native_value)

            # 1 Hz meter_datetime updates update extra_state_attributes in memory without writing state
            await manager.add_or_update(DEV, "0-0:1.0.0", "261023201220W", {"hwmodel": "TLC01", "Uptime": 10})
            await manager.add_or_update(DEV, "0-0:1.0.0", "261023201221W", {"hwmodel": "TLC01", "Uptime": 11})
            assert sensor.extra_state_attributes["meter_datetime"] == "261023201221W"
            assert writes == []

            # Periodic status updates update extra_state_attributes in memory without writing state
            manager.update_status_for_device(DEV, {"hwmodel": "TLC01", "Uptime": 130, "heap": 150000})
            assert sensor.extra_state_attributes["Uptime"] == 130
            assert writes == []

            # Repeated identical sensor reading with updated status does not write state
            await manager.add_or_update(DEV, "1-0:1.8.0", 100.0, {"hwmodel": "TLC01", "Uptime": 130})
            assert writes == []

            # Actual measurement change writes state once
            await manager.add_or_update(DEV, "1-0:1.8.0", 100.001, {"hwmodel": "TLC01", "Uptime": 130})
            assert writes == [pytest.approx(100001.0)]

        asyncio.run(_run())

    def test_meter_id_deduplicates_across_device_and_attribute_updates(self):
        """0-0:96.1.1 handled via update_meter_id_for_device and add_or_update must not double-write."""

        async def _run():
            manager = _manager()
            manager.set_obis_units({"1-0:1.8.0": "kWh"})

            # Pre-populate meter_id before entity creation (as dispatcher._apply_obis_with_pulse_id does)
            manager.update_meter_id_for_device(DEV, "4530303630313030303033313831353233")
            await manager.add_or_update(DEV, "1-0:1.8.0", 100.0, {})

            sensor = manager._entities[IMPORT_UID]
            sensor._added_to_hass = True
            writes = []
            sensor._schedule_state_write = lambda: writes.append("write")

            # Subsequent update_meter_id_for_device and add_or_update for 0-0:96.1.1 with same serial
            manager.update_meter_id_for_device(DEV, "4530303630313030303033313831353233")
            await manager.add_or_update(DEV, "0-0:96.1.1", "4530303630313030303033313831353233", {})
            assert writes == []
            assert sensor.extra_state_attributes["meter_id"] == "4530303630313030303033313831353233"

        asyncio.run(_run())

    def test_registered_entity_has_state_set_before_async_add_entities(self, monkeypatch):
        """Entities already in the Entity Registry must have state populated before async_add_entities runs."""
        registry = SimpleNamespace(
            async_get_entity_id=lambda *args: f"sensor.{IMPORT_UID}",
            async_get=lambda entity_id: SimpleNamespace(config_entry_id=None),
        )
        monkeypatch.setattr(sensor_module.er, "async_get", lambda hass: registry)

        async def _run():
            observed_at_add = []

            def _eager_add_entities(entities):
                for ent in entities:
                    observed_at_add.append(
                        (ent.native_value, ent._meter_id, dict(ent.extra_state_attributes or {}))
                    )

            manager = SensorManager(_manager().hass, object(), _eager_add_entities)
            manager.set_obis_units({"1-0:1.8.0": "kWh"})
            manager.update_meter_id_for_device(DEV, "meter-123")
            await manager.add_or_update(DEV, "0-0:96.1.1", "meter-123", {"hwmodel": "TLC01"})

            await manager.add_or_update(DEV, "1-0:1.8.0", 50.0, {"hwmodel": "TLC01"})

            assert len(observed_at_add) == 1
            val, meter_id, attrs = observed_at_add[0]
            assert val == pytest.approx(50000.0)
            assert meter_id == "meter-123"
            assert attrs.get("meter_id") == "meter-123"
            assert attrs.get("hwmodel") == "TLC01"

        asyncio.run(_run())


# ---------------------------------------------------------------------------
# 4. Event buffer (power failure log, 1-0:99.97.0)
# ---------------------------------------------------------------------------

LOG_UID = f"tibber_{DEV}_1-0_99_97_0"
LONG_FAILURE_BUFFER = {
    "1-0:99.97.0": {
        "obis": "0-0:96.7.19",
        "entries": [
            {"timestamp": "2026-06-25T10:51:22", "summer_time": True, "value": 29644.0, "unit": "s"},
            {"timestamp": "2025-11-11T06:28:35", "summer_time": False, "value": 496.0, "unit": "s"},
        ],
    }
}
LONG_FAILURE_EVENTS = [
    {"ended": "2026-06-25T10:51:22", "duration_s": 29644.0, "summer_time": True},
    {"ended": "2025-11-11T06:28:35", "duration_s": 496.0, "summer_time": False},
]


class TestEventBuffer:
    @pytest.fixture(autouse=True)
    def _mock_entity_registry(self, monkeypatch):
        registry = SimpleNamespace(async_get_entity_id=lambda *args: None)
        monkeypatch.setattr(sensor_module.er, "async_get", lambda hass: registry)
        monkeypatch.setattr(
            sensor_module,
            "async_generate_entity_id",
            lambda entity_id_format, name, hass: entity_id_format.format(name),
        )

    def test_entries_are_exposed_on_the_log_sensor_only(self):
        async def _run():
            manager = _manager()
            manager.set_obis_units({"1-0:1.8.0": "kWh"})
            manager.set_obis_buffers(DEV, LONG_FAILURE_BUFFER)
            await manager.add_or_update(DEV, "1-0:99.97.0", 2.0, {})
            await manager.add_or_update(DEV, "1-0:1.8.0", 100.0, {})

            log = manager._entities[LOG_UID]
            assert log.extra_state_attributes["events"] == LONG_FAILURE_EVENTS
            assert log.native_value == 2
            assert type(log.native_value) is int
            assert "events" not in (manager._entities[IMPORT_UID].extra_state_attributes or {})

        asyncio.run(_run())

    def test_entries_that_arrive_after_the_entity_update_it(self):
        async def _run():
            manager = _manager()
            await manager.add_or_update(DEV, "1-0:99.97.0", 2.0, {})
            log = manager._entities[LOG_UID]
            assert "events" not in (log.extra_state_attributes or {})

            manager.set_obis_buffers(DEV, LONG_FAILURE_BUFFER)

            assert log.extra_state_attributes["events"] == LONG_FAILURE_EVENTS

        asyncio.run(_run())

    def test_changed_entries_write_state_but_identical_entries_do_not(self):
        writes = []
        sensor = TibberSensor(LOG_UID, DEV, "1-0:99.97.0", None, {})
        sensor._added_to_hass = True
        sensor._schedule_state_write = lambda: writes.append(1)

        sensor.set_events(LONG_FAILURE_EVENTS)
        sensor.set_events(list(LONG_FAILURE_EVENTS))

        assert writes == [1]

    def test_empty_log_exposes_an_empty_list(self):
        async def _run():
            manager = _manager()
            manager.set_obis_buffers(DEV, {"1-0:99.97.0": {"obis": "0-0:96.7.19", "entries": []}})
            await manager.add_or_update(DEV, "1-0:99.97.0", 0.0, {})

            log = manager._entities[LOG_UID]
            assert log.extra_state_attributes["events"] == []
            assert log.native_value == 0

        asyncio.run(_run())

    def test_unknown_value_code_or_unit_keeps_generic_field_names(self):
        events = sensor_module._buffer_events(
            {
                "obis": "0-0:96.7.19",
                "entries": [{"timestamp": "2026-06-25T10:51:22", "value": 5.0, "unit": "min"}],
            }
        )
        assert events == [{"timestamp": "2026-06-25T10:51:22", "value": 5.0, "unit": "min"}]

        events = sensor_module._buffer_events(
            {
                "obis": "0-0:96.7.99",
                "entries": [{"timestamp": "2026-06-25T10:51:22", "value": 5.0, "unit": "s"}],
            }
        )
        assert events == [{"timestamp": "2026-06-25T10:51:22", "value": 5.0, "unit": "s"}]

    def test_counters_are_cumulative_diagnostic_integers(self):
        for code in ("0-0:96.7.9", "0-0:96.7.21", "1-0:32.32.0", "1-0:72.36.0"):
            sensor = _sensor(code, obis_meta[code])
            assert sensor.is_cumulative
            assert sensor.entity_category is EntityCategory.DIAGNOSTIC


# ---------------------------------------------------------------------------
# 5. DSMR version (1-3:0.2.8) is an attribute of the meter
# ---------------------------------------------------------------------------


class TestDsmrVersion:
    @pytest.fixture(autouse=True)
    def _mock_entity_registry(self, monkeypatch):
        registry = SimpleNamespace(async_get_entity_id=lambda *args: None)
        monkeypatch.setattr(sensor_module.er, "async_get", lambda hass: registry)
        monkeypatch.setattr(
            sensor_module,
            "async_generate_entity_id",
            lambda entity_id_format, name, hass: entity_id_format.format(name),
        )

    def test_version_is_a_raw_integer_attribute_and_creates_no_entity(self):
        async def _run():
            manager = _manager()
            await manager.add_or_update(DEV, "1-3:0.2.8", 50.0, {})

            assert manager._entities == {}
            value = manager._device_attributes[DEV]["dsmr_version"]
            assert value == 50
            assert type(value) is int

        asyncio.run(_run())

    def test_version_is_exposed_on_other_sensors_and_not_recorded(self):
        async def _run():
            manager = _manager()
            manager.set_obis_units({"1-0:1.8.0": "kWh"})
            await manager.add_or_update(DEV, "1-0:1.8.0", 100.0, {})
            await manager.add_or_update(DEV, "1-3:0.2.8", 50.0, {})

            sensor = manager._entities[IMPORT_UID]
            assert sensor.extra_state_attributes["dsmr_version"] == 50
            assert "dsmr_version" in sensor._unrecorded_attributes

        asyncio.run(_run())

    def test_version_that_is_not_a_whole_number_is_kept(self):
        async def _run():
            manager = _manager()
            await manager.add_or_update(DEV, "1-3:0.2.8", "4.2", {})

            assert manager._device_attributes[DEV]["dsmr_version"] == "4.2"

        asyncio.run(_run())


# ---------------------------------------------------------------------------
# 6. Current tariff (0-0:96.14.0) is a sensor with a whole number
# ---------------------------------------------------------------------------

TARIFF_UID = f"tibber_{DEV}_0-0_96_14_0"


class TestCurrentTariff:
    @pytest.fixture(autouse=True)
    def _mock_entity_registry(self, monkeypatch):
        registry = SimpleNamespace(async_get_entity_id=lambda *args: None)
        monkeypatch.setattr(sensor_module.er, "async_get", lambda hass: registry)
        monkeypatch.setattr(
            sensor_module,
            "async_generate_entity_id",
            lambda entity_id_format, name, hass: entity_id_format.format(name),
        )

    def test_tariff_is_a_whole_number_without_unit_or_classes(self):
        async def _run():
            manager = _manager()
            await manager.add_or_update(DEV, "0-0:96.14.0", 1.0, {})

            tariff = manager._entities[TARIFF_UID]
            assert tariff.native_value == 1
            assert type(tariff.native_value) is int
            assert tariff.native_unit_of_measurement is None
            assert tariff.device_class is None
            assert tariff.state_class is None
            assert tariff.entity_category is None
            assert tariff.translation_key == "0-0_96_14_0"

        asyncio.run(_run())

    def test_tariff_change_updates_the_state(self):
        async def _run():
            manager = _manager()
            await manager.add_or_update(DEV, "0-0:96.14.0", 1.0, {})
            await manager.add_or_update(DEV, "0-0:96.14.0", 2.0, {})

            assert manager._entities[TARIFF_UID].native_value == 2

        asyncio.run(_run())


# ---------------------------------------------------------------------------
# 4. Two entries receiving the same Pulse
# ---------------------------------------------------------------------------


class TestSecondEntryForTheSamePulse:
    """A second entry must not create sensors the first one already owns."""

    @pytest.fixture(autouse=True)
    def _mock_helpers(self, monkeypatch):
        self.registry_owner = None
        registry = SimpleNamespace(
            async_get_entity_id=lambda *args: "sensor.x" if self.registry_owner else None,
            async_get=lambda entity_id: SimpleNamespace(config_entry_id=self.registry_owner),
        )
        monkeypatch.setattr(sensor_module.er, "async_get", lambda hass: registry)
        monkeypatch.setattr(
            sensor_module,
            "async_generate_entity_id",
            lambda entity_id_format, name, hass: entity_id_format.format(name),
        )

    def _managers(self):
        first_entry = SimpleNamespace(entry_id="first", title="first")
        second_entry = SimpleNamespace(entry_id="second", title="second")
        entries = [first_entry, second_entry]
        hass = SimpleNamespace(
            config_entries=SimpleNamespace(async_entries=lambda domain: entries),
            states=SimpleNamespace(async_available=lambda entity_id: True),
        )
        first_added, second_added = [], []
        first = SensorManager(hass, first_entry, first_added.extend)
        second = SensorManager(hass, second_entry, second_added.extend)
        first_entry.runtime_data = SimpleNamespace(sensor_manager=first)
        second_entry.runtime_data = SimpleNamespace(sensor_manager=second)
        for manager in (first, second):
            manager.set_obis_units({"1-0:1.8.0": "kWh"})
        return first, second, first_added, second_added

    def test_the_second_entry_skips_sensors_the_first_has_created(self, caplog):
        async def _run():
            first, second, first_added, second_added = self._managers()
            await first.add_or_update(DEV, "1-0:1.8.0", 1.0, {})
            await second.add_or_update(DEV, "1-0:1.8.0", 1.0, {})
            await second.add_or_update(DEV, "1-0:1.8.0", 2.0, {})
            return first_added, second_added

        first_added, second_added = asyncio.run(_run())
        assert len(first_added) == 1
        assert second_added == []
        warnings = [r for r in caplog.records if "already received by another" in r.getMessage()]
        assert len(warnings) == 1, "one warning per Pulse, not one per message"

    def test_the_first_entry_keeps_updating_its_sensor(self):
        async def _run():
            first, second, *_ = self._managers()
            await first.add_or_update(DEV, "1-0:1.8.0", 1.0, {})
            await second.add_or_update(DEV, "1-0:1.8.0", 5.0, {})
            await first.add_or_update(DEV, "1-0:1.8.0", 2.0, {})
            return first._entities[IMPORT_UID].native_value

        assert asyncio.run(_run()) == pytest.approx(2000.0)

    def test_a_sensor_registered_to_another_entry_is_not_taken_over(self):
        """After a restart the registry, not a live manager, says who owns it."""

        async def _run():
            first, second, first_added, second_added = self._managers()
            self.registry_owner = "first"
            await second.add_or_update(DEV, "1-0:1.8.0", 1.0, {})
            return second_added

        assert asyncio.run(_run()) == []

    def test_an_entry_recreates_its_own_registered_sensor(self):
        async def _run():
            first, second, first_added, second_added = self._managers()
            self.registry_owner = "second"
            await second.add_or_update(DEV, "1-0:1.8.0", 1.0, {})
            return second_added

        assert len(asyncio.run(_run())) == 1
