"""Tests for the manager that decides when raw captures are made and reported."""
from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from custom_components.tibber_pulse_mqtt import raw_capture_manager as module
from custom_components.tibber_pulse_mqtt.const import (
    CAPTURE_RETENTION_DAYS,
    CAPTURE_WARNING_FILES,
    CONF_SAVE_RAW_DATA,
    DOMAIN,
    RAW_CAPTURE_DIR,
)
from custom_components.tibber_pulse_mqtt.raw_capture_manager import (
    MIN_DECODE_SAMPLES,
    RawCaptureManager,
)
from tests.cloud_helpers import FakeHass, FakeIssues, run

DEVICE = "device-1"


class ManagerHass(FakeHass):
    def __init__(self, config_dir: Path) -> None:
        super().__init__(config_dir)
        self.scheduled: list = []
        self.jobs: list = []
        self.updated: list = []
        self.config_entries = SimpleNamespace(
            async_update_entry=lambda entry, options: self.updated.append(options)
        )

    @property
    def loop(self):
        return SimpleNamespace(call_soon_threadsafe=lambda func, *args: self.scheduled.append((func, args)))

    def add_job(self, func, *args) -> None:
        self.jobs.append((func, args))


@pytest.fixture
def issues(monkeypatch) -> FakeIssues:
    fake = FakeIssues()
    monkeypatch.setattr(module, "ir", fake)
    monkeypatch.setattr(module, "get_url", lambda hass: "http://ha.local:8123")
    return fake


def make_manager(tmp_path, options=None, devices=None):
    hass = ManagerHass(tmp_path)
    entry = SimpleNamespace(entry_id="entry1", data={}, options=options or {})
    return RawCaptureManager(hass, entry, devices if devices is not None else {}), hass, entry


def old_capture(tmp_path, name="old.jsonl", size=10) -> Path:
    directory = tmp_path / RAW_CAPTURE_DIR
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_bytes(b"x" * size)
    age = time.time() - (CAPTURE_RETENTION_DAYS + 1) * 86400
    os.utime(path, (age, age))
    return path


# ------------------------------- starting up ----------------------------------


def test_capturing_is_off_until_asked_for_or_needed(tmp_path):
    manager, _hass, _entry = make_manager(tmp_path)
    assert manager.capture() is None
    assert manager.should_capture(DEVICE) is False


def test_the_user_setting_captures_every_device_from_the_start(tmp_path):
    manager, _hass, _entry = make_manager(tmp_path, options={CONF_SAVE_RAW_DATA: True})
    assert manager.capture() is not None
    assert manager.should_capture(DEVICE) is True


def test_initializing_reads_the_version_and_checks_old_captures(tmp_path, issues, monkeypatch):
    async def integration(hass, domain):
        return SimpleNamespace(version="1.2.3")

    monkeypatch.setattr(module, "async_get_integration", integration)
    manager, _hass, _entry = make_manager(tmp_path)
    run(manager.async_initialize())
    assert manager._integration_version == "1.2.3"


def test_an_integration_without_a_version_is_reported_as_unknown(tmp_path, issues, monkeypatch):
    async def integration(hass, domain):
        return SimpleNamespace(version=None)

    monkeypatch.setattr(module, "async_get_integration", integration)
    manager, _hass, _entry = make_manager(tmp_path)
    run(manager.async_initialize())
    assert manager._integration_version == "Unknown"


# ---------------------------- unsupported meters ------------------------------


def feed(manager, ok, failed):
    for _ in range(ok):
        manager.record_decode_result(DEVICE, True)
    for _ in range(failed):
        manager.record_decode_result(DEVICE, False)


def test_a_device_that_mostly_fails_gets_an_automatic_capture(tmp_path):
    manager, hass, _entry = make_manager(tmp_path)
    feed(manager, ok=0, failed=MIN_DECODE_SAMPLES)
    assert [func for func, _args in hass.scheduled] == [manager._register_automatic_capture]

    manager._register_automatic_capture(DEVICE)
    manager._register_automatic_capture(DEVICE)
    assert manager.should_capture(DEVICE) and manager.capture() is not None


def test_a_device_that_mostly_works_is_left_alone(tmp_path):
    manager, hass, _entry = make_manager(tmp_path)
    feed(manager, ok=MIN_DECODE_SAMPLES, failed=2)
    assert hass.scheduled == []


def test_too_few_samples_do_not_start_a_capture(tmp_path):
    manager, hass, _entry = make_manager(tmp_path)
    feed(manager, ok=0, failed=MIN_DECODE_SAMPLES - 1)
    assert hass.scheduled == []


def test_a_resolved_device_is_not_captured_again(tmp_path):
    manager, hass, _entry = make_manager(tmp_path)
    manager._resolved_devices.add(DEVICE)
    feed(manager, ok=0, failed=MIN_DECODE_SAMPLES)
    assert hass.scheduled == []


# ------------------------------- reporting ------------------------------------


def test_a_saved_capture_is_reported_from_the_event_loop(tmp_path):
    manager, hass, _entry = make_manager(tmp_path)
    manager._on_capture_saved(DEVICE, Path("c.jsonl"))
    assert hass.jobs == [(manager._async_report_capture, (DEVICE, Path("c.jsonl")))]


