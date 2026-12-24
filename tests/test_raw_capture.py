import base64
import json

from custom_components.tibber_pulse_mqtt.raw_capture import RawMessageCapture
from custom_components.tibber_pulse_mqtt.raw_capture import MAX_CAPTURE_MESSAGES, MIN_DATA_MESSAGES


def test_capture_waits_for_status_and_minimum_data_messages(tmp_path):
    capture = RawMessageCapture(tmp_path)
    device_key = "topic-device"
    status_payload = b'{"status":{"ID":"pulse-1","hwmodel":"Pulse P1"}}'

    topic = "tibber-pulse-topic-device/publish"
    capture.record(device_key, topic, status_payload, is_status=True)
    capture.set_status(device_key, {"ID": "pulse-1", "hwmodel": "Pulse P1"}, topic, status_payload)
    assert not list(tmp_path.glob("*.jsonl"))

    for reading in range(MIN_DATA_MESSAGES):
        payload = f"reading-{reading}".encode()
        capture.record(device_key, topic, payload)
        if reading < MIN_DATA_MESSAGES - 1:
            assert not list(tmp_path.glob("*.jsonl"))

    files = list(tmp_path.glob("Pulse_P1-*.jsonl"))
    assert len(files) == 1
    records = [json.loads(line) for line in files[0].read_text(encoding="utf-8").splitlines()]
    assert len(records) == MIN_DATA_MESSAGES + 1
    sanitized_status = json.loads(base64.b64decode(records[0]["payload"]))
    synthetic_id = sanitized_status["status"]["ID"]
    assert synthetic_id.startswith("test-")
    assert records[0]["payload_redacted"] is True
    assert records[1]["payload_opaque"] is True
    assert records[0]["topic_redacted"] is True
    assert records[0]["topic"] == f"tibber-pulse-{synthetic_id}/publish"
    assert all(record["topic"] == records[0]["topic"] for record in records)


def test_capture_preserves_data_before_late_status(tmp_path):
    capture = RawMessageCapture(tmp_path)
    device_key = "topic-device"
    topic = "tibber-pulse-topic-device/publish"
    readings = [f"reading-{index}".encode() for index in range(MIN_DATA_MESSAGES)]

    for payload in readings:
        capture.record(device_key, topic, payload)
    assert not list(tmp_path.glob("*.jsonl"))

    status_payload = b'{"status":{"ID":"pulse-late","hwmodel":"Pulse P1"}}'
    capture.record(device_key, topic, status_payload, is_status=True)
    capture.set_status(device_key, {"ID": "pulse-late", "hwmodel": "Pulse P1"}, topic, status_payload)

    capture_file = next(tmp_path.glob("Pulse_P1-*.jsonl"))
    records = [json.loads(line) for line in capture_file.read_text(encoding="utf-8").splitlines()]
    assert [base64.b64decode(record["payload"]) for record in records[:MIN_DATA_MESSAGES]] == readings
    status_record = records[MIN_DATA_MESSAGES]
    assert json.loads(base64.b64decode(status_record["payload"]))["status"]["hwmodel"] == "Pulse P1"


def test_capture_appends_messages_after_threshold(tmp_path):
    capture = RawMessageCapture(tmp_path)
    device_key = "topic-device"
    capture.record(device_key, "pulse/status", b"status", is_status=True)
    capture.set_status(device_key, {"ID": "pulse-1", "hwmodel": "Pulse/P1"}, "pulse/status", b"status")
    for index in range(MIN_DATA_MESSAGES):
        capture.record(device_key, "pulse/data", f"reading-{index}".encode())

    capture.record(device_key, "pulse/data", b"later message")

    files = list(tmp_path.glob("Pulse_P1-*.jsonl"))
    assert len(files) == 1
    records = [json.loads(line) for line in files[0].read_text(encoding="utf-8").splitlines()]
    assert [base64.b64decode(record["payload"]) for record in records] == [
        b"status",
        *(f"reading-{index}".encode() for index in range(MIN_DATA_MESSAGES)),
        b"later message",
    ]


