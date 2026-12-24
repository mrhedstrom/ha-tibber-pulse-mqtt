"""Tests for the Repairs flow that sets the topic of a Pulse that does not answer."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
import voluptuous as vol
from homeassistant.data_entry_flow import FlowResultType

from custom_components.tibber_pulse_mqtt.const import (
    DOMAIN,
    SUBENTRY_TYPE_PULSE_SETTINGS,
    StatusReply,
)
from custom_components.tibber_pulse_mqtt.repairs import PulseTopicRepairFlow, async_create_fix_flow
from tests.cloud_helpers import PULSE_ID, TOPIC, raise_if_subentry_exists, run
from tests.test_cloud_repairs import (  # noqa: F401 - env is a fixture
    ENTRY_ID,
    RepairHub,
    apply_manager_context,
    env,
    make_flow,
    raise_issue,
)

ISSUE = f"pulse_no_answer_{PULSE_ID}"
DATA = {"entry_id": ENTRY_ID, "pulse_id": PULSE_ID, "topic": TOPIC}
RECEIVE = TOPIC.replace("/publish", "/receive")


class TopicHub(RepairHub):
    """A hub whose Pulse answers a status request with ``answer``."""

    def __init__(self, answer: StatusReply = StatusReply.ANSWERED) -> None:
        super().__init__()
        self.answer = answer
        self.requests: list[tuple[str, str]] = []

    async def async_request_status(self, pulse_id, topic):
        self.requests.append((pulse_id, topic))
        return self.answer


def topic_flow(tmp_path, env, hub=None, subentries=(), data=None, **kwargs):
    return make_flow(
        PulseTopicRepairFlow,
        tmp_path,
        env,
        TopicHub() if hub is None else hub,
        subentries,
        data=data or DATA,
        issue_id=ISSUE,
        **kwargs,
    )


def pulse_settings(pulse_id=PULSE_ID):
    return SimpleNamespace(
        subentry_id="settings1",
        subentry_type=SUBENTRY_TYPE_PULSE_SETTINGS,
        unique_id=f"{pulse_id}_settings",
        data={"pulse_id": pulse_id, "mqtt_topic_sub": "pulse/listens/here"},
    )


def test_the_issue_routes_to_the_topic_flow():
    flow = run(async_create_fix_flow(None, ISSUE, DATA))
    assert type(flow) is PulseTopicRepairFlow
    apply_manager_context(flow, ISSUE)
    assert flow.issue_id == ISSUE


def test_home_assistant_starting_the_flow_shows_set_topic_or_ignore(tmp_path, env):
    """HA calls async_step_init with the issue data, which must not be read as form input."""
    raise_issue(env, ISSUE)
    hub = TopicHub()
    flow = topic_flow(tmp_path, env, hub)

    result = run(flow.async_step_init(DATA))

    assert result["type"] == FlowResultType.MENU and result["step_id"] == "init"
    assert list(result["menu_options"]) == ["topic", "ignore"]
    assert result["description_placeholders"]["device"] == PULSE_ID
    assert hub.requests == [] and flow.added_subentries == []


def test_the_topic_form_suggests_the_derived_topic(tmp_path, env):
    raise_issue(env, ISSUE)
    result = run(topic_flow(tmp_path, env).async_step_topic())

    assert result["type"] == FlowResultType.FORM and result["step_id"] == "topic"
    (field,) = result["data_schema"].schema
    assert str(field) == "mqtt_topic_sub" and field.default() == RECEIVE
    assert result["description_placeholders"] == {"pulse": PULSE_ID}


def test_a_topic_that_cannot_be_derived_is_not_suggested(tmp_path, env):
    raise_issue(env, ISSUE)
    flow = topic_flow(tmp_path, env, data={**DATA, "topic": "home/pulse"})
    (field,) = run(flow.async_step_topic())["data_schema"].schema
    assert field.default is vol.UNDEFINED


@pytest.mark.parametrize("answer", [StatusReply.ANSWERED, StatusReply.UNKNOWN_COMMAND])
def test_a_confirmed_topic_is_saved_as_pulse_settings(tmp_path, env, answer):
    raise_issue(env, ISSUE)
    hub = TopicHub(answer)
    flow = topic_flow(tmp_path, env, hub)

    result = run(flow.async_step_topic({"mqtt_topic_sub": " pulse/listens/here "}))

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert hub.requests == [(PULSE_ID, "pulse/listens/here")]
    (subentry,) = flow.added_subentries
    assert subentry.subentry_type == SUBENTRY_TYPE_PULSE_SETTINGS
    assert subentry.unique_id == f"{PULSE_ID}_settings"
    raise_if_subentry_exists([SimpleNamespace(subentry_id="f1", unique_id=PULSE_ID)], subentry.unique_id)
    assert subentry.title == f"Pulse {PULSE_ID}"
    assert dict(subentry.data) == {"pulse_id": PULSE_ID, "mqtt_topic_sub": "pulse/listens/here"}
    assert env.issues.ids == []


def test_no_answer_offers_save_anyway_or_back(tmp_path, env):
    raise_issue(env, ISSUE)
    flow = topic_flow(tmp_path, env, TopicHub(StatusReply.NO_ANSWER))

    result = run(flow.async_step_topic({"mqtt_topic_sub": "pulse/listens/here"}))
    assert result["type"] == FlowResultType.MENU and result["step_id"] == "no_answer"
    assert list(result["menu_options"]) == ["save_anyway", "back"]
    assert result["description_placeholders"] == {"pulse": PULSE_ID, "topic": "pulse/listens/here"}
    assert flow.added_subentries == [] and env.issues.ids == [ISSUE]

    back = run(flow.async_step_back())
    assert back["type"] == FlowResultType.FORM and back["step_id"] == "topic"
    (field,) = back["data_schema"].schema
    assert field.default() == "pulse/listens/here"

    saved = run(flow.async_step_save_anyway())
    assert saved["type"] == FlowResultType.CREATE_ENTRY
    assert dict(flow.added_subentries[0].data)["mqtt_topic_sub"] == "pulse/listens/here"
    assert env.issues.ids == []


@pytest.mark.parametrize("topic", ["", "pulse/+/receive", "pulse/#", TOPIC])
def test_an_invalid_topic_is_explained_and_not_tested(tmp_path, env, topic):
    raise_issue(env, ISSUE)
    hub = TopicHub()
    result = run(topic_flow(tmp_path, env, hub).async_step_topic({"mqtt_topic_sub": topic}))
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"mqtt_topic_sub": "invalid_topic"}
    assert hub.requests == []


def test_ignoring_keeps_the_notice_dismissed(tmp_path, env):
    raise_issue(env, ISSUE)
    flow = topic_flow(tmp_path, env)

    result = run(flow.async_step_ignore())

    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "issue_ignored")
    assert (DOMAIN, ISSUE) in env.issues.ignored
    raise_issue(env, ISSUE)  # the next start reports it again
    assert (DOMAIN, ISSUE) in env.issues.ignored
    menu = run(flow.async_step_init(DATA))
    assert list(menu["menu_options"]) == ["topic", "unignore"]


def test_a_pulse_that_got_settings_in_the_meantime_closes_the_notice(tmp_path, env):
    raise_issue(env, ISSUE)
    flow = topic_flow(tmp_path, env, subentries=[pulse_settings()])
    for step in (flow.async_step_init, flow.async_step_topic):
        result = run(step())
        assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "already_configured")
    assert env.issues.ids == []


def test_the_flow_aborts_when_the_integration_is_not_running(tmp_path, env):
    raise_issue(env, ISSUE)
    flow = make_flow(PulseTopicRepairFlow, tmp_path, env, None, data=DATA, issue_id=ISSUE)
    for step in (flow.async_step_init, flow.async_step_topic):
        result = run(step())
        assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "entry_not_loaded")
    assert env.issues.ids == [ISSUE]


def test_the_notice_closes_itself_when_its_hub_is_gone(tmp_path, env):
    raise_issue(env, ISSUE)
    flow = topic_flow(tmp_path, env, with_entry=False)
    result = run(flow.async_step_init(DATA))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert env.issues.ids == []

