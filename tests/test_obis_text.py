"""Tests for plain-text OBIS (DSMR) telegram parsing."""
import base64
import json
from pathlib import Path

import pytest

from custom_components.tibber_pulse_mqtt.parsers.obis_text import parse_obis_text
from tests.test_raw_fixtures import _order_fixture_records, _replay_fixture

KAIFA_GAS_TELEGRAM = Path(__file__).parent / "fixtures" / "telegrams" / "kaifa-ma304-gas-issue-51.txt"
TOPIC = "tibber-pulse-test-0000000000000001/publish"
PULSE_ID = "test-0000000000000001"


def _load_telegram(path: Path) -> str:
    """Return the telegram with the CRLF line endings meters send."""
    return path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\n", "\r\n")


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _telegram_records(telegram: str) -> list[dict]:
    status = json.dumps({"status": {"ID": PULSE_ID, "hwmodel": "TLC01", "Build": "1.0.8", "Hw": "C"}})
    return [
        {"topic": TOPIC, "message_type": "status", "payload": _b64(status)},
        {"topic": TOPIC, "message_type": "data", "payload": _b64(telegram)},
    ]


@pytest.fixture
def gas_telegram() -> str:
    return _load_telegram(KAIFA_GAS_TELEGRAM)


def test_mbus_value_skips_leading_timestamp_group(gas_telegram):
    values = parse_obis_text(gas_telegram)

    assert values["0-1:24.2.1"] == pytest.approx(2045.886)
    assert values["_units"]["0-1:24.2.1"] == "m3"


def test_mbus_device_type_is_parsed(gas_telegram):
    values = parse_obis_text(gas_telegram)

    assert values["0-1:24.1.0"] == 3.0


def test_lines_without_a_leading_timestamp_group_are_unchanged(gas_telegram):
    values = parse_obis_text(gas_telegram)

    assert values["0-0:1.0.0"] == "261108192134W"  # single timestamp group is the value
    assert values["1-0:99.97.0"] == 3.0  # event log: first group is the count
    assert values["1-0:1.8.1"] == pytest.approx(8432.455)
    assert values["_units"]["1-0:1.8.1"] == "kWh"
    assert values["1-0:32.7.0"] == pytest.approx(243.8)


def test_empty_value_line_is_still_ignored(gas_telegram):
    values = parse_obis_text(gas_telegram)

    assert "0-0:96.13.0" not in values


@pytest.mark.parametrize(
    ("line", "code", "expected", "unit"),
    [
        # Summer time marker and another channel.
        ("0-2:24.2.1(261108192009S)(00012.345*m3)", "0-2:24.2.1", 12.345, "m3"),
        # Heat/cold meters report GJ with a decimal comma.
        ("0-3:24.2.1(261108192009W)(01234,56*GJ)", "0-3:24.2.1", 1234.56, "GJ"),
    ],
)
def test_timestamp_group_is_skipped_independent_of_channel_and_unit(line, code, expected, unit):
    values = parse_obis_text(f"/ABC5\r\n\r\n{line}\r\n!0000\r\n")

    assert values[code] == pytest.approx(expected)
    assert values["_units"][code] == unit


@pytest.mark.parametrize(
    ("line", "code", "expected"),
    [
        # A timestamp without the W/S marker is not treated as a timestamp group.
        ("0-1:24.3.0(120517155000)(08)(60)(1)(0-1:24.2.1)(m3)", "0-1:24.3.0", 120517155000.0),
        # A timestamp followed by an empty group keeps the timestamp.
        ("0-1:24.2.1(261108192009W)()", "0-1:24.2.1", "261108192009W"),
    ],
)
def test_lines_that_do_not_match_the_timestamp_pattern_keep_first_group(line, code, expected):
    values = parse_obis_text(f"/ABC5\r\n\r\n{line}\r\n!0000\r\n")

    assert values[code] == expected


