"""Tests for the dispatcher: message routing, workers and the less common payload paths."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.tibber_pulse_mqtt import dispatcher as module
from custom_components.tibber_pulse_mqtt.const import CONF_LOG_OBIS
from custom_components.tibber_pulse_mqtt.dispatcher import TibberDispatcher
from custom_components.tibber_pulse_mqtt.parsers.dlms_cosem import iter_dlms_frames_in_blob
from tests.test_raw_fixtures import (
    RAW_FIXTURE_DIR,
    RAW_FIXTURES,
    ImmediateLoop,
    RecordingSensorManager,
    _load_fixture_records,
    _replay_fixture,
)

DISPATCHER_LOGGER = module.__name__
TOPIC = "tibber-pulse-abc/publish"
PULSE_ID = "aabbccddeeff"
STATUS = json.dumps({"status": {"ID": PULSE_ID, "hwmodel": "Pulse P1", "Build": "1.0"}}).encode()
TELEGRAM = (Path(__file__).parent / "fixtures" / "telegrams" / "kaifa-ma304-gas-issue-51.txt").read_text(
    encoding="utf-8"
).replace("\r\n", "\n").replace("\n", "\r\n").encode()


def make_dispatcher(tmp_path, *, cfg=None, sensor_manager=True, debug=False):
    manager = RecordingSensorManager() if sensor_manager else None
    runtime = SimpleNamespace(sensor_manager=manager) if manager else SimpleNamespace()
    entry = SimpleNamespace(entry_id="e1", data=cfg or {}, options={}, runtime_data=runtime)
    hass = SimpleNamespace(config=SimpleNamespace(path=lambda *parts: str(tmp_path.joinpath(*parts))), loop=ImmediateLoop())
    dispatcher = TibberDispatcher(hass, entry)
    dispatcher.debug = debug
    return dispatcher, manager


def first_record(name_part: str, *, data: bool = True) -> bytes:
    raw_file = next(path for path in RAW_FIXTURES if name_part in path.name)
    for record in _load_fixture_records(raw_file):
        if (record.get("message_type") == "data") == data:
            return base64.b64decode(record["payload"])
    raise AssertionError("no such record")


# --------------------------- all captures with debug on -----------------------


def test_every_capture_decodes_with_debug_logging_on(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger=DISPATCHER_LOGGER)
    for raw_file in RAW_FIXTURES:
        sensor_manager, _records, _updates = _replay_fixture(raw_file, tmp_path / raw_file.stem)
        assert sensor_manager.reading_updates, raw_file.name
    assert "STATUS UPDATE" in caplog.text


# -------------------------- receiving and the workers -------------------------


def test_the_device_key_comes_from_the_topic(tmp_path):
    dispatcher, _manager = make_dispatcher(tmp_path)
    dispatcher._ensure_worker = lambda dev_id: dispatcher._queues.setdefault(dev_id, asyncio.Queue())
    dispatcher.on_mqtt_message("tibber-pulse-abc/publish", b"x")
    dispatcher.on_mqtt_message("some/other/topic", b"x")
    dispatcher.on_mqtt_message(None, b"x")  # type: ignore[arg-type]
    assert set(dispatcher._queues) == {"abc", "some/other/topic", "unknown"}


def test_incoming_messages_are_logged_in_debug(tmp_path, caplog):
    dispatcher, _manager = make_dispatcher(tmp_path, debug=True)
    dispatcher._ensure_worker = lambda dev_id: dispatcher._queues.setdefault(dev_id, asyncio.Queue())
    with caplog.at_level(logging.DEBUG, logger=DISPATCHER_LOGGER):
        dispatcher.on_mqtt_message(TOPIC, b"\x01\x02")
    assert "MQTT tibber-pulse-abc/publish len=2 head=0102" in caplog.text


class WorkerHass:
    """A hass that runs executor jobs inline and creates real tasks."""

    def __init__(self, tmp_path) -> None:
        self.config = SimpleNamespace(path=lambda *parts: str(tmp_path.joinpath(*parts)))
        self.loop = ImmediateLoop()

    async def async_add_executor_job(self, func, *args):
        return func(*args)

    def async_create_background_task(self, coro, name):
        return asyncio.get_running_loop().create_task(coro, name=name)


def worker_dispatcher(tmp_path):
    entry = SimpleNamespace(entry_id="e1", data={}, options={}, runtime_data=SimpleNamespace())
    return TibberDispatcher(WorkerHass(tmp_path), entry)


def test_a_worker_processes_messages_and_survives_a_failing_one(tmp_path, caplog):
    seen: list = []

    async def scenario():
        dispatcher = worker_dispatcher(tmp_path)

        def process(dev_id, topic, payload):
            if payload == b"bad":
                raise RuntimeError("boom")
            seen.append((dev_id, payload))

        dispatcher._process_payload_sync = process
        dispatcher.on_mqtt_message(TOPIC, b"bad")
        dispatcher.on_mqtt_message(TOPIC, b"good")
        for _ in range(5):
            await asyncio.sleep(0)
        await dispatcher.async_stop()
        assert dispatcher._workers == {} and dispatcher._queues == {}

    with caplog.at_level(logging.ERROR, logger=DISPATCHER_LOGGER):
        asyncio.run(scenario())
    assert seen == [("abc", b"good")]
    assert "Worker error for abc" in caplog.text


def test_a_full_queue_drops_the_oldest_message(tmp_path):
    async def scenario():
        dispatcher = worker_dispatcher(tmp_path)
        for index in range(201):
            dispatcher.on_mqtt_message(TOPIC, str(index).encode())
        queue = dispatcher._queues["abc"]
        assert queue.qsize() == 200
        assert queue.get_nowait()[2] == b"1"
        await dispatcher.async_stop()

    asyncio.run(scenario())


def test_starting_and_stopping_without_workers_is_harmless(tmp_path, monkeypatch):
    async def integration(hass, domain):
        return SimpleNamespace(version="1")

    from custom_components.tibber_pulse_mqtt import raw_capture_manager

    monkeypatch.setattr(raw_capture_manager, "async_get_integration", integration)
    monkeypatch.setattr(raw_capture_manager.ir, "async_delete_issue", lambda *args: None)

    async def scenario():
        dispatcher = worker_dispatcher(tmp_path)
        await dispatcher.async_start()
        await dispatcher.async_stop()
        await dispatcher.async_stop()

    asyncio.run(scenario())


class FakeTask:
    def __init__(self, error: BaseException | None) -> None:
        self.error = error
        self.callbacks: list = []

    def add_done_callback(self, callback) -> None:
        self.callbacks.append(callback)

    def result(self):
        if self.error is not None:
            raise self.error


@pytest.mark.parametrize(
    ("error", "logged"),
    [(None, False), (asyncio.CancelledError(), False), (RuntimeError("worker died"), True)],
)
def test_only_a_worker_that_died_with_an_error_is_logged(tmp_path, error, logged, caplog):
    async def scenario():
        dispatcher = worker_dispatcher(tmp_path)
        task = FakeTask(error)

        def create(coro, name):
            coro.close()
            return task

        dispatcher.hass.async_create_background_task = create
        dispatcher._ensure_worker("abc")
        with caplog.at_level(logging.ERROR, logger=DISPATCHER_LOGGER):
            task.callbacks[0](task)

    asyncio.run(scenario())
    assert ("Worker task failed for abc" in caplog.text) is logged


def test_asking_for_a_worker_twice_creates_one(tmp_path):
    async def scenario():
        dispatcher = worker_dispatcher(tmp_path)
        dispatcher._ensure_worker("abc")
        first = dispatcher._workers["abc"]
        dispatcher._ensure_worker("abc")
        assert dispatcher._workers["abc"] is first
        await dispatcher.async_stop()

    asyncio.run(scenario())


def test_a_failing_discovery_listener_does_not_stop_the_dispatcher(tmp_path, caplog):
    dispatcher, _manager = make_dispatcher(tmp_path)

    def broken(pulse_id, topic):
        raise RuntimeError("listener failed")

    dispatcher.on_pulse_discovered = broken
    with caplog.at_level(logging.ERROR, logger=DISPATCHER_LOGGER):
        dispatcher._notify_pulse_discovered(PULSE_ID, TOPIC)
    assert "Pulse discovery listener failed" in caplog.text
    dispatcher.on_pulse_discovered = None
    dispatcher._notify_pulse_discovered(PULSE_ID, TOPIC)


# ------------------------------- STATUS and data ------------------------------


def test_a_malformed_status_is_not_counted_as_a_status(tmp_path):
    dispatcher, manager = make_dispatcher(tmp_path)
    dispatcher._process_payload_sync("abc", TOPIC, b'{"status": broken')
    assert manager.status == {}
    assert dispatcher._diag.counters["abc"]["err"] == 1


def test_readings_wait_for_the_status_when_the_pulse_id_is_not_known_yet(tmp_path):
    dispatcher, manager = make_dispatcher(tmp_path)
    dispatcher._devices["abc"] = {"status": {}, "sensors": {}, "has_status": True}
    dispatcher._apply_obis("abc", {"1-0:1.8.0": 1.0})
    assert dispatcher._pending_by_topic["abc"] and manager.readings == {}


def test_without_a_sensor_manager_readings_only_register_the_pulse(tmp_path):
    dispatcher, _manager = make_dispatcher(tmp_path, sensor_manager=False)
    dispatcher._apply_obis_with_pulse_id(PULSE_ID, {"1-0:1.8.0": 1.0, "0-0:96.1.1": "123"})
    assert dispatcher._devices[PULSE_ID]["has_status"] is False


# --------------------------- DLMS and OBIS text routes ------------------------


def test_a_failing_dlms_parse_falls_through_to_the_other_decoders(tmp_path, monkeypatch):
    payload = first_record("HAN-F-28dc17ea75")

    def broken(frame):
        raise ValueError("bad frame")

    monkeypatch.setattr(module, "parse_dlms", broken)
    dispatcher, manager = make_dispatcher(tmp_path)
    dispatcher._process_payload_sync("abc", TOPIC, STATUS)
    dispatcher._process_payload_sync("abc", TOPIC, payload)
    assert manager.reading_updates == []


def test_a_failing_frame_search_falls_through_too(tmp_path, monkeypatch):
    payload = first_record("HAN-F-28dc17ea75")

    def broken(blob):
        raise ValueError("bad blob")
        yield  # a generator, like the real one

    monkeypatch.setattr(module, "iter_dlms_frames_in_blob", broken)
    dispatcher, manager = make_dispatcher(tmp_path)
    dispatcher._process_payload_sync("abc", TOPIC, payload)
    assert manager.reading_updates == []


def test_a_bare_hdlc_frame_without_an_envelope_is_decoded(tmp_path, caplog):
    frame = next(iter(iter_dlms_frames_in_blob(first_record("HAN-F-28dc17ea75"))))
    dispatcher, manager = make_dispatcher(tmp_path, debug=True)
    dispatcher._process_payload_sync("abc", TOPIC, STATUS)
    with caplog.at_level(logging.DEBUG, logger=DISPATCHER_LOGGER):
        dispatcher._process_payload_sync("abc", TOPIC, frame)
    assert manager.reading_updates
    assert "RAW DLMS decoded" in caplog.text


def test_a_bare_hdlc_frame_that_cannot_be_parsed_is_logged(tmp_path, monkeypatch, caplog):
    def broken(frame):
        raise ValueError("bad frame")

    monkeypatch.setattr(module, "parse_dlms", broken)
    dispatcher, _manager = make_dispatcher(tmp_path)
    with caplog.at_level(logging.ERROR, logger=DISPATCHER_LOGGER):
        dispatcher._process_payload_sync("abc", TOPIC, b"\x7e\xa0\x00\x7e")
    assert "RAW DLMS parse error" in caplog.text


def test_a_plain_text_telegram_is_logged_when_asked_to(tmp_path, caplog):
    dispatcher, manager = make_dispatcher(tmp_path, cfg={CONF_LOG_OBIS: True}, debug=True)
    dispatcher._process_payload_sync("abc", TOPIC, STATUS)
    with caplog.at_level(logging.DEBUG, logger=DISPATCHER_LOGGER):
        dispatcher._process_payload_sync("abc", TOPIC, TELEGRAM)
    assert manager.reading_updates
    assert "RAW OBIS:" in caplog.text


def test_a_plain_text_telegram_that_cannot_be_parsed_is_counted_as_unknown(tmp_path, monkeypatch):
    def broken(text):
        raise ValueError("bad telegram")

    monkeypatch.setattr(module, "parse_obis_text", broken)
    dispatcher, _manager = make_dispatcher(tmp_path)
    dispatcher._process_payload_sync("abc", TOPIC, TELEGRAM)
    assert dispatcher._diag.counters["abc"]["err"] == 1


# ------------------------------ skipped misses --------------------------------


class StreamStub:
    def __init__(self, frames=(), skip=False, off=None, skip_after=False) -> None:
        self.result = (list(frames), skip, off)
        self.skip_after = skip_after
        self.cleared = 0

    def feed_blob(self, dev_id, blob):
        return self.result

    def consume_skip_bump(self, dev_id):
        self.cleared += 1
        return self.skip_after


def envelope_payload() -> bytes:
    return b"\x08\x01\x12\x0c" + b"\x01" * 12


@pytest.mark.parametrize("debug", [False, True])
def test_a_blob_without_deflate_is_not_a_miss(tmp_path, debug, caplog):
    dispatcher, _manager = make_dispatcher(tmp_path, debug=debug)
    dispatcher._streams = StreamStub(skip=True)
    with caplog.at_level(logging.DEBUG, logger=DISPATCHER_LOGGER):
        dispatcher._process_payload_sync("abc", TOPIC, envelope_payload())
    assert "abc" not in dispatcher._diag.counters
    assert dispatcher._streams.cleared == 1
    assert ("Blob had no deflate" in caplog.text) is debug


@pytest.mark.parametrize("debug", [False, True])
def test_a_blob_whose_stream_asks_to_skip_the_miss_is_not_counted(tmp_path, debug, caplog):
    dispatcher, _manager = make_dispatcher(tmp_path, debug=debug)
    dispatcher._streams = StreamStub(skip_after=True)
    with caplog.at_level(logging.DEBUG, logger=DISPATCHER_LOGGER):
        dispatcher._process_payload_sync("abc", TOPIC, envelope_payload())
    assert "abc" not in dispatcher._diag.counters
    assert ("tail" in caplog.text) is debug


def test_a_blob_that_cannot_be_decoded_is_a_miss(tmp_path):
    dispatcher, _manager = make_dispatcher(tmp_path)
    dispatcher._streams = StreamStub()
    dispatcher._process_payload_sync("abc", TOPIC, envelope_payload())
    assert dispatcher._diag.counters["abc"]["err"] == 1


def test_frames_without_readings_are_not_counted_as_decoded(tmp_path):
    dispatcher, manager = make_dispatcher(tmp_path)
    dispatcher._streams = StreamStub(frames=["not a telegram"], off=0)
    dispatcher._process_payload_sync("abc", TOPIC, envelope_payload())
    assert manager.reading_updates == [] and "abc" not in dispatcher._diag.counters


@pytest.mark.parametrize("debug", [False, True])
def test_an_unknown_payload_after_a_skipped_blob_is_not_a_miss(tmp_path, debug, caplog):
    dispatcher, _manager = make_dispatcher(tmp_path, debug=debug)
    dispatcher._streams = StreamStub(skip_after=True)
    with caplog.at_level(logging.DEBUG, logger=DISPATCHER_LOGGER):
        dispatcher._process_payload_sync("abc", TOPIC, b"unknown text")
    assert "abc" not in dispatcher._diag.counters
    assert ("Unknown payload" in caplog.text) is debug


def test_the_best_blob_candidate_is_logged_in_debug_and_a_failing_search_is_survived(tmp_path, monkeypatch, caplog):
    dispatcher, _manager = make_dispatcher(tmp_path, debug=True)
    dispatcher._streams = StreamStub(skip=True)
    payload = envelope_payload()
    with caplog.at_level(logging.DEBUG, logger=DISPATCHER_LOGGER):
        monkeypatch.setattr(module, "pick_best_candidate_from_blob", lambda blob: b"\x01" * 20)
        dispatcher._process_payload_sync("abc", TOPIC, payload)
        assert "Envelope blob best-candidate" in caplog.text

        def broken(blob):
            raise ValueError("no candidate")

        monkeypatch.setattr(module, "pick_best_candidate_from_blob", broken)
        dispatcher._process_payload_sync("abc", TOPIC, payload)
    assert "Error picking candidate" in caplog.text
