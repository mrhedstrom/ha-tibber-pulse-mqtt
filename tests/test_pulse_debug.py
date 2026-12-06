import base64
import logging
from types import SimpleNamespace

import pytest

from custom_components.tibber_pulse_mqtt.const import DOMAIN
from custom_components.tibber_pulse_mqtt.dispatcher import TibberDispatcher
from custom_components.tibber_pulse_mqtt.parsers.pulse_debug import parse_pulse_debug_text
from tests.test_raw_fixtures import (
    RAW_FIXTURE_DIR,
    ImmediateLoop,
    RecordingSensorManager,
    _is_status_record,
    _load_fixture_records,
    _order_fixture_records,
)

HAN_FIXTURE = RAW_FIXTURE_DIR / "HAN-MA304H3E-89100c9157.jsonl"

# Strings a Pulse HAN publishes while it has no meter data (issue #69).
PULSE_DEBUG_PAYLOADS = [
    b"Debug: No HAN data",
    b"Hello",
    b"Debug: Reboot reason 7",
]


@pytest.mark.parametrize("payload", PULSE_DEBUG_PAYLOADS)
def test_pulse_debug_text_is_recognized(payload):
    assert parse_pulse_debug_text(payload) == payload.decode()


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"hello",
        b"HELLO",
        b"debug: lower case",
        b"Hello there",
        b" Debug: leading space",
        b"Debug:\x00\x01binary",
        b"Debug: " + b"x" * 1000,
        b'{"status":{"ID":"x"}}',
        b"/KFM5KAIFA-METER\r\n\r\n1-3:0.2.8(50)\r\n!1234\r\n",
        b"\x7e\xa0\x27\x01\x02\x01\x10",
        b"\xff\xfe\xfd",
    ],
)
def test_other_payloads_are_not_pulse_debug_text(payload):
    assert parse_pulse_debug_text(payload) is None


def test_pulse_debug_text_allows_trailing_line_ending():
    assert parse_pulse_debug_text(b"Debug: No HAN data\r\n") == "Debug: No HAN data"


def _make_dispatcher(tmp_path):
    sensor_manager = RecordingSensorManager()
    entry = SimpleNamespace(entry_id="fixture", data={}, options={})
    hass = SimpleNamespace(
        config=SimpleNamespace(path=lambda *parts: str(tmp_path.joinpath(*parts))),
        loop=ImmediateLoop(),
        data={DOMAIN: {"fixture": SimpleNamespace(sensor_manager=sensor_manager)}},
    )
    return TibberDispatcher(hass, entry), sensor_manager


def _debug_record(topic, payload):
    return {
        "topic": topic,
        "payload": base64.b64encode(payload).decode(),
        "message_type": "unknown",
    }


def _mixed_records(status_first):
    """Real HAN messages with a Pulse debug message after every real data message."""
    records = _order_fixture_records(_load_fixture_records(HAN_FIXTURE), status_first)
    topic = records[0]["topic"]
    mixed = []
    for index, record in enumerate(records):
        mixed.append(record)
        if not _is_status_record(record):
            for payload in PULSE_DEBUG_PAYLOADS:
                mixed.append(_debug_record(topic, payload))
    return mixed


def _replay(dispatcher, records):
    for record in records:
        topic = record["topic"]
        device_key = topic.split("tibber-pulse-", 1)[-1].split("/", 1)[0]
        dispatcher._process_payload_sync(
            device_key, topic, base64.b64decode(record["payload"], validate=True)
        )
    return device_key


@pytest.mark.parametrize("status_first", [True, False])
def test_pulse_debug_text_does_not_count_as_decode_failure(tmp_path, status_first):
    dispatcher, sensor_manager = _make_dispatcher(tmp_path)
    records = _mixed_records(status_first)
    # Far more debug messages than needed to trip the unsupported meter detection
    assert len(records) > 3 * 20

    device_key = _replay(dispatcher, records)

    counters = dispatcher._diag.counters[device_key]
    assert counters["err"] == 0
    assert dispatcher.capture_manager._automatic_capture_devices == set()
    assert sensor_manager.readings


@pytest.mark.parametrize("status_first", [True, False])
def test_pulse_debug_text_does_not_change_readings(tmp_path, status_first):
    plain, plain_sm = _make_dispatcher(tmp_path / "plain")
    mixed, mixed_sm = _make_dispatcher(tmp_path / "mixed")
    base = _order_fixture_records(_load_fixture_records(HAN_FIXTURE), status_first)

    _replay(plain, base)
    _replay(mixed, _mixed_records(status_first))

    assert mixed_sm.reading_updates == plain_sm.reading_updates


def test_pulse_debug_text_is_logged_as_pulse_message_in_debug(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    dispatcher, _ = _make_dispatcher(tmp_path)
    topic = "tibber-pulse-test-ab37da4165b2ae51/publish"

    _replay(dispatcher, [_debug_record(topic, b"Debug: No HAN data")])

    messages = [r.getMessage() for r in caplog.records if "No HAN data" in r.getMessage()]
    assert len(messages) == 1
    assert "Tibber Pulse device itself" in messages[0]
    assert "not the integration" in messages[0]


def test_pulse_debug_text_is_not_logged_without_debug(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    dispatcher, _ = _make_dispatcher(tmp_path)
    topic = "tibber-pulse-test-ab37da4165b2ae51/publish"

    _replay(dispatcher, [_debug_record(topic, b"Debug: No HAN data")])

    assert "No HAN data" not in caplog.text
