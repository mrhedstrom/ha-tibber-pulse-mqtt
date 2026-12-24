"""Tests for the Pulse settings subentry flow: the topic a Pulse listens on."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from homeassistant.data_entry_flow import FlowResultType

from custom_components.tibber_pulse_mqtt.cloud_forwarder import receive_topic_for
from custom_components.tibber_pulse_mqtt.config_flow import PulseSettingsSubentryFlow
from custom_components.tibber_pulse_mqtt.const import (
    CONF_PULSE_ID,
    CONF_PULSE_RECEIVE_TOPIC,
    SUBENTRY_TYPE_CLOUD_FORWARDING,
    SUBENTRY_TYPE_PULSE_SETTINGS,
    StatusReply,
)
from tests.cloud_helpers import PULSE_ID, TOPIC, FakeHass, raise_if_subentry_exists, run

ENTRY_ID = "entry1"
RECEIVE = receive_topic_for(TOPIC)
OTHER_PULSE = "112233445566"
PULSES = {
    PULSE_ID: {"topic": TOPIC, "status": {"hwmodel": "P1"}},
    OTHER_PULSE: {"topic": "pulse/data", "status": {"hwmodel": "HAN"}},
}


class FakeHub:
    """Answers status requests with ``answer``; records every request."""

    def __init__(self, pulses=PULSES, answer=StatusReply.ANSWERED):
        self.dispatcher = SimpleNamespace(discovered_pulses=pulses)
        self.answer = answer
        self.requests: list[tuple[str, str]] = []

    async def async_request_status(self, pulse_id, topic):
        self.requests.append((pulse_id, topic))
        return self.answer


def subentry(pulse_id=PULSE_ID, topic="pulse/listens/here"):
    return SimpleNamespace(
        subentry_id=f"sub-{pulse_id}",
        subentry_type=SUBENTRY_TYPE_PULSE_SETTINGS,
        unique_id=f"{pulse_id}_settings",
        data={CONF_PULSE_ID: pulse_id, CONF_PULSE_RECEIVE_TOPIC: topic},
    )


def make_flow(hub, subentries=(), reconfigure=None):
    subentries = list(subentries)
    entry = SimpleNamespace(
        entry_id=ENTRY_ID,
        subentries={s.subentry_id: s for s in subentries},
        get_subentries_of_type=lambda kind: [s for s in subentries if s.subentry_type == kind],
    )
    if hub is not None:
        entry.runtime_data = hub
    updates: list[dict] = []
    hass = FakeHass()
    hass.config_entries = SimpleNamespace(
        async_get_known_entry=lambda entry_id: entry,
        async_update_subentry=lambda entry, sub, *, title, data: updates.append(
            {"title": title, "data": dict(data)}
        )
        or True,
    )
    flow = PulseSettingsSubentryFlow()
    flow.hass = hass
    flow.handler = (ENTRY_ID, SUBENTRY_TYPE_PULSE_SETTINGS)
    flow.flow_id = "flow1"
    flow.context = (
        {"source": "reconfigure", "subentry_id": reconfigure.subentry_id}
        if reconfigure
        else {"source": "user"}
    )
    flow.updates = updates
    return flow


def topic_default(result):
    (key,) = result["data_schema"].schema
    default = key.default
    return default() if callable(default) else None


# ------------------------------- choose a Pulse -------------------------------


def test_the_flow_needs_the_running_integration():
    result = run(make_flow(None).async_step_user())
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"


def test_pulses_that_already_have_settings_are_not_offered():
    flow = make_flow(FakeHub(), [subentry(PULSE_ID), subentry(OTHER_PULSE)])
    result = run(flow.async_step_user())
    assert result["reason"] == "no_pulse_available"


def test_every_discovered_pulse_is_offered_whatever_its_topic():
    result = run(make_flow(FakeHub()).async_step_user())
    assert result["type"] is FlowResultType.FORM
    options = result["data_schema"].schema[CONF_PULSE_ID].config["options"]
    assert [option["value"] for option in options] == [PULSE_ID, OTHER_PULSE]
    assert options[0]["label"] == f"P1 ({PULSE_ID})"


def test_the_topic_form_suggests_the_receive_topic_of_the_publish_topic():
    result = run(make_flow(FakeHub()).async_step_user({CONF_PULSE_ID: PULSE_ID}))
    assert result["step_id"] == "topic"
    assert result["description_placeholders"] == {"pulse": PULSE_ID}
    assert topic_default(result) == RECEIVE


def test_without_a_publish_topic_there_is_no_suggestion():
    result = run(make_flow(FakeHub()).async_step_user({CONF_PULSE_ID: OTHER_PULSE}))
    assert topic_default(result) is None


# ----------------------------------- saving -----------------------------------


def _flow_at_topic(hub):
    flow = make_flow(hub)
    run(flow.async_step_user({CONF_PULSE_ID: PULSE_ID}))
    return flow


def test_a_topic_the_pulse_answers_on_is_saved():
    hub = FakeHub()
    flow = _flow_at_topic(hub)
    result = run(flow.async_step_topic({CONF_PULSE_RECEIVE_TOPIC: " pulse/listens/here "}))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"Pulse {PULSE_ID}"
    assert result["unique_id"] == f"{PULSE_ID}_settings"
    assert result["data"] == {CONF_PULSE_ID: PULSE_ID, CONF_PULSE_RECEIVE_TOPIC: "pulse/listens/here"}
    assert hub.requests == [(PULSE_ID, "pulse/listens/here")]


def test_a_pulse_with_cloud_forwarding_can_get_settings():
    """Home Assistant refuses a unique_id that a subentry of any type already has."""
    forwarding = SimpleNamespace(
        subentry_id="forwarding1",
        subentry_type=SUBENTRY_TYPE_CLOUD_FORWARDING,
        unique_id=PULSE_ID,
        data={CONF_PULSE_ID: PULSE_ID},
    )
    flow = make_flow(FakeHub(), [forwarding])
    run(flow.async_step_user({CONF_PULSE_ID: PULSE_ID}))
    result = run(flow.async_step_topic({CONF_PULSE_RECEIVE_TOPIC: RECEIVE}))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    raise_if_subentry_exists([forwarding], result["unique_id"])


def test_the_default_topic_is_tested_too():
    hub = FakeHub()
    run(_flow_at_topic(hub).async_step_topic({CONF_PULSE_RECEIVE_TOPIC: RECEIVE}))
    assert hub.requests == [(PULSE_ID, RECEIVE)]


@pytest.mark.parametrize("topic", ["", "pulse/+/receive", "pulse/#", "/pulse", TOPIC])
def test_an_unusable_topic_is_refused_without_a_test(topic):
    hub = FakeHub()
    result = run(_flow_at_topic(hub).async_step_topic({CONF_PULSE_RECEIVE_TOPIC: topic}))
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_PULSE_RECEIVE_TOPIC: "invalid_topic"}
    assert hub.requests == []


def test_a_pulse_that_lacks_the_command_proves_the_topic_and_it_is_saved():
    hub = FakeHub(answer=StatusReply.UNKNOWN_COMMAND)
    result = run(_flow_at_topic(hub).async_step_topic({CONF_PULSE_RECEIVE_TOPIC: "pulse/sub"}))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_PULSE_RECEIVE_TOPIC] == "pulse/sub"


def test_no_answer_offers_to_save_anyway_or_go_back():
    flow = _flow_at_topic(FakeHub(answer=StatusReply.NO_ANSWER))
    result = run(flow.async_step_topic({CONF_PULSE_RECEIVE_TOPIC: "pulse/sub"}))
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "no_answer"
    assert result["menu_options"] == ["save_anyway", "back"]
    assert result["description_placeholders"] == {"pulse": PULSE_ID, "topic": "pulse/sub"}


def test_saving_anyway_stores_the_topic_that_did_not_answer():
    flow = _flow_at_topic(FakeHub(answer=StatusReply.NO_ANSWER))
    run(flow.async_step_topic({CONF_PULSE_RECEIVE_TOPIC: "pulse/sub"}))
    result = run(flow.async_step_save_anyway())
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_PULSE_RECEIVE_TOPIC] == "pulse/sub"


def test_going_back_shows_the_form_with_the_tested_topic():
    hub = FakeHub(answer=StatusReply.NO_ANSWER)
    flow = _flow_at_topic(hub)
    run(flow.async_step_topic({CONF_PULSE_RECEIVE_TOPIC: "pulse/sub"}))
    result = run(flow.async_step_back())
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "topic"
    assert topic_default(result) == "pulse/sub"

    hub.answer = StatusReply.ANSWERED
    result = run(flow.async_step_topic({CONF_PULSE_RECEIVE_TOPIC: "pulse/receive"}))
    assert result["data"][CONF_PULSE_RECEIVE_TOPIC] == "pulse/receive"
    assert hub.requests == [(PULSE_ID, "pulse/sub"), (PULSE_ID, "pulse/receive")]


def test_an_integration_that_stopped_meanwhile_aborts_the_save():
    flow = _flow_at_topic(FakeHub())
    del flow.hass.config_entries.async_get_known_entry(ENTRY_ID).runtime_data
    result = run(flow.async_step_topic({CONF_PULSE_RECEIVE_TOPIC: "pulse/sub"}))
    assert result["reason"] == "entry_not_loaded"


# -------------------------------- reconfigure ---------------------------------


def test_reconfigure_shows_the_stored_topic():
    existing = subentry()
    result = run(make_flow(FakeHub(), [existing], reconfigure=existing).async_step_reconfigure())
    assert result["step_id"] == "reconfigure"
    assert topic_default(result) == "pulse/listens/here"


def test_reconfigure_tests_and_updates_the_topic():
    existing = subentry()
    hub = FakeHub()
    flow = make_flow(hub, [existing], reconfigure=existing)
    result = run(flow.async_step_reconfigure({CONF_PULSE_RECEIVE_TOPIC: "pulse/new"}))
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert flow.updates == [
        {"title": f"Pulse {PULSE_ID}", "data": {CONF_PULSE_ID: PULSE_ID, CONF_PULSE_RECEIVE_TOPIC: "pulse/new"}}
    ]
    assert hub.requests == [(PULSE_ID, "pulse/new")]


def test_an_unchanged_topic_is_tested_again_on_reconfigure():
    existing = subentry()
    hub = FakeHub()
    run(make_flow(hub, [existing], reconfigure=existing).async_step_reconfigure(
        {CONF_PULSE_RECEIVE_TOPIC: "pulse/listens/here"}
    ))
    assert hub.requests == [(PULSE_ID, "pulse/listens/here")]


def test_reconfigure_can_save_a_topic_that_did_not_answer():
    existing = subentry()
    flow = make_flow(FakeHub(answer=StatusReply.NO_ANSWER), [existing], reconfigure=existing)
    result = run(flow.async_step_reconfigure({CONF_PULSE_RECEIVE_TOPIC: "pulse/new"}))
    assert result["step_id"] == "no_answer"
    result = run(flow.async_step_save_anyway())
    assert result["reason"] == "reconfigure_successful"
    assert flow.updates[0]["data"][CONF_PULSE_RECEIVE_TOPIC] == "pulse/new"


def test_going_back_during_reconfigure_returns_to_the_reconfigure_form():
    existing = subentry()
    flow = make_flow(FakeHub(answer=StatusReply.NO_ANSWER), [existing], reconfigure=existing)
    run(flow.async_step_reconfigure({CONF_PULSE_RECEIVE_TOPIC: "pulse/new"}))
    result = run(flow.async_step_back())
    assert result["step_id"] == "reconfigure"
    assert topic_default(result) == "pulse/new"


def test_reconfigure_refuses_the_publish_topic_of_a_known_pulse():
    existing = subentry()
    flow = make_flow(FakeHub(), [existing], reconfigure=existing)
    result = run(flow.async_step_reconfigure({CONF_PULSE_RECEIVE_TOPIC: TOPIC}))
    assert result["errors"] == {CONF_PULSE_RECEIVE_TOPIC: "invalid_topic"}


def test_reconfigure_needs_the_running_integration():
    existing = subentry()
    result = run(make_flow(None, [existing], reconfigure=existing).async_step_reconfigure())
    assert result["reason"] == "entry_not_loaded"