def test_repeated_status_does_not_create_new_capture_file(tmp_path):
    capture = RawMessageCapture(tmp_path)
    device_key = "topic-device"
    topic = "tibber-pulse-topic-device/publish"
    status = {"ID": "pulse-1", "hwmodel": "Pulse P1"}
    status_payload = json.dumps({"status": status}).encode()

    capture.record(device_key, topic, status_payload, is_status=True)
    capture.set_status(device_key, status, topic, status_payload)
    for index in range(MIN_DATA_MESSAGES):
        capture.record(device_key, topic, f"reading-{index}".encode())

    original_file = next(tmp_path.glob("*.jsonl"))
    capture.record(device_key, topic, status_payload, is_status=True)
    capture.set_status(device_key, status, topic, status_payload)
    capture.record(device_key, topic, b"later reading")

    files = list(tmp_path.glob("*.jsonl"))
    assert files == [original_file]
    records = [json.loads(line) for line in original_file.read_text(encoding="utf-8").splitlines()]
    assert base64.b64decode(records[-1]["payload"]) == b"later reading"


def test_repeated_status_messages_are_sanitized_and_appended(tmp_path):
    capture = RawMessageCapture(tmp_path)
    device_key = "topic-device"
    topic = "tibber-pulse-topic-device/publish"
    initial_status = {"ID": "pulse-original", "hwmodel": "Pulse P1"}
    initial_payload = json.dumps({"status": initial_status}).encode()

    capture.record(device_key, topic, initial_payload, is_status=True)
    capture.set_status(device_key, initial_status, topic, initial_payload)
    for index in range(MIN_DATA_MESSAGES):
        capture.record(device_key, topic, f"reading-{index}".encode())

    first_file = next(tmp_path.glob("*.jsonl"))
    later_statuses = [
        {"ID": "pulse-original", "hwmodel": "Pulse P1", "IP": "192.0.2.10", "ssid": "private-wifi-1"},
        {"ID": "pulse-original", "hwmodel": "Pulse P1", "IP": "192.0.2.11", "ssid": "private-wifi-2"},
    ]
    for status in later_statuses:
        payload = json.dumps({"status": status}).encode()
        capture.record(device_key, topic, payload, is_status=True)
        capture.set_status(device_key, status, topic, payload)

    assert list(tmp_path.glob("*.jsonl")) == [first_file]
    records = [json.loads(line) for line in first_file.read_text(encoding="utf-8").splitlines()]
    saved_statuses = [
        json.loads(base64.b64decode(record["payload"]))["status"]
        for record in records
        if record["message_type"] == "status"
    ]
    assert len(saved_statuses) == 3
    synthetic_ids = {status["ID"] for status in saved_statuses}
    assert len(synthetic_ids) == 1
    assert next(iter(synthetic_ids)).startswith("test-")
    assert all(status["IP"] == "[redacted]" and status["ssid"] == "[redacted]" for status in saved_statuses[1:])
    assert "pulse-original" not in first_file.read_text(encoding="utf-8")
    assert "private-wifi" not in first_file.read_text(encoding="utf-8")


def test_capture_preserves_status_when_buffer_evicts_it(tmp_path):
    capture = RawMessageCapture(tmp_path)
    device_key = "topic-device"
    status_payload = b'{"status":{"ID":"pulse-1","hwmodel":"Pulse P1"}}'
    capture.record(device_key, "pulse/status", status_payload, is_status=True)

    for index in range(MAX_CAPTURE_MESSAGES + 25):
        capture.record(device_key, "pulse/data", f"message-{index}".encode())
    capture.record(device_key, "pulse/status", status_payload, is_status=True)
    capture.set_status(device_key, {"ID": "pulse-1", "hwmodel": "Pulse P1"}, "pulse/status", status_payload)

    capture_file = next(tmp_path.glob("*.jsonl"))
    records = [json.loads(line) for line in capture_file.read_text(encoding="utf-8").splitlines()]
    assert len(records) == MAX_CAPTURE_MESSAGES
    assert any(
        record.get("payload_redacted")
        and json.loads(base64.b64decode(record["payload"])).get("status", {}).get("ID", "").startswith("test-")
        for record in records
    )