@pytest.mark.parametrize("status_first", [True, False], ids=["status-first", "data-first"])
def test_gas_telegram_through_dispatcher_in_both_message_orders(gas_telegram, status_first, tmp_path):
    records = _order_fixture_records(_telegram_records(gas_telegram), status_first=status_first)

    sensor_manager, _records, per_record_updates = _replay_fixture(
        KAIFA_GAS_TELEGRAM, tmp_path, records=records
    )

    readings = sensor_manager.readings[PULSE_ID]
    assert readings["0-1:24.2.1"] == pytest.approx(2045.886)
    assert readings["0-1:24.1.0"] == 3.0
    assert sensor_manager.units["0-1:24.2.1"] == "m3"
    assert "0-0:96.13.0" not in readings
    assert per_record_updates and all(count > 0 for count in per_record_updates)


@pytest.mark.parametrize(
    "identifier",
    [
        "3232323241424344313233343536373839",  # digits only: a float would lose digits
        "12345678901234567890",
    ],
)
def test_long_digit_identifiers_stay_text(identifier):
    values = parse_obis_text(f"/ABC5\r\n\r\n0-1:96.1.0({identifier})\r\n!0000\r\n")

    assert values["0-1:96.1.0"] == identifier


# ---------------------------------------------------------------------------
# Event buffers: 1-0:99.97.0 (long power failure log)
# ---------------------------------------------------------------------------

POWER_FAILURE_LOG = (
    "1-0:99.97.0(3)(0-0:96.7.19)(260625105122S)(0000029644*s)"
    "(251111062835W)(0000000496*s)(250210153322W)(0000022790*s)"
)
DUTCH_RAW_FIXTURE = Path(__file__).parent / "fixtures" / "raw" / "TLC01-7ebae9b8f5.jsonl"


def _parse_line(line: str) -> dict:
    return parse_obis_text(f"/ABC5\r\n\r\n{line}\r\n!0000\r\n")


def test_power_failure_log_entries_are_decoded():
    values = _parse_line(POWER_FAILURE_LOG)

    assert values["1-0:99.97.0"] == 3.0
    assert values["_buffers"]["1-0:99.97.0"] == {
        "obis": "0-0:96.7.19",
        "entries": [
            {"timestamp": "2026-06-25T10:51:22", "summer_time": True, "value": 29644.0, "unit": "s"},
            {"timestamp": "2025-11-11T06:28:35", "summer_time": False, "value": 496.0, "unit": "s"},
            {"timestamp": "2025-02-10T15:33:22", "summer_time": False, "value": 22790.0, "unit": "s"},
        ],
    }


def test_empty_power_failure_log_has_no_entries():
    values = _parse_line("1-0:99.97.0(0)(0-0:96.7.19)")

    assert values["1-0:99.97.0"] == 0.0
    assert values["_buffers"]["1-0:99.97.0"] == {"obis": "0-0:96.7.19", "entries": []}


def test_entries_present_are_kept_when_the_count_does_not_match():
    values = _parse_line(
        "1-0:99.97.0(5)(0-0:96.7.19)(260625105122S)(0000029644*s)(251111062835W)"
    )

    assert values["1-0:99.97.0"] == 5.0
    assert [e["value"] for e in values["_buffers"]["1-0:99.97.0"]["entries"]] == [29644.0]


def test_invalid_timestamp_is_kept_as_text():
    values = _parse_line("1-0:99.97.0(1)(0-0:96.7.19)(261340251122S)(0000000010*s)")

    entry = values["_buffers"]["1-0:99.97.0"]["entries"][0]
    assert entry["timestamp"] == "261340251122S"
    assert "summer_time" not in entry
    assert entry["value"] == 10.0


@pytest.mark.parametrize(
    "line",
    [
        "1-0:1.8.1(003040.973*kWh)",
        "0-1:24.2.1(261108192009W)(02045.886*m3)",
        "0-1:24.3.0(120517155000)(08)(60)(1)(0-1:24.2.1)(m3)",
    ],
)
def test_lines_without_a_buffer_structure_return_no_buffer(line):
    assert "_buffers" not in _parse_line(line)


def test_kaifa_telegram_power_failure_log(gas_telegram):
    values = parse_obis_text(gas_telegram)

    assert values["0-0:96.7.9"] == 3.0
    assert values["0-0:96.7.21"] == 2.0
    assert len(values["_buffers"]["1-0:99.97.0"]["entries"]) == values["1-0:99.97.0"]


