"""Tests for the notice about batching that stays off while a Pulse is forwarded to Tibber Cloud."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError

from custom_components.tibber_pulse_mqtt import cloud_forwarder, cloud_issues, coordinator, repairs
from custom_components.tibber_pulse_mqtt.cloud_issues import BATCHING_OFF_NOTICE_TIME
from custom_components.tibber_pulse_mqtt.const import DOMAIN, BatchingMode
from custom_components.tibber_pulse_mqtt.repairs import CloudBatchingRepairFlow, async_create_fix_flow
from tests.cloud_helpers import (
    PULSE_ID,
    TOPIC,
    FakeClient,
    FakeIssues,
    FakeStore,
    run,
    settle,
)
from tests.test_cloud_forwarder import ENTRY_ID, make_hub, stored_forwarding
from tests.test_cloud_repairs import apply_manager_context

ISSUE = f"cloud_batching_off_{PULSE_ID}"
STORE = f"{DOMAIN}.{ENTRY_ID}.cloud_forwarding"
START = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
ON, OFF, PAUSED = {"mdb": 1, "bdtl": 0}, {"mdb": 0, "bdtl": 0}, {"mdb": 1, "bdtl": 660}
JUST_BEFORE = BATCHING_OFF_NOTICE_TIME - timedelta(seconds=1)


@pytest.fixture(autouse=True)
def env(monkeypatch):
    """Fake issue registry, storage, cloud client and clock (``env.now``)."""
    FakeStore.data = {}
    FakeClient.instances = []
    FakeClient.auto_event = None
    state = SimpleNamespace(issues=FakeIssues(), now=START)
    monkeypatch.setattr(cloud_forwarder.paho, "Client", FakeClient)
    monkeypatch.setattr(coordinator, "Store", FakeStore)
    monkeypatch.setattr(cloud_issues, "ir", state.issues)
    monkeypatch.setattr(repairs, "ir", state.issues)
    monkeypatch.setattr(coordinator.dt_util, "utcnow", lambda: state.now)
    monkeypatch.setattr(coordinator, "async_track_time_interval", lambda *args: (lambda: None))
    monkeypatch.setattr(coordinator, "COMMAND_ANSWER_TIMEOUT", 0.02)
    return state


async def start(tmp_path, forwarded=True):
    """A started hub, also used for a restart since the storage is kept."""
    hub = make_hub(tmp_path, [stored_forwarding(tmp_path)] if forwarded else [])
    hub._start_probe = lambda pulse_id, topic: None
    hub.hass.config_entries.async_get_entry = lambda entry_id: hub.entry
    await hub._async_start_cloud_forwarders()
    return hub


async def status(hub, env, fields, after=timedelta(0)):
    env.now += after
    hub.dispatcher.discovered_pulses = {PULSE_ID: {"topic": TOPIC, "status": dict(fields)}}
    hub._on_pulse_status(PULSE_ID, TOPIC)
    await settle()


def stored_since():
    return FakeStore.data.get(STORE, {}).get("batching_off_since")


# --------------------------------- the notice ---------------------------------


def test_the_notice_comes_when_batching_has_been_off_long_enough(tmp_path, env):
    async def scenario():
        hub = await start(tmp_path)
        await status(hub, env, OFF)
        await status(hub, env, OFF, JUST_BEFORE)
        assert ISSUE not in env.issues.ids
        await status(hub, env, OFF, timedelta(seconds=1))

    run(scenario())
    issue = env.issues.issues[(DOMAIN, ISSUE)]
    assert issue["severity"] == "warning" and issue["is_fixable"] and issue["is_persistent"]
    assert issue["translation_placeholders"] == {"device": PULSE_ID, "hours": "24"}


def test_a_lost_cloud_connection_does_not_start_the_time_over(tmp_path, env):
    async def scenario():
        hub = await start(tmp_path)
        FakeClient.instances[-1].simulate_connected()
        await status(hub, env, OFF)
        FakeClient.instances[-1].simulate_disconnected()
        await status(hub, env, OFF, BATCHING_OFF_NOTICE_TIME)

    run(scenario())
    assert ISSUE in env.issues.ids


@pytest.mark.parametrize("fields", [ON, PAUSED, {}], ids=["on", "paused", "not reported"])
def test_other_modes_remove_the_notice_and_start_the_time_over(tmp_path, env, fields):
    async def scenario():
        hub = await start(tmp_path)
        await status(hub, env, OFF)
        await status(hub, env, OFF, BATCHING_OFF_NOTICE_TIME)
        assert ISSUE in env.issues.ids
        await status(hub, env, fields)
        assert ISSUE not in env.issues.ids and stored_since() is None
        await status(hub, env, OFF, BATCHING_OFF_NOTICE_TIME)
        await status(hub, env, OFF, JUST_BEFORE)
        assert ISSUE not in env.issues.ids

    run(scenario())


def test_a_pulse_without_forwarding_gets_no_notice(tmp_path, env):
    async def scenario():
        hub = await start(tmp_path, forwarded=False)
        await status(hub, env, OFF)
        await status(hub, env, OFF, 2 * BATCHING_OFF_NOTICE_TIME)

    run(scenario())
    assert env.issues.ids == [] and FakeStore.data == {}


def test_switching_the_forwarding_off_removes_the_notice(tmp_path, env):
    async def scenario():
        hub = await start(tmp_path)
        await status(hub, env, OFF)
        await status(hub, env, OFF, BATCHING_OFF_NOTICE_TIME)
        await hub.async_set_cloud_enabled(PULSE_ID, False)
        await settle()
        assert ISSUE not in env.issues.ids
        assert FakeStore.data[STORE] == {"disabled": [PULSE_ID]}

        await status(hub, env, OFF, BATCHING_OFF_NOTICE_TIME)
        assert stored_since() is None

        await hub.async_set_cloud_enabled(PULSE_ID, True)
        await status(hub, env, OFF)
        await status(hub, env, OFF, JUST_BEFORE)
        assert ISSUE not in env.issues.ids

    run(scenario())


# ---------------------------------- restarts ----------------------------------


def test_the_time_continues_after_a_restart(tmp_path, env):
    async def scenario():
        await status(await start(tmp_path), env, OFF)
        assert stored_since() == {PULSE_ID: START.isoformat()}
        env.now += JUST_BEFORE
        hub = await start(tmp_path)
        assert ISSUE not in env.issues.ids
        await status(hub, env, OFF, timedelta(seconds=1))

    run(scenario())
    assert ISSUE in env.issues.ids


def test_an_ignored_notice_stays_ignored_after_a_restart(tmp_path, env):
    async def scenario():
        hub = await start(tmp_path)
        await status(hub, env, OFF)
        await status(hub, env, OFF, BATCHING_OFF_NOTICE_TIME)
        env.issues.async_get(None).async_ignore(DOMAIN, ISSUE, True)
        hub = await start(tmp_path)
        await status(hub, env, OFF, BATCHING_OFF_NOTICE_TIME)

    run(scenario())
    assert (DOMAIN, ISSUE) in env.issues.ignored


def test_an_ignored_notice_does_not_come_back(tmp_path, env):
    """Neither after batching nor after the forwarding has been turned off and on."""

    async def scenario():
        hub = await start(tmp_path)
        await status(hub, env, OFF)
        await status(hub, env, OFF, BATCHING_OFF_NOTICE_TIME)
        env.issues.async_get(None).async_ignore(DOMAIN, ISSUE, True)
        await status(hub, env, ON)
        await hub.async_set_cloud_enabled(PULSE_ID, False)
        await hub.async_set_cloud_enabled(PULSE_ID, True)
        await status(hub, env, OFF)
        await status(hub, env, OFF, BATCHING_OFF_NOTICE_TIME)
        assert (DOMAIN, ISSUE) in env.issues.ignored

        # Stop ignoring while batching is on: nothing to tell, so the notice goes away
        env.issues.async_get(None).async_ignore(DOMAIN, ISSUE, False)
        await status(hub, env, ON)
        assert ISSUE not in env.issues.ids

    run(scenario())


def test_the_time_is_only_saved_when_it_changes(tmp_path, env, monkeypatch):
    saves = []
    save = FakeStore.async_save

    async def counting_save(self, data):
        saves.append(data)
        await save(self, data)

    monkeypatch.setattr(FakeStore, "async_save", counting_save)

    async def scenario():
        hub = await start(tmp_path)
        for fields in (ON, OFF, OFF, OFF, ON, ON):
            await status(hub, env, fields, timedelta(minutes=2))

    run(scenario())
    assert len(saves) == 2


def test_the_time_of_a_removed_forwarding_or_an_invalid_time_is_dropped(tmp_path):
    FakeStore.data = {
        STORE: {"disabled": [], "batching_off_since": {"gone": START.isoformat(), PULSE_ID: "x"}}
    }
    run(start(tmp_path))
    assert FakeStore.data[STORE] == {"disabled": []}


# ---------------------------------- fix flow ----------------------------------


def make_flow(hub, env, entry=True):
    env.issues.async_create_issue(
        None, DOMAIN, ISSUE, translation_placeholders={"device": PULSE_ID, "hours": "24"}
    )
    data = {"entry_id": ENTRY_ID, "subentry_id": "sub1", "pulse_id": PULSE_ID}
    flow = run(async_create_fix_flow(None, ISSUE, data))
    assert type(flow) is CloudBatchingRepairFlow
    config_entry = SimpleNamespace(runtime_data=hub) if entry else None
    flow.hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_get_entry=lambda entry_id: config_entry)
    )
    flow.flow_id, flow.handler = "flow1", DOMAIN
    apply_manager_context(flow, ISSUE)
    return flow, data


class BatchingHub:
    def __init__(self, fails=0):
        self.fails, self.calls = fails, []

    async def async_set_batching(self, pulse_id, mode):
        self.calls.append((pulse_id, mode))
        if len(self.calls) <= self.fails:
            raise HomeAssistantError("no answer")


def test_the_flow_starts_with_a_menu_and_sends_nothing(env):
    hub = BatchingHub()
    flow, data = make_flow(hub, env)
    result = run(flow.async_step_init(data))
    assert result["type"] == FlowResultType.MENU
    assert result["menu_options"] == ["enable_batching", "ignore"]
    assert result["description_placeholders"] == {"device": PULSE_ID, "hours": "24"}
    assert hub.calls == []


def test_ignoring_leaves_batching_off(env):
    hub = BatchingHub()
    flow, _data = make_flow(hub, env)
    assert run(flow.async_step_ignore())["reason"] == "issue_ignored"
    assert (DOMAIN, ISSUE) in env.issues.ignored and hub.calls == []


def test_a_pulse_that_does_not_confirm_can_be_asked_again(env):
    hub = BatchingHub(fails=1)
    flow, _data = make_flow(hub, env)
    result = run(flow.async_step_enable_batching())
    assert result["type"] == FlowResultType.FORM and result["step_id"] == "enable_batching"
    assert result["errors"] == {"base": "batching_not_confirmed"}
    assert ISSUE in env.issues.ids

    assert run(flow.async_step_enable_batching({}))["type"] == FlowResultType.CREATE_ENTRY
    assert hub.calls == [(PULSE_ID, BatchingMode.ENABLED)] * 2
    assert ISSUE not in env.issues.ids


def test_the_flow_needs_the_integration(env):
    flow, _data = make_flow(None, env)
    assert run(flow.async_step_enable_batching())["reason"] == "entry_not_loaded"


@pytest.mark.parametrize("step", ["init", "enable_batching"])
def test_the_flow_closes_the_notice_of_a_removed_entry(env, step):
    flow, _data = make_flow(None, env, entry=False)
    assert run(getattr(flow, f"async_step_{step}")())["type"] == FlowResultType.CREATE_ENTRY
    assert ISSUE not in env.issues.ids


def test_the_flow_turns_batching_on_through_the_real_hub_without_the_list(tmp_path, env):
    """No entities exist here, as when the user has disabled them."""
    published = []

    async def scenario():
        hub = await start(tmp_path)

        class Bridge:
            async def async_publish(self, topic, payload):
                published.append((topic, payload))
                hub._on_pulse_text(PULSE_ID, TOPIC, "Debug: Meter data batching:1")

        hub._ha_mqtt = Bridge()
        await status(hub, env, OFF)
        await status(hub, env, OFF, BATCHING_OFF_NOTICE_TIME)
        return hub

    hub = run(scenario())
    flow, _data = make_flow(hub, env)
    assert run(flow.async_step_enable_batching())["type"] == FlowResultType.CREATE_ENTRY
    assert published == [(TOPIC.replace("/publish", "/receive"), b"mdb:1")]
    assert ISSUE not in env.issues.ids and hub._batching_off_since == {}