def test_capture_caps_interleaved_status_and_data_messages_together(tmp_path):
    capture = RawMessageCapture(tmp_path)
    device_key = "device"
    topic = "tibber-pulse-device/publish"
    status = {"ID": "pulse-1", "hwmodel": "Pulse P1"}
    status_payload = json.dumps({"status": status}).encode()
    capture.record(device_key, topic, status_payload, is_status=True)
    capture.set_status(device_key, status, topic, status_payload)

    for index in range(MIN_DATA_MESSAGES):
        capture.record(device_key, topic, f"data-{index}".encode())

    for index in range(MAX_CAPTURE_MESSAGES * 2):
        if index % 3 == 0:
            next_status = {
                "ID": "pulse-1",
                "hwmodel": "Pulse P1",
                "IP": f"192.0.2.{index % 250 + 1}",
                "ssid": f"private-{index}",
            }
            next_payload = json.dumps({"status": next_status}).encode()
            capture.record(device_key, topic, next_payload, is_status=True)
            capture.set_status(device_key, next_status, topic, next_payload)
        else:
            capture.record(device_key, topic, f"later-data-{index}".encode())

    capture_file = next(tmp_path.glob("*.jsonl"))
    text = capture_file.read_text(encoding="utf-8")
    records = [json.loads(line) for line in text.splitlines()]
    assert len(records) == MAX_CAPTURE_MESSAGES
    assert any(record["message_type"] == "status" for record in records)
    assert any(record["message_type"] == "data" for record in records)
    for record in records:
        if record["message_type"] == "status":
            saved_status = json.loads(base64.b64decode(record["payload"]))["status"]
            assert saved_status["ID"].startswith("test-")
            assert saved_status.get("IP", "[redacted]") == "[redacted]"
            assert saved_status.get("ssid", "[redacted]") == "[redacted]"
    assert "192.0.2." not in text
    assert "private-" not in text


def test_late_status_keeps_pre_capture_buffer_within_total_cap(tmp_path):
    capture = RawMessageCapture(tmp_path)
    device_key = "device"
    topic = "tibber-pulse-device/publish"
    for index in range(MAX_CAPTURE_MESSAGES - 1):
        capture.record(device_key, topic, f"data-{index}".encode())

    status = {"ID": "pulse-late", "hwmodel": "Pulse P1"}
    payload = json.dumps({"status": status}).encode()
    capture.record(device_key, topic, payload, is_status=True)
    capture.set_status(device_key, status, topic, payload)

    capture_file = next(tmp_path.glob("*.jsonl"))
    records = [json.loads(line) for line in capture_file.read_text(encoding="utf-8").splitlines()]
    assert len(records) == MAX_CAPTURE_MESSAGES
    assert sum(record["message_type"] == "status" for record in records) == 1
    assert sum(record["message_type"] == "data" for record in records) == MAX_CAPTURE_MESSAGES - 1


