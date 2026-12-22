"""Tests for the repair flows that are not about Tibber Cloud forwarding."""
from __future__ import annotations

import os
import time
from types import SimpleNamespace

import pytest
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError

from custom_components.tibber_pulse_mqtt import repairs
from custom_components.tibber_pulse_mqtt.const import CAPTURE_RETENTION_DAYS, DOMAIN, RAW_CAPTURE_DIR
from custom_components.tibber_pulse_mqtt.repairs import (
    CapturedMeterRepairFlow,
    CloudCertificateRepairFlow,
    CloudSetupRepairFlow,
    OldCaptureCleanupRepairFlow,
)
from tests.cloud_helpers import PULSE_ID, run
from tests.test_cloud_repairs import CERT_ISSUE, ENTRY_ID, RepairHub, env, make_flow  # noqa: F401


def capture_directory(tmp_path):
    directory = tmp_path / RAW_CAPTURE_DIR
    directory.mkdir(parents=True)
    return directory


# ------------------------------ old raw captures ------------------------------


def test_the_cleanup_flow_starts_with_a_menu_and_asks_for_confirmation(tmp_path, env):
    flow = make_flow(OldCaptureCleanupRepairFlow, tmp_path, env, None, data={}, issue_id="old_raw_captures")
    assert run(flow.async_step_init({"issue": "data"}))["type"] == FlowResultType.MENU
    form = run(flow.async_step_confirm())
    assert form["type"] == FlowResultType.FORM and form["step_id"] == "confirm"


def test_the_cleanup_flow_deletes_only_old_captures(tmp_path, env):
    directory = capture_directory(tmp_path)
    old, recent, other = directory / "old.jsonl", directory / "recent.jsonl", directory / "keep.txt"
    for path in (old, recent, other):
        path.write_text("{}", encoding="utf-8")
    age = time.time() - (CAPTURE_RETENTION_DAYS + 1) * 86400
    os.utime(old, (age, age))
    os.utime(other, (age, age))
    env.issues.async_create_issue(None, DOMAIN, "old_raw_captures")
    flow = make_flow(OldCaptureCleanupRepairFlow, tmp_path, env, None, data={}, issue_id="old_raw_captures")

    result = run(flow.async_step_confirm({}))

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"] == {"deleted_files": 1}
    assert not old.exists() and recent.exists() and other.exists()
    assert env.issues.ids == []


def test_the_cleanup_flow_copes_with_a_missing_folder_and_unremovable_files(tmp_path, env, monkeypatch):
    flow = make_flow(OldCaptureCleanupRepairFlow, tmp_path, env, None, data={}, issue_id="old_raw_captures")
    assert flow._delete_old_captures() == 0

    directory = capture_directory(tmp_path)
    stuck = directory / "stuck.jsonl"
    stuck.write_text("{}", encoding="utf-8")
    age = time.time() - (CAPTURE_RETENTION_DAYS + 1) * 86400
    os.utime(stuck, (age, age))

    def locked(self, *args, **kwargs):
        raise OSError("in use")

    monkeypatch.setattr("pathlib.Path.unlink", locked)
    assert flow._delete_old_captures() == 0
    assert stuck.exists()


# ------------------------------ captured meters -------------------------------


class Manager:
    def __init__(self) -> None:
        self.resolved: list = []

    async def async_resolve_captured_meter(self, issue_id, device_key, capture_path) -> None:
        self.resolved.append((issue_id, device_key, capture_path))


def meter_flow(tmp_path, env, hub, data, with_entry=True):
    return make_flow(
        CapturedMeterRepairFlow, tmp_path, env, hub, data=data, issue_id="unsupported_meter_x", with_entry=with_entry
    )


def test_the_meter_flow_shows_a_form_before_it_acts(tmp_path, env):
    flow = meter_flow(tmp_path, env, None, {"entry_id": ENTRY_ID})
    result = run(flow.async_step_init({"issue": "data"}))
    assert result["type"] == FlowResultType.FORM and result["step_id"] == "confirm"


def test_a_meter_issue_without_a_hub_entry_is_just_closed(tmp_path, env):
    env.issues.async_create_issue(None, DOMAIN, "unsupported_meter_x")
    flow = meter_flow(tmp_path, env, None, {})
    assert run(flow.async_step_confirm({}))["type"] == FlowResultType.CREATE_ENTRY
    assert env.issues.ids == []


def test_a_meter_issue_is_resolved_through_the_capture_manager(tmp_path, env):
    manager = Manager()
    hub = SimpleNamespace(dispatcher=SimpleNamespace(capture_manager=manager))
    flow = meter_flow(tmp_path, env, hub, {"entry_id": ENTRY_ID, "device_key": "dev", "capture_path": "c.jsonl"})
    assert run(flow.async_step_confirm({}))["type"] == FlowResultType.CREATE_ENTRY
    assert manager.resolved == [("unsupported_meter_x", "dev", "c.jsonl")]


def test_a_meter_issue_of_an_unloaded_entry_cannot_be_resolved(tmp_path, env):
    flow = meter_flow(tmp_path, env, None, {"entry_id": ENTRY_ID})
    with pytest.raises(HomeAssistantError) as raised:
        run(flow.async_step_confirm({}))
    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "integration_not_loaded"


# ------------------------- forwarding flows, rare paths -----------------------


def test_the_certificate_flow_reports_settings_that_cannot_be_used(tmp_path, env, monkeypatch):
    async def broken(*args, **kwargs):
        raise ValueError("bad settings")

    monkeypatch.setattr(repairs, "async_replace_credentials", broken)
    subentry = SimpleNamespace(subentry_id="sub1", unique_id=PULSE_ID, title="Pulse", data={"pulse_id": PULSE_ID})
    flow = make_flow(CloudCertificateRepairFlow, tmp_path, env, RepairHub(), subentries=[subentry])

    result = run(flow.async_step_credentials({"certificate": "c", "private_key": "k"}))

    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_settings"}


def test_the_setup_flow_aborts_its_credentials_step_when_the_hub_is_not_running(tmp_path, env):
    flow = make_flow(
        CloudSetupRepairFlow,
        tmp_path,
        env,
        None,
        data={"entry_id": ENTRY_ID, "pulse_id": PULSE_ID, "topic": "tibber-pulse-x/publish"},
        issue_id=f"cloud_pulse_discovered_{PULSE_ID}",
    )
    result = run(flow.async_step_credentials())
    assert result["type"] == FlowResultType.ABORT and result["reason"] == "entry_not_loaded"