def issue_url(issues, issue_id):
    placeholders = issues.issues[(DOMAIN, issue_id)]["translation_placeholders"]
    return placeholders, parse_qs(urlparse(placeholders["issue_url"]).query)


def test_a_working_meter_gets_a_capture_notice(tmp_path, issues):
    devices = {DEVICE: {"status": {"hwmodel": "Pulse P1", "Build": "1.0.8"}}}
    manager, _hass, _entry = make_manager(tmp_path, devices=devices)
    manager._integration_version = "0.7.0"

    run(manager._async_report_capture(DEVICE, Path("P1-abc.jsonl")))

    issue_id = "raw_capture_saved_P1-abc"
    placeholders, query = issue_url(issues, issue_id)
    assert placeholders["download_url"].endswith("/P1-abc.jsonl")
    assert query["title"] == ["Raw capture: Pulse P1 - Working Ok"]
    assert "1.0.8" in query["body"][0] and "0.7.0" in query["body"][0]
    assert issues.issues[(DOMAIN, issue_id)]["data"]["entry_id"] == "entry1"


def test_an_unsupported_meter_gets_its_own_notice(tmp_path, issues):
    manager, _hass, _entry = make_manager(tmp_path)
    manager._automatic_capture_devices.add(DEVICE)

    run(manager._async_report_capture(DEVICE, Path("unknown-abc.jsonl")))

    placeholders, query = issue_url(issues, "unsupported_meter_unknown-abc")
    assert query["title"] == [f"Raw capture: {DEVICE} - Unsupported meter"]
    assert "provide the firmware version" in query["body"][0]
    assert ("tibber_pulse_mqtt", "raw_capture_saved_unknown-abc") not in issues.issues


def test_the_same_capture_is_reported_once(tmp_path, issues):
    manager, _hass, _entry = make_manager(tmp_path)
    run(manager._async_report_capture(DEVICE, Path("c.jsonl")))
    issues.issues.clear()
    run(manager._async_report_capture(DEVICE, Path("c.jsonl")))
    assert issues.issues == {}


# ------------------------------- resolving ------------------------------------


def test_resolving_a_meter_deletes_the_capture_and_stops_capturing(tmp_path, issues):
    path = old_capture(tmp_path)
    manager, _hass, _entry = make_manager(tmp_path)
    manager._register_automatic_capture(DEVICE)
    issues.async_create_issue(None, DOMAIN, "unsupported_meter_old")

    run(manager.async_resolve_captured_meter("unsupported_meter_old", DEVICE, str(path)))

    assert not path.exists()
    assert manager.capture() is None and not manager.should_capture(DEVICE)
    assert DEVICE in manager._resolved_devices
    assert issues.ids == []


def test_resolving_turns_off_the_save_setting_it_may_have_started(tmp_path, issues):
    manager, hass, entry = make_manager(tmp_path, options={CONF_SAVE_RAW_DATA: True, "other": 1})
    run(manager.async_resolve_captured_meter("issue", DEVICE, ""))
    assert hass.updated == [{CONF_SAVE_RAW_DATA: False, "other": 1}]


def test_resolving_keeps_capturing_for_other_devices(tmp_path, issues):
    manager, hass, _entry = make_manager(tmp_path)
    manager._register_automatic_capture("other-device")
    manager._register_automatic_capture(DEVICE)
    run(manager.async_resolve_captured_meter("issue", DEVICE, ""))
    assert manager.capture() is not None and manager.should_capture("other-device")


def test_a_capture_that_cannot_be_deleted_is_logged_and_resolving_goes_on(tmp_path, issues, caplog):
    manager, _hass, _entry = make_manager(tmp_path)

    def locked(path):
        raise OSError("in use")

    manager._delete_capture_file = locked
    run(manager.async_resolve_captured_meter("issue", DEVICE, str(tmp_path / "c.jsonl")))
    assert "Unable to delete capture" in caplog.text
    assert DEVICE in manager._resolved_devices


# ----------------------------- old captures -----------------------------------


def test_no_old_captures_means_no_repair(tmp_path, issues):
    manager, _hass, _entry = make_manager(tmp_path)
    issues.async_create_issue(None, DOMAIN, "old_raw_captures")
    run(manager.async_check_old_captures())
    assert issues.ids == []


def test_a_few_small_old_captures_do_not_need_a_repair(tmp_path, issues):
    old_capture(tmp_path)
    manager, _hass, _entry = make_manager(tmp_path)
    run(manager.async_check_old_captures())
    assert issues.ids == []


def test_many_old_captures_raise_a_repair(tmp_path, issues):
    for index in range(CAPTURE_WARNING_FILES):
        old_capture(tmp_path, f"old{index}.jsonl")
    (tmp_path / RAW_CAPTURE_DIR / "recent.jsonl").write_text("{}", encoding="utf-8")
    manager, _hass, _entry = make_manager(tmp_path)

    run(manager.async_check_old_captures())

    issue = issues.issues[(DOMAIN, "old_raw_captures")]
    assert issue["translation_placeholders"]["count"] == str(CAPTURE_WARNING_FILES)
    assert issue["translation_placeholders"]["days"] == str(CAPTURE_RETENTION_DAYS)


def test_analyzing_a_missing_folder_finds_nothing(tmp_path):
    manager, _hass, _entry = make_manager(tmp_path)
    assert manager._analyze_capture_files() == (0, 0.0, [])