def test_capture_redacts_sensitive_status_fields(tmp_path):
    capture = RawMessageCapture(tmp_path)
    status = {
        "ID": "pulse-secret",
        "hwmodel": "Pulse P1",
        "Build": "firmware-secret-build",
        "mdb": 0,
        "mdb_zlib": 0,
        "bdtl": 54,
        "IP": "192.0.2.42",
        "ssid": "private-network",
        "password": "private-password",
    }
    status_payload = json.dumps({"status": status}).encode()
    capture.record("pulse-secret", "tibber-pulse-pulse-secret/publish", status_payload, is_status=True)
    capture.set_status("pulse-secret", status, "tibber-pulse-pulse-secret/publish", status_payload)
    for index in range(MIN_DATA_MESSAGES):
        capture.record("pulse-secret", "tibber-pulse-pulse-secret/publish", f"reading-{index}".encode())

    capture_file = next(tmp_path.glob("*.jsonl"))
    capture_text = capture_file.read_text(encoding="utf-8")
    records = [json.loads(line) for line in capture_text.splitlines()]
    saved_status = json.loads(base64.b64decode(records[0]["payload"]))["status"]
    synthetic_id = saved_status["ID"]
    assert synthetic_id.startswith("test-")
    assert saved_status == {
        "ID": synthetic_id,
        "hwmodel": "Pulse P1",
        "Build": "firmware-secret-build",
        "mdb": 0,
        "mdb_zlib": 0,
        "bdtl": 54,
        "IP": "[redacted]",
        "ssid": "[redacted]",
        "password": "[redacted]",
    }
    assert "pulse-secret" not in capture_text
    assert records[0]["topic"] == f"tibber-pulse-{synthetic_id}/publish"


def test_capture_redacts_known_obis_identifiers_and_flags_opaque_data(tmp_path):
    capture = RawMessageCapture(tmp_path)
    status_payload = b'{"status":{"ID":"pulse-1","hwmodel":"Pulse P1"}}'
    capture.record("device", "pulse/status", status_payload, is_status=True)
    capture.set_status("device", {"ID": "pulse-1", "hwmodel": "Pulse P1"}, "pulse/status", status_payload)
    obis_payload = b"/ABC5\\n0-0:96.1.1(123456789)\\n1-0:1.8.0(123.45*kWh)!"
    capture.record("device", "pulse/data", obis_payload)
    for index in range(MIN_DATA_MESSAGES - 1):
        capture.record("device", "pulse/data", bytes([0xFF, index]))

    capture_file = next(tmp_path.glob("*.jsonl"))
    records = [json.loads(line) for line in capture_file.read_text(encoding="utf-8").splitlines()]
    saved_obis = base64.b64decode(records[1]["payload"])
    assert b"123456789" not in saved_obis
    assert b"1-0:1.8.0(123.45*kWh)" in saved_obis
    assert records[1]["payload_redacted"] is True
    assert records[2]["payload_opaque"] is True
    assert base64.b64decode(records[2]["payload"]) == bytes([0xFF, 0])


def test_capture_redacts_obis_identifiers_on_every_channel(tmp_path):
    """Identifiers reported for M-Bus devices (0-n:...) must be redacted like channel 0."""
    capture = RawMessageCapture(tmp_path)
    status_payload = b'{"status":{"ID":"pulse-1","hwmodel":"Pulse P1"}}'
    capture.record("device", "pulse/status", status_payload, is_status=True)
    capture.set_status("device", {"ID": "pulse-1", "hwmodel": "Pulse P1"}, "pulse/status", status_payload)
    obis_payload = (
        b"/KFM5KAIFA-METER\r\n\r\n"
        b"0-0:96.1.1(111111111)\r\n"
        b"0-1:24.1.0(003)\r\n"
        b"0-1:96.1.0(222222222)\r\n"
        b"0-1:24.2.1(261108192009W)(02045.886*m3)\r\n"
        b"0-2:96.1.0(333333333)\r\n"
        b"!5E9F"
    )
    for _ in range(MIN_DATA_MESSAGES):
        capture.record("device", "pulse/data", obis_payload)

    capture_file = next(tmp_path.glob("*.jsonl"))
    records = [json.loads(line) for line in capture_file.read_text(encoding="utf-8").splitlines()]
    saved_obis = base64.b64decode(records[1]["payload"])
    assert b"111111111" not in saved_obis
    assert b"222222222" not in saved_obis
    assert b"333333333" not in saved_obis
    assert b"0-1:96.1.0([redacted])" in saved_obis
    assert b"0-2:96.1.0([redacted])" in saved_obis
    # Measurements and device type stay intact for troubleshooting.
    assert b"0-1:24.1.0(003)" in saved_obis
    assert b"0-1:24.2.1(261108192009W)(02045.886*m3)" in saved_obis
    assert records[1]["payload_redacted"] is True


