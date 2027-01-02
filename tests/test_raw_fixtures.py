import base64
import json
import threading
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.tibber_pulse_mqtt.const import CONF_SAVE_RAW_DATA
from custom_components.tibber_pulse_mqtt.dispatcher import TibberDispatcher, _latest_readings
from custom_components.tibber_pulse_mqtt.parsers.dlms_cosem import iter_dlms_frames_in_blob
from custom_components.tibber_pulse_mqtt.parsers.pulse_debug import parse_batching_answer, parse_pulse_debug_text
from custom_components.tibber_pulse_mqtt.parsers.pulse_envelope import iter_len_delimited
from custom_components.tibber_pulse_mqtt.raw_capture import MIN_DATA_MESSAGES
from custom_components.tibber_pulse_mqtt.sensor import TibberCloudConnectionSensor, TibberSensor, _unique_id_for_obis
from custom_components.tibber_pulse_mqtt.util.status import pulse_model, status_get

RAW_FIXTURE_DIR = Path(__file__).parent / "fixtures" / "raw"
RAW_FIXTURES = sorted(RAW_FIXTURE_DIR.glob("*.jsonl"))
class ImmediateLoop:
    def call_soon_threadsafe(self, callback, *args):
        callback(*args)

    def call_soon(self, callback, *args):
        callback(*args)


class ThreadSafeTestLoop:
    def __init__(self):
        self.callbacks = []
        self.scheduling_threads = []

    def call_soon_threadsafe(self, callback, *args):
        self.scheduling_threads.append(threading.get_ident())
        self.callbacks.append((callback, args))


class RecordingSensorManager:
    def __init__(self):
        self.status = {}
        self.readings = {}
        self.reading_updates = []
        self.units = {}
        self.buffers = {}
        self.mbus_types = {}

    def set_mbus_device_types(self, device_id, types):
        self.mbus_types.setdefault(device_id, {}).update(types)

    def update_status_for_device(self, device_id, status):
        self.status[device_id] = status

    def set_obis_units(self, units):
        self.units.update(units)

    def set_obis_buffers(self, device_id, buffers):
        self.buffers.setdefault(device_id, {}).update(buffers)

    def add_or_update(self, device_id, code, value, status):
        self.reading_updates.append((device_id, code, value))
        self.readings.setdefault(device_id, {})[code] = value


