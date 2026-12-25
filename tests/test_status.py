import base64
import json

from custom_components.tibber_pulse_mqtt.raw_capture import MIN_DATA_MESSAGES, RawMessageCapture
from custom_components.tibber_pulse_mqtt.sensor import ALLOWED_STATUS_ATTRIBUTES
from custom_components.tibber_pulse_mqtt.util.status import filter_status, pulse_model, status_get, status_int


def test_status_get_ignores_key_case():
    assert status_get({"id": "abc"}, "ID") == "abc"
    assert status_get({"ID": "abc"}, "id") == "abc"
    assert status_get({"build": "1.2"}, "Build") == "1.2"


def test_status_get_prefers_earlier_names_and_skips_empty_values():
    assert status_get({"hwmodel": "", "hw": "F"}, "hwmodel", "Hw") == "F"
    assert status_get({"hwmodel": "P1", "Hw": "F"}, "hwmodel", "Hw") == "P1"
    assert status_get({}, "ID") is None
    assert status_get(None, "ID") is None


def test_status_int_tells_zero_from_a_missing_field():
    status = {"mdb": 0, "BDTL": "660", "bad": "[redacted]", "none": None}
    assert status_int(status, "mdb") == 0
    assert status_int(status, "bdtl") == 660
    assert [status_int(status, name) for name in ("bad", "none", "missing")] == [None] * 3
    assert status_int(None, "mdb") is None


def test_filter_status_keeps_canonical_attribute_names():
    status = {"id": "abc", "uptime": 5, "ssid": "x", "secret": "y"}
    assert filter_status(status, ALLOWED_STATUS_ATTRIBUTES) == {"ID": "abc", "Uptime": 5, "ssid": "x"}


def test_capture_keeps_firmware_and_product_but_redacts_the_rest(tmp_path):
    capture = RawMessageCapture(tmp_path)
    topic = "tibber-pulse-topic-device/publish"
    status = {"id": "pulse-1", "product": "TGD01", "esp_version": "171-abc", "ssid": "my-wifi"}
    payload = json.dumps({"status": status}).encode()
    capture.record("dev", topic, payload, is_status=True)
    capture.set_status("dev", status, topic, payload)
    for index in range(MIN_DATA_MESSAGES):
        capture.record("dev", topic, f"reading-{index}".encode())

    capture_file = next(tmp_path.glob("*.jsonl"))
    record = json.loads(capture_file.read_text(encoding="utf-8").splitlines()[0])
    saved = json.loads(base64.b64decode(record["payload"]))["status"]
    assert saved["product"] == "TGD01"
    assert saved["esp_version"] == "171-abc"
    assert saved["ssid"] == "[redacted]"
    assert saved["id"].startswith("test-")


def test_capture_file_is_named_after_product_when_there_is_no_hwmodel(tmp_path):
    capture = RawMessageCapture(tmp_path)
    topic = "tibber-pulse-topic-device/publish"
    status = {"id": "pulse-1", "product": "TGD01"}
    payload = json.dumps({"status": status}).encode()
    capture.record("dev", topic, payload, is_status=True)
    capture.set_status("dev", status, topic, payload)
    for index in range(MIN_DATA_MESSAGES):
        capture.record("dev", topic, f"reading-{index}".encode())

    assert len(list(tmp_path.glob("TGD01-*.jsonl"))) == 1


def test_status_helpers_accept_a_missing_status():
    assert status_get(None, "id") is None
    assert filter_status(None, ["ID"]) == {}


def test_status_get_returns_none_when_no_name_matches():
    assert status_get({"Build": "1"}, "id", "hwmodel") is None


def test_pulse_model_prefers_hwmodel_then_product_and_never_uses_the_hardware_revision():
    assert pulse_model({"hwmodel": "TLC01", "product": "TGD01", "Hw": "C"}) == "TLC01"
    assert pulse_model({"hwmodel": "", "product": "TGD01", "Hw": "C"}) == "TGD01"
    assert pulse_model({"HWMODEL": "TLC01"}) == "TLC01"
    assert pulse_model({"Hw": "F", "Build": "1.2.5"}) == "Pulse"
    assert pulse_model({}) == "Pulse"
    assert pulse_model(None) == "Pulse"
