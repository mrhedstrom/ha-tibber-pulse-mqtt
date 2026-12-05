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