def test_capture_uses_distinct_synthetic_ids_for_devices(tmp_path):
    capture = RawMessageCapture(tmp_path)
    for device_key, original_id in (("device-one", "pulse-original-one"), ("device-two", "pulse-original-two")):
        topic = f"tibber-pulse-{device_key}/publish"
        payload = json.dumps({"status": {"ID": original_id, "hwmodel": "Pulse P1"}}).encode()
        capture.record(device_key, topic, payload, is_status=True)
        capture.set_status(device_key, {"ID": original_id, "hwmodel": "Pulse P1"}, topic, payload)
        for index in range(MIN_DATA_MESSAGES):
            capture.record(device_key, topic, f"reading-{index}".encode())

    ids = set()
    for capture_file in tmp_path.glob("*.jsonl"):
        first_record = json.loads(capture_file.read_text(encoding="utf-8").splitlines()[0])
        synthetic_id = json.loads(base64.b64decode(first_record["payload"]))["status"]["ID"]
        ids.add(synthetic_id)
        assert first_record["topic"] == f"tibber-pulse-{synthetic_id}/publish"
        assert "pulse-original" not in capture_file.read_text(encoding="utf-8")
    assert len(ids) == 2


def _saved_capture(tmp_path, monkeypatch=None):
    capture = RawMessageCapture(tmp_path)
    topic = "tibber-pulse-topic-device/publish"
    status = b'{"status":{"ID":"pulse-1","hwmodel":"Pulse P1"}}'
    capture.record("dev", topic, status, is_status=True)
    capture.set_status("dev", {"ID": "pulse-1", "hwmodel": "Pulse P1"}, topic, status)
    for reading in range(MIN_DATA_MESSAGES):
        capture.record("dev", topic, f"reading-{reading}".encode())
    return capture, topic


def test_set_status_ignores_a_status_that_is_not_a_mapping(tmp_path):
    capture = RawMessageCapture(tmp_path)
    capture.set_status("dev", "not a dict", "tibber-pulse-x/publish", b"{}")  # type: ignore[arg-type]
    for _ in range(MIN_DATA_MESSAGES):
        capture.record("dev", "tibber-pulse-x/publish", b"reading")
    assert not list(tmp_path.glob("*.jsonl"))


def test_buffer_before_a_status_keeps_only_the_newest_messages(tmp_path):
    capture = RawMessageCapture(tmp_path)
    for index in range(MAX_CAPTURE_MESSAGES + 5):
        capture.record("dev", "tibber-pulse-x/publish", f"r{index}".encode(), is_status=True)
    assert len(capture._messages["dev"]) == MAX_CAPTURE_MESSAGES


def test_a_failing_write_does_not_save_the_capture(tmp_path, monkeypatch):
    capture = RawMessageCapture(tmp_path)

    def broken(path, messages):
        raise OSError("disk full")

    monkeypatch.setattr(capture, "_append", broken)
    topic = "tibber-pulse-x/publish"
    status = b'{"status":{"ID":"pulse-1","hwmodel":"Pulse P1"}}'
    capture.record("dev", topic, status, is_status=True)
    capture.set_status("dev", {"hwmodel": "Pulse P1"}, topic, status)
    for _ in range(MIN_DATA_MESSAGES):
        capture.record("dev", topic, b"reading")
    assert "dev" not in capture._saved_paths


def test_a_failing_append_after_saving_is_logged_and_ignored(tmp_path, monkeypatch):
    capture, topic = _saved_capture(tmp_path)

    def broken(path, messages):
        raise OSError("disk full")

    monkeypatch.setattr(capture, "_append", broken)
    capture.record("dev", topic, b"one more")
    assert capture._saved_message_counts["dev"] == MIN_DATA_MESSAGES + 1