def _load_fixture_records(raw_file):
    records = [
        json.loads(line)
        for line in raw_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert records, f"{raw_file.name} contains no MQTT messages"
    return [record for record in records if not _is_pulse_answer(record)]


def _is_pulse_answer(record):
    """Whether the Pulse answers a command or sends a Debug text, which carry no readings."""
    payload = base64.b64decode(record["payload"])
    return parse_pulse_debug_text(payload) is not None or parse_batching_answer(payload) is not None


def _is_status_record(record):
    if record.get("message_type") == "status":
        return True
    if record.get("message_type") is not None:
        return False
    try:
        decoded_json = json.loads(base64.b64decode(record["payload"], validate=True))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    return isinstance(decoded_json, dict) and isinstance(decoded_json.get("status"), dict)


def _order_fixture_records(records, status_first):
    ordered = list(records)
    if status_first:
        target_index = next(
            (index for index, record in enumerate(ordered) if _is_status_record(record)),
            None,
        )
    else:
        target_index = next(
            (index for index, record in enumerate(ordered) if not _is_status_record(record)),
            None,
        )

    if target_index is not None:
        ordered.insert(0, ordered.pop(target_index))
    return ordered


def _replay_fixture(raw_file, tmp_path, records=None, dispatcher_out=None, on_pulse_discovered=None):
    sensor_manager = RecordingSensorManager()
    entry = SimpleNamespace(
        entry_id="fixture", data={}, options={}, runtime_data=SimpleNamespace(sensor_manager=sensor_manager)
    )
    hass = SimpleNamespace(
        config=SimpleNamespace(path=lambda *parts: str(tmp_path.joinpath(*parts))),
        loop=ImmediateLoop(),
    )
    dispatcher = TibberDispatcher(hass, entry)
    if dispatcher_out is not None:
        dispatcher_out.append(dispatcher)
    dispatcher.on_pulse_discovered = on_pulse_discovered
    records = _load_fixture_records(raw_file) if records is None else records

    per_record_updates = []
    for index, record in enumerate(records, start=1):
        topic = record["topic"]
        payload = base64.b64decode(record["payload"], validate=True)
        is_status = _is_status_record(record)
        device_key = topic.split("tibber-pulse-", 1)[-1].split("/", 1)[0]
        reading_count_before = len(sensor_manager.reading_updates)
        pending_count_before = len(dispatcher._pending_by_topic.get(device_key, []))
        dispatcher._process_payload_sync(device_key, topic, payload)
        if not is_status:
            parsed_updates = len(sensor_manager.reading_updates) - reading_count_before
            pending_updates = len(dispatcher._pending_by_topic.get(device_key, [])) - pending_count_before
            assert parsed_updates > 0 or pending_updates > 0, (
                f"{raw_file.name} data record {index} produced no OBIS updates or queued readings"
            )
            per_record_updates.append(parsed_updates + pending_updates)

    return sensor_manager, records, per_record_updates


def _metadata_file_for(raw_file):
    return raw_file.with_suffix(".json")


def _decoded_obis_codes(sensor_manager):
    return sorted({code for _device, code, _value in sensor_manager.reading_updates})


def _decoded_obis_units(sensor_manager):
    return dict(sorted(sensor_manager.units.items()))


def generate_raw_fixture_metadata(raw_fixture_dir=RAW_FIXTURE_DIR, tmp_path=None):
    """Replay raw fixtures and write observed OBIS codes and units beside each fixture."""
    raw_files = sorted(Path(raw_fixture_dir).glob("*.jsonl"))
    if tmp_path is None:
        import tempfile

        with tempfile.TemporaryDirectory() as replay_dir:
            return generate_raw_fixture_metadata(raw_fixture_dir, Path(replay_dir))

    generated_files = []
    for raw_file in raw_files:
        sensor_manager, _records, _updates = _replay_fixture(raw_file, tmp_path / raw_file.stem)
        metadata_file = _metadata_file_for(raw_file)
        metadata_file.write_text(
            json.dumps(
                {
                    "obis_codes": _decoded_obis_codes(sensor_manager),
                    "obis_units": _decoded_obis_units(sensor_manager),
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        generated_files.append(metadata_file)
    return generated_files


def test_forwarded_topic_is_used_as_device_key(monkeypatch):
    entry = SimpleNamespace(entry_id="fixture", data={}, options={})
    hass = SimpleNamespace(loop=ImmediateLoop(), data={})
    dispatcher = TibberDispatcher(hass, entry)

    class CapturingQueue:
        def __init__(self):
            self.items = []

        def full(self):
            return False

        def put_nowait(self, item):
            self.items.append(item)

    queue = CapturingQueue()
    monkeypatch.setattr(
        dispatcher,
        "_ensure_worker",
        lambda dev_id: dispatcher._queues.setdefault(dev_id, queue),
    )
    payload = b"sample"

    dispatcher.on_mqtt_message("Tibber", payload)

    assert queue.items == [("Tibber", "Tibber", payload)]


@pytest.mark.parametrize(
    "filename",
    ["F-55bc424cac.jsonl", "F-62856487d9.jsonl"],
)
def test_batched_single_phase_kaifa_frames_decode_all_measurements(filename, tmp_path):
    raw_file = RAW_FIXTURE_DIR / filename
    sensor_manager, _records, per_record_updates = _replay_fixture(raw_file, tmp_path)

    decoded_codes = set(_decoded_obis_codes(sensor_manager))
    assert {
        "1-0:1.7.0",
        "1-0:2.7.0",
        "1-0:3.7.0",
        "1-0:4.7.0",
        "1-0:31.7.0",
        "1-0:32.7.0",
    } <= decoded_codes
    assert sensor_manager.units["1-0:31.7.0"] == "A"
    assert sensor_manager.units["1-0:32.7.0"] == "V"
    # Five telegrams: all with the power only, or one of them with every reading
    assert set(per_record_updates) <= {1, 8}


def _spy_on_telegrams(monkeypatch, before=None) -> list:
    """Collect the telegrams of every message; ``before`` can change what is applied."""
    messages: list = []
    decoded = TibberDispatcher._decoded

    def spy(self, dev_id, telegrams):
        messages.append(telegrams)
        for part in before(telegrams) if before else [telegrams]:
            decoded(self, dev_id, part)

    monkeypatch.setattr(TibberDispatcher, "_decoded", spy)
    return messages


@pytest.mark.parametrize("raw_file", RAW_FIXTURES, ids=lambda path: path.name)
def test_a_message_gives_each_sensor_only_its_latest_reading(raw_file, tmp_path, monkeypatch):
    """Home Assistant would store every telegram of a batch with the same time."""
    records = _load_fixture_records(raw_file)
    for index, record in enumerate(records):
        if _is_status_record(record):
            continue
        # One message at a time after a STATUS, so that every message is compared
        message = [next(r for r in records if _is_status_record(r)), record]
        with monkeypatch.context() as patch:
            _spy_on_telegrams(patch, before=lambda telegrams: [[telegram] for telegram in telegrams])
            one_by_one, _, _ = _replay_fixture(raw_file, tmp_path / f"{index}a", message)
        latest, _, _ = _replay_fixture(raw_file, tmp_path / f"{index}b", message)

        codes = [code for _, code, _ in latest.reading_updates]
        assert len(codes) == len(set(codes))
        assert latest.readings == one_by_one.readings
        assert latest.units == one_by_one.units
        assert latest.buffers == one_by_one.buffers
        assert latest.mbus_types == one_by_one.mbus_types


def _stamped_telegrams(payload):
    """(time, telegram) of each telegram in an envelope; the Pulse stamps them in milliseconds."""
    chunks = [data for depth, _, _, data in iter_len_delimited(payload, 0, 0) if data[:1] == b"\x09"]
    return [
        (int.from_bytes(chunk[1:9], "little"), [data for *_, data in iter_len_delimited(chunk, 0, 0)][-1])
        for chunk in chunks
    ]


# The clock is redacted in the first one; the others send DLMS, whose clock is not read
P1_WITHOUT_CLOCK = {"TLC01-3ac2ccfb54", "TLC01-eb6e66df22", "TLC01-1e5451f5b9", "TLC01-2942cf3ea6"}


@pytest.mark.parametrize("raw_file", RAW_FIXTURES, ids=lambda path: path.name)
def test_the_latest_reading_is_the_one_measured_last(raw_file, tmp_path, monkeypatch):
    """The telegrams come in the order the Pulse got them, in a message and between messages."""
    messages = _spy_on_telegrams(monkeypatch)
    _, records, _ = _replay_fixture(raw_file, tmp_path)
    payloads = [base64.b64decode(r["payload"]) for r in records if not _is_status_record(r)]
    assert len(messages) == len(payloads)

    stamped = [_stamped_telegrams(payload) for payload in payloads]
    stamps = [stamp for telegrams in stamped for stamp, _ in telegrams]
    assert stamps == sorted(set(stamps))
    if raw_file.name.startswith(("HAN-", "F-")):
        assert all(stamped)
        for payload, telegrams in zip(payloads, stamped):
            assert list(iter_dlms_frames_in_blob(payload))[-1] == telegrams[-1][1]

    # A P1 meter also sends its own clock, unless it is redacted
    clocks = [telegram.get("0-0:1.0.0") for telegrams in messages for telegram in telegrams]
    clocks = [clock for clock in clocks if clock not in (None, "[redacted]")]
    assert clocks == sorted(set(clocks))
    assert bool(clocks) == (raw_file.name.startswith("TLC01") and raw_file.stem not in P1_WITHOUT_CLOCK)


def test_units_and_buffers_of_all_telegrams_in_a_message_are_kept():
    first = {"a": 1.0, "b": 2.0, "_units": {"a": "kW", "b": "V"}, "_buffers": {"x": {"n": 1}}}
    second = {"a": 3.0, "c": 4.0, "_units": {"a": "W", "c": "A"}}
    assert _latest_readings([first, second]) == {
        "a": 3.0, "b": 2.0, "c": 4.0,
        "_units": {"a": "W", "b": "V", "c": "A"},
        "_buffers": {"x": {"n": 1}},
    }
    assert first["_units"] == {"a": "kW", "b": "V"}, "the telegrams are not changed"


def test_uncompressed_batches_decode_every_telegram(tmp_path, monkeypatch):
    """With compression off, a batch holds one or more plain-text telegrams."""
    raw_file = RAW_FIXTURE_DIR / "TLC01-ba93d786d1.jsonl"
    dispatchers = []
    messages = _spy_on_telegrams(monkeypatch)
    sensor_manager, records, _ = _replay_fixture(raw_file, tmp_path, dispatcher_out=dispatchers)

    status = next(iter(sensor_manager.status.values()))
    assert (status["mdb"], status["mdb_zlib"], status["bdtl"]) == (1, 0, 0)

    # The meter's clock is in every telegram, so it tells which ones were read.
    data = [base64.b64decode(r["payload"]) for r in records if not _is_status_record(r)]
    clocks = [telegram["0-0:1.0.0"] for telegrams in messages for telegram in telegrams]
    shown = [value for _, code, value in sensor_manager.reading_updates if code == "0-0:1.0.0"]
    assert shown == [telegrams[-1]["0-0:1.0.0"] for telegrams in messages]
    assert len(data) == 17
    assert [payload.count(b"/LGF5E360") for payload in data].count(2) == 3
    assert len(clocks) == len(set(clocks)) == 20
    assert clocks == sorted(clocks)

    counters = dispatchers[0].decode_counters(next(iter(sensor_manager.status)))
    assert counters["err"] == 0
    assert counters["ok"] == len(records)


def _han_frames(payload):
    """The DLMS telegrams in the envelope of a Pulse HAN."""
    fields = list(iter_len_delimited(payload, 0, 1))
    return [data for depth, _, _, data in fields if depth == 1 and data[:1] == b"\x7e"]


@pytest.mark.parametrize(
    "raw_file",
    [path for path in RAW_FIXTURES if path.name.startswith(("HAN-", "F-"))],
    ids=lambda path: path.name,
)
def test_han_telegrams_are_read_one_by_one_without_batching(raw_file, tmp_path):
    """With batching off, a Pulse HAN is expected to send each telegram as raw DLMS."""
    records = _load_fixture_records(raw_file)
    single = []
    for record in records:
        if _is_status_record(record):
            single.append(record)
            continue
        frames = _han_frames(base64.b64decode(record["payload"]))
        assert frames
        single += [{**record, "payload": base64.b64encode(frame).decode()} for frame in frames]

    batched, _, _ = _replay_fixture(raw_file, tmp_path / "batched", records)
    unbatched, _, _ = _replay_fixture(raw_file, tmp_path / "single", single)

    assert unbatched.readings == batched.readings
    assert unbatched.units == batched.units


def test_uncompressed_batches_have_the_same_sensors_as_compressed_ones(tmp_path):
    """Changing the compression setting must neither add sensors nor lose any."""
    plain, _, _ = _replay_fixture(RAW_FIXTURE_DIR / "TLC01-ba93d786d1.jsonl", tmp_path / "plain")
    packed, _, _ = _replay_fixture(RAW_FIXTURE_DIR / "TLC01-8294d970bc.jsonl", tmp_path / "packed")

    assert _decoded_obis_codes(plain) == _decoded_obis_codes(packed)
    assert _decoded_obis_units(plain) == _decoded_obis_units(packed)


def test_dispatcher_captures_unrecognized_data_messages(tmp_path):
    device_key = "topic-device"
    topic = f"tibber-pulse-{device_key}/publish"
    status_payload = b'{"status":{"ID":"pulse-1","hwmodel":"Unknown meter"}}'
    entry = SimpleNamespace(
        entry_id="fixture",
        data={CONF_SAVE_RAW_DATA: True},
        options={},
    )
    hass = SimpleNamespace(
        config=SimpleNamespace(path=lambda *parts: str(tmp_path.joinpath(*parts))),
        loop=ImmediateLoop(),
        data={},
    )
    dispatcher = TibberDispatcher(hass, entry)

    dispatcher._process_payload_sync(device_key, topic, status_payload)
    raw_payloads = [bytes([0x00, 0xFF, index]) for index in range(MIN_DATA_MESSAGES)]
    for payload in raw_payloads:
        dispatcher._process_payload_sync(device_key, topic, payload)

    capture_file = next((tmp_path / "www/tibber_pulse_mqtt/raw").glob("*.jsonl"))
    records = [json.loads(line) for line in capture_file.read_text(encoding="utf-8").splitlines()]
    synthetic_id = json.loads(base64.b64decode(records[0]["payload"]))["status"]["ID"]
    assert synthetic_id.startswith("test-")
    assert records[0]["topic"] == f"tibber-pulse-{synthetic_id}/publish"
    assert records[0]["payload_redacted"] is True
    assert [base64.b64decode(record["payload"]) for record in records[1:]] == raw_payloads
    assert all(record["payload_opaque"] is True for record in records[1:])


def test_apply_obis_schedules_all_sensor_manager_calls_thread_safely():
    loop = ThreadSafeTestLoop()
    sensor_manager = RecordingSensorManager()
    entry = SimpleNamespace(
        entry_id="fixture", data={}, options={}, runtime_data=SimpleNamespace(sensor_manager=sensor_manager)
    )
    hass = SimpleNamespace(loop=loop)
    dispatcher = TibberDispatcher(hass, entry)
    obis = {
        "0-0:96.1.1": "meter-serial",
        "1-0:1.8.0": 123.0,
        "_units": {"1-0:1.8.0": "kWh"},
    }

    worker = threading.Thread(target=dispatcher._apply_obis_with_pulse_id, args=("pulse-id", obis))
    worker.start()
    worker.join()

    assert len(loop.callbacks) == 3
    assert set(loop.scheduling_threads) == {worker.ident}
    for callback, args in loop.callbacks:
        callback(*args)

    assert sensor_manager.units == {"1-0:1.8.0": "kWh"}
    assert {code for _device, code, _value in sensor_manager.reading_updates} == {
        "0-0:96.1.1", "1-0:1.8.0"
    }


@pytest.mark.parametrize(
    "raw_file",
    RAW_FIXTURES or [None],
    ids=lambda path: path.name if path else "no-raw-captures",
)
def test_raw_fixture_replays_through_dispatcher(raw_file, tmp_path):
    if raw_file is None:
        pytest.skip("Place shared MQTT JSONL captures in tests/fixtures/raw")

    sensor_manager, _records, per_record_updates = _replay_fixture(raw_file, tmp_path)

    assert any(status_get(status, "ID") for status in sensor_manager.status.values()), (
        f"{raw_file.name} did not decode a STATUS message"
    )
    assert len(per_record_updates) > 0


@pytest.mark.parametrize("raw_file", RAW_FIXTURES, ids=lambda path: path.name)
def test_raw_fixture_dispatcher_handles_both_status_data_orders(raw_file, tmp_path):
    records = _load_fixture_records(raw_file)
    status_records = [record for record in records if _is_status_record(record)]
    data_records = [record for record in records if not _is_status_record(record)]
    assert status_records, f"{raw_file.name} contains no STATUS messages"
    assert data_records, f"{raw_file.name} contains no data messages"

    data_first_records = _order_fixture_records(records, status_first=False)
    status_first_records = _order_fixture_records(records, status_first=True)
    assert data_first_records[0] in data_records
    assert status_first_records[0] == status_records[0]

    data_first_manager, _records, data_first_updates = _replay_fixture(
        raw_file, tmp_path / "data-first", data_first_records
    )
    status_first_manager, _records, status_first_updates = _replay_fixture(
        raw_file, tmp_path / "status-first", status_first_records
    )

    assert len(data_first_updates) == len(data_records)
    assert len(status_first_updates) == len(data_records)
    assert data_first_manager.reading_updates == status_first_manager.reading_updates


@pytest.mark.parametrize(
    "raw_file",
    RAW_FIXTURES,
    ids=lambda path: path.name,
)
def test_raw_fixture_has_sufficient_decoded_obis_coverage(raw_file, tmp_path):
    sensor_manager, _records, per_record_updates = _replay_fixture(raw_file, tmp_path)

    code_counts = Counter(code for _device, code, _value in sensor_manager.reading_updates)
    assert all(isinstance(value, (float, int, str)) for _device, _code, value in sensor_manager.reading_updates)
    metadata_file = _metadata_file_for(raw_file)
    assert metadata_file.is_file(), f"{raw_file.name} is missing metadata file {metadata_file.name}"
    metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
    expected_codes = set(metadata["obis_codes"])
    assert expected_codes <= code_counts.keys(), f"{raw_file.name} is missing expected OBIS readings"
    assert sensor_manager.units, f"{raw_file.name} did not provide OBIS unit mappings"
    # Pulse HAN firmware reports only the hardware revision (Hw), not hwmodel; the KM sends only product
    assert all(status_get(status, "hwmodel", "Hw", "product") for status in sensor_manager.status.values()), (
        f"{raw_file.name} did not decode STATUS hardware model or revision"
    )
    assert len(per_record_updates) == sum(record.get("message_type") != "status" for record in _records)


@pytest.mark.parametrize("raw_file", RAW_FIXTURES, ids=lambda path: path.name)
def test_raw_fixture_normalizes_units_for_known_obis_codes(raw_file, tmp_path):
    sensor_manager, _records, _per_record_updates = _replay_fixture(raw_file, tmp_path)

    metadata_file = _metadata_file_for(raw_file)
    assert metadata_file.is_file(), f"{raw_file.name} is missing metadata file {metadata_file.name}"
    metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
    expected_units = metadata["obis_units"]
    assert expected_units, f"{raw_file.name} has no expected OBIS unit mappings"
    for code, expected_unit in expected_units.items():
        assert sensor_manager.units.get(code) == expected_unit, (
            f"{raw_file.name} has unexpected normalized unit for OBIS code {code}"
        )


@pytest.mark.parametrize("raw_file", RAW_FIXTURES, ids=lambda path: path.name)
def test_raw_fixture_obis_codes_keep_legacy_unique_ids(raw_file):
    metadata_file = _metadata_file_for(raw_file)
    metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
    codes = metadata["obis_codes"]
    device_id = "pulse-id"

    expected = {
        f"tibber_{device_id}_{code.replace(':', '_').replace('.', '_')}"
        for code in codes
    }
    actual = {_unique_id_for_obis(device_id, code) for code in codes}

    assert actual == expected


@pytest.mark.parametrize("raw_file", RAW_FIXTURES, ids=lambda path: path.name)
def test_raw_fixture_replay_is_repeatable(raw_file, tmp_path):
    first_manager, _first_records, _ = _replay_fixture(raw_file, tmp_path / "first")
    second_manager, _second_records, _ = _replay_fixture(raw_file, tmp_path / "second")

    first_codes = Counter(code for _device, code, _value in first_manager.reading_updates)
    second_codes = Counter(code for _device, code, _value in second_manager.reading_updates)
    assert first_codes == second_codes
    assert first_manager.units == second_manager.units
    assert {key: set(status) for key, status in first_manager.status.items()} == {
        key: set(status) for key, status in second_manager.status.items()
    }


@pytest.mark.parametrize("raw_file", RAW_FIXTURES, ids=lambda path: path.stem)
@pytest.mark.parametrize("status_first", [True, False], ids=["status-first", "data-first"])
def test_discovered_pulses_follow_the_status_messages(raw_file, status_first, tmp_path):
    """Forwarding is offered for every Pulse that sent STATUS, with the topic it publishes on."""
    records = _order_fixture_records(_load_fixture_records(raw_file), status_first)
    expected = {}
    for record in records:
        if not _is_status_record(record):
            continue
        status = json.loads(base64.b64decode(record["payload"]))["status"]
        pulse_id = str(status_get(status, "ID") or "").strip()
        if pulse_id:
            expected[pulse_id] = record["topic"]

    dispatchers = []
    _replay_fixture(raw_file, tmp_path, records, dispatcher_out=dispatchers)

    discovered = dispatchers[0].discovered_pulses
    assert {pulse_id: info["topic"] for pulse_id, info in discovered.items()} == expected
    for pulse_id, info in discovered.items():
        assert str(status_get(info["status"], "ID")).strip() == pulse_id


@pytest.mark.parametrize("raw_file", RAW_FIXTURES, ids=lambda path: path.stem)
@pytest.mark.parametrize("status_first", [True, False], ids=["status-first", "data-first"])
def test_each_pulse_is_announced_once_with_the_topic_of_its_first_status(raw_file, status_first, tmp_path):
    records = _order_fixture_records(_load_fixture_records(raw_file), status_first)
    expected = {}
    for record in records:
        if not _is_status_record(record):
            continue
        status = json.loads(base64.b64decode(record["payload"]))["status"]
        pulse_id = str(status_get(status, "ID") or "").strip()
        if pulse_id:
            expected.setdefault(pulse_id, record["topic"])

    announced = []
    _replay_fixture(
        raw_file, tmp_path, records, on_pulse_discovered=lambda pulse_id, topic: announced.append((pulse_id, topic))
    )

    assert announced == list(expected.items())


def test_a_failing_discovery_listener_does_not_break_message_processing(tmp_path):
    raw_file = RAW_FIXTURES[0]

    def broken(pulse_id, topic):
        raise RuntimeError("boom")

    # _replay_fixture asserts that every data message still produced readings
    _replay_fixture(raw_file, tmp_path, on_pulse_discovered=broken)


@pytest.mark.parametrize("raw_file", RAW_FIXTURES, ids=lambda path: path.name)
def test_raw_fixture_pulse_gets_the_same_device_description_from_every_entity(raw_file, tmp_path):
    """The OBIS sensors and the Tibber Cloud entities share one Pulse device and must agree on it."""
    sensor_manager, _records, _per_record_updates = _replay_fixture(raw_file, tmp_path)
    assert sensor_manager.status, f"{raw_file.name} did not decode a STATUS message"

    for pulse_id, status in sensor_manager.status.items():
        sensor_info = dict(TibberSensor("uid", pulse_id, "1-0:1.8.0", None, status).device_info)
        hub = SimpleNamespace(dispatcher=SimpleNamespace(discovered_pulses={pulse_id: {"status": status}}))
        subentry = SimpleNamespace(subentry_id="sub", data={"pulse_id": pulse_id})
        cloud_info = TibberCloudConnectionSensor(hub, subentry).device_info
        cloud_info = cloud_info.as_dict() if hasattr(cloud_info, "as_dict") else dict(cloud_info)

        assert sensor_info["model"] == pulse_model(status)
        assert sensor_info["hw_version"] == status_get(status, "Hw")
        assert sensor_info["sw_version"] == status_get(status, "Build")
        assert {key: sensor_info[key] for key in cloud_info} == cloud_info