@pytest.mark.parametrize("status_first", [True, False], ids=["status-first", "data-first"])
def test_kaifa_power_failure_log_through_dispatcher(gas_telegram, status_first, tmp_path):
    records = _order_fixture_records(_telegram_records(gas_telegram), status_first=status_first)

    sensor_manager, _records, _updates = _replay_fixture(KAIFA_GAS_TELEGRAM, tmp_path, records=records)

    buffer = sensor_manager.buffers[PULSE_ID]["1-0:99.97.0"]
    assert buffer["obis"] == "0-0:96.7.19"
    assert [e["value"] for e in buffer["entries"]] == [29644.0, 496.0, 22790.0]
    assert "_buffers" not in sensor_manager.readings[PULSE_ID]


@pytest.mark.parametrize("status_first", [True, False], ids=["status-first", "data-first"])
def test_dutch_p1_capture_power_failure_log_through_dispatcher(status_first, tmp_path):
    from tests.test_raw_fixtures import _load_fixture_records

    records = _order_fixture_records(_load_fixture_records(DUTCH_RAW_FIXTURE), status_first=status_first)

    sensor_manager, _records, _updates = _replay_fixture(DUTCH_RAW_FIXTURE, tmp_path, records=records)

    (device_id,) = sensor_manager.buffers
    readings = sensor_manager.readings[device_id]
    buffer = sensor_manager.buffers[device_id]["1-0:99.97.0"]
    assert buffer["obis"] == "0-0:96.7.19"
    assert [(e["timestamp"], e["summer_time"], e["value"]) for e in buffer["entries"]] == [
        ("2019-11-18T19:59:31", False, 273.0),
        ("2022-07-19T23:40:20", True, 2984.0),
        ("2022-10-08T08:47:44", True, 12685.0),
        ("2026-01-14T00:20:33", False, 5004.0),
    ]
    # The log holds fewer entries than the meter's counter of long power failures
    assert readings["1-0:99.97.0"] == 4.0
    assert readings["0-0:96.7.9"] == 6.0
    assert readings["0-0:96.7.21"] == 9.0
    assert "_buffers" not in readings


# ---------------------------------------------------------------------------
# DSMR version: 1-3:0.2.8
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status_first", [True, False], ids=["status-first", "data-first"])
def test_dsmr_version_through_dispatcher_for_both_meters(gas_telegram, status_first, tmp_path):
    from tests.test_raw_fixtures import _load_fixture_records

    kaifa = _order_fixture_records(_telegram_records(gas_telegram), status_first=status_first)
    manager, _records, _updates = _replay_fixture(KAIFA_GAS_TELEGRAM, tmp_path / "kaifa", records=kaifa)
    assert manager.readings[PULSE_ID]["1-3:0.2.8"] == 50.0

    dutch = _order_fixture_records(_load_fixture_records(DUTCH_RAW_FIXTURE), status_first=status_first)
    manager, _records, _updates = _replay_fixture(DUTCH_RAW_FIXTURE, tmp_path / "dutch", records=dutch)
    (device_id,) = manager.readings
    assert manager.readings[device_id]["1-3:0.2.8"] == 50.0


# ---------------------------------------------------------------------------
# Current tariff: 0-0:96.14.0
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status_first", [True, False], ids=["status-first", "data-first"])
def test_current_tariff_through_dispatcher_for_both_meters(gas_telegram, status_first, tmp_path):
    from tests.test_raw_fixtures import _load_fixture_records

    kaifa = _order_fixture_records(_telegram_records(gas_telegram), status_first=status_first)
    manager, _records, _updates = _replay_fixture(KAIFA_GAS_TELEGRAM, tmp_path / "kaifa", records=kaifa)
    assert manager.readings[PULSE_ID]["0-0:96.14.0"] == 1.0

    dutch = _order_fixture_records(_load_fixture_records(DUTCH_RAW_FIXTURE), status_first=status_first)
    manager, _records, _updates = _replay_fixture(DUTCH_RAW_FIXTURE, tmp_path / "dutch", records=dutch)
    (device_id,) = manager.readings
    assert manager.readings[device_id]["0-0:96.14.0"] == 1.0