def test_no_more_messages_are_appended_after_the_cap(tmp_path):
    capture, topic = _saved_capture(tmp_path)
    capture._saved_message_counts["dev"] = MAX_CAPTURE_MESSAGES
    before = [path.read_text(encoding="utf-8") for path in tmp_path.glob("*.jsonl")]
    capture.record("dev", topic, b"too late")
    assert before == [path.read_text(encoding="utf-8") for path in tmp_path.glob("*.jsonl")]


def test_json_without_a_status_is_kept_but_flagged_as_opaque(tmp_path):
    payload, redacted, opaque = RawMessageCapture._sanitize_payload(b'{"a":1}', "test-1")
    assert (payload, redacted, opaque) == (b'{"a":1}', False, True)


def test_json_with_other_fields_next_to_the_status_redacts_them():
    payload, redacted, opaque = RawMessageCapture._sanitize_payload(
        b'{"status":{"ID":"real","hwmodel":"Pulse P1","ssid":"home"},"other":1,"serial":"abc"}',
        "test-1",
    )
    assert json.loads(payload) == {
        "status": {"ID": "test-1", "hwmodel": "Pulse P1", "ssid": "[redacted]"},
        "other": "[redacted]",
        "serial": "[redacted]",
    }
    assert redacted and not opaque


def test_a_status_that_is_not_an_object_is_redacted():
    sanitized = RawMessageCapture._sanitize_json({"status": 5, "other": 1}, synthetic_id="t")
    assert sanitized == {"status": "[redacted]", "other": "[redacted]"}


def test_a_failing_saved_callback_does_not_stop_the_capture(tmp_path):
    def broken(device_key, path):
        raise RuntimeError("callback failed")

    capture = RawMessageCapture(tmp_path, on_capture_saved=broken)
    topic = "tibber-pulse-x/publish"
    capture.record("dev", topic, b'{"status":{"hwmodel":"Pulse P1"}}', is_status=True)
    capture.set_status("dev", {"hwmodel": "Pulse P1"}, topic, b"{}")
    for _ in range(MIN_DATA_MESSAGES):
        capture.record("dev", topic, b"reading")
    assert "dev" in capture._saved_paths


def test_saving_trims_a_buffer_longer_than_the_cap(tmp_path):
    capture = RawMessageCapture(tmp_path)
    topic = "tibber-pulse-x/publish"
    capture.set_status("dev", {"hwmodel": "Pulse P1"}, topic, b'{"status":{"hwmodel":"Pulse P1"}}')
    capture._messages["dev"] = [{"payload": str(i)} for i in range(MAX_CAPTURE_MESSAGES + 10)]
    capture._data_message_counts["dev"] = MIN_DATA_MESSAGES
    capture._status_messages["dev"] = {"payload": "status"}
    capture._save_if_ready("dev")
    lines = next(tmp_path.glob("*.jsonl")).read_text(encoding="utf-8").splitlines()
    assert len(lines) == MAX_CAPTURE_MESSAGES
    assert json.loads(lines[-1]) == {"payload": "status"}


def test_appending_nothing_creates_no_file(tmp_path):
    RawMessageCapture._append(tmp_path / "none.jsonl", [])
    assert not (tmp_path / "none.jsonl").exists()


def test_sanitizing_lists_and_scalars_redacts_values_but_keeps_safe_keys():
    sanitize = RawMessageCapture._sanitize_json
    assert sanitize([1, "a"], synthetic_id="t") == ["[redacted]", "[redacted]"]
    assert sanitize(5, "unknown", synthetic_id="t") == "[redacted]"
    assert sanitize(5, "Hw", synthetic_id="t") == 5
    assert sanitize("real", "ID", synthetic_id="t") == "t"
