"""Tests for asking a Pulse for its STATUS on the topic it listens on, and for what the hub
does with the messages published on such topics."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from types import SimpleNamespace

import pytest

from custom_components.tibber_pulse_mqtt import cloud_issues, coordinator
from custom_components.tibber_pulse_mqtt.cloud_forwarder import receive_topic_for
from custom_components.tibber_pulse_mqtt.const import (
    CONF_LOCAL_TOPIC,
    CONF_PULSE_ID,
    CONF_PULSE_RECEIVE_TOPIC,
    SUBENTRY_TYPE_CLOUD_FORWARDING,
    SUBENTRY_TYPE_PULSE_SETTINGS,
    StatusReply,
)
from custom_components.tibber_pulse_mqtt.util.status import status_get
from tests.cloud_helpers import PULSE_ID, TOPIC, FakeHass, FakeIssues, run, settle
from tests.test_raw_fixtures import (
    RAW_FIXTURES,
    _is_status_record,
    _load_fixture_records,
    _order_fixture_records,
)
from tests.test_dispatcher import make_dispatcher

RECEIVE = receive_topic_for(TOPIC)
HUB_LOGGER = coordinator.__name__
REAL_REQUEST_PAUSE = coordinator.STATUS_REQUEST_PAUSE
NO_ANSWER_ISSUE = ("tibber_pulse_mqtt", f"pulse_no_answer_{PULSE_ID}")


@pytest.fixture(autouse=True)
def issues(monkeypatch):
    """Keep the hub away from Home Assistant's issue registry."""
    registry = FakeIssues()
    monkeypatch.setattr(cloud_issues, "ir", registry)
    return registry


@pytest.fixture(autouse=True)
def no_request_pause(monkeypatch):
    """Do not wait between the two status requests."""
    monkeypatch.setattr(coordinator, "STATUS_REQUEST_PAUSE", 0)


# ------------------------------ dispatcher hooks ------------------------------


def _replay(dispatcher, records):
    for record in records:
        topic = record["topic"]
        device_key = topic.split("tibber-pulse-", 1)[-1].split("/", 1)[0]
        dispatcher._process_payload_sync(device_key, topic, base64.b64decode(record["payload"]))


@pytest.mark.parametrize("status_first", [True, False])
@pytest.mark.parametrize("raw_file", RAW_FIXTURES, ids=lambda path: path.name)
def test_every_status_of_a_capture_is_reported_with_the_pulse_id(raw_file, status_first, tmp_path):
    dispatcher, _manager = make_dispatcher(tmp_path)
    reported: list[str] = []
    topics: set[str] = set()

    def on_status(pulse_id, topic):
        reported.append(pulse_id)
        topics.add(topic)

    dispatcher.on_status = on_status
    records = _order_fixture_records(_load_fixture_records(raw_file), status_first)

    _replay(dispatcher, records)

    statuses = sum(_is_status_record(record) for record in records)
    assert len(reported) == statuses
    assert set(reported) == set(dispatcher.discovered_pulses)
    assert topics == {info["topic"] for info in dispatcher.discovered_pulses.values()}


def _debug_record(topic: str, text: str) -> dict:
    return {"topic": topic, "payload": base64.b64encode(text.encode()).decode()}


@pytest.mark.parametrize("raw_file", RAW_FIXTURES, ids=lambda path: path.name)
def test_pulse_texts_carry_the_pulse_id_once_the_pulse_is_known(raw_file, tmp_path):
    dispatcher, _manager = make_dispatcher(tmp_path)
    texts: list[tuple] = []
    dispatcher.on_pulse_text = lambda *args: texts.append(args)
    records = _order_fixture_records(_load_fixture_records(raw_file), status_first=False)
    topic = records[0]["topic"]

    _replay(dispatcher, [_debug_record(topic, "Debug: before STATUS")] + records)
    _replay(dispatcher, [_debug_record(topic, "Debug: Unknown command 'status'")])

    (pulse_id,) = dispatcher.discovered_pulses
    assert texts == [
        (None, topic, "Debug: before STATUS"),
        (pulse_id, topic, "Debug: Unknown command 'status'"),
    ]
    assert dispatcher.pulse_for_topic(topic) == pulse_id
    assert dispatcher.pulse_for_topic("unknown/topic") is None


@pytest.mark.parametrize("raw_file", RAW_FIXTURES, ids=lambda path: path.name)
def test_a_status_is_stored_before_it_is_reported(raw_file, tmp_path):
    """An entity that reads the STATUS when it is told about it must get the new one."""
    dispatcher, _manager = make_dispatcher(tmp_path)
    uptimes: list = []
    dispatcher.on_status = lambda pulse_id, topic: uptimes.append(
        status_get(dispatcher.discovered_pulses[pulse_id]["status"], "Uptime")
    )
    records = _load_fixture_records(raw_file)
    _replay(dispatcher, records)

    sent = [
        json.loads(base64.b64decode(record["payload"]))["status"]
        for record in records
        if _is_status_record(record)
    ]
    assert uptimes == [status_get(status, "Uptime") for status in sent]


def test_a_failing_status_or_text_listener_is_logged_and_ignored(tmp_path, caplog):
    dispatcher, _manager = make_dispatcher(tmp_path)

    def broken(*_args):
        raise RuntimeError("listener")

    dispatcher.on_status = broken
    dispatcher.on_pulse_text = broken
    records = _load_fixture_records(RAW_FIXTURES[0])
    topic = records[0]["topic"]
    _replay(dispatcher, records + [_debug_record(topic, "Debug: Rebooting")])
    assert "Pulse STATUS listener failed" in caplog.text
    assert "Pulse text listener failed" in caplog.text
    assert dispatcher.discovered_pulses


# ------------------------------------ hub -------------------------------------


class FakeBridge:
    """Records what the hub publishes; ``answer`` is called after every publish."""

    def __init__(self, answer=None, fail: Exception | None = None) -> None:
        self.published: list[tuple[str, bytes, bool]] = []
        self.answer = answer
        self.fail = fail

    async def async_publish(self, topic, payload, *, qos=1, retain=False):
        if self.fail is not None:
            raise self.fail
        self.published.append((topic, payload, retain))
        if self.answer is not None:
            asyncio.get_running_loop().call_soon(self.answer, len(self.published))


def make_hub(subentries=(), bridge=None, probe=False):
    """A hub with a fake broker. Unless ``probe`` is set, messages and STATUS do not
    start the detection of the receive topic, which has its own tests below."""
    hub = coordinator.TibberLocalHub.__new__(coordinator.TibberLocalHub)
    hub.hass = FakeHass()
    hub.entry = SimpleNamespace(
        entry_id="e1",
        get_subentries_of_type=lambda kind: [s for s in subentries if s.subentry_type == kind],
    )
    hub._ha_mqtt = bridge
    hub._ext_mqtt = None
    hub._forwarders = {}
    hub._status_waiters = {}
    hub._receive_topics = set()
    hub._seen_topics = set()
    hub._probes = {}
    hub._probe_tasks = set()
    hub._receive_replies = {}
    hub._pulse_listeners = []
    hub._command_waiters = {}
    hub._batching_pauses = {}
    hub._paused_until = {}
    hub._compression_pending = {}
    hub._status_refreshes = set()
    hub._reporters = {}
    hub._cloud_disabled = set()
    hub._batching_off_since = {}
    hub.broker_connected = True
    hub.sensor_manager = None
    hub.dispatcher = SimpleNamespace(messages=[], pulses={}, discovered_pulses={})
    hub.dispatcher.on_mqtt_message = lambda topic, payload: hub.dispatcher.messages.append(topic)
    hub.dispatcher.pulse_for_topic = lambda topic: next(
        (pulse for pulse, known in hub.dispatcher.pulses.items() if known == topic), None
    )
    if not probe:
        hub._start_probe = lambda pulse_id, topic: None
    return hub


def settings(pulse_id=PULSE_ID, topic="pulse/listens/here"):
    return SimpleNamespace(
        subentry_type=SUBENTRY_TYPE_PULSE_SETTINGS,
        data={CONF_PULSE_ID: pulse_id, CONF_PULSE_RECEIVE_TOPIC: topic},
    )


def forwarding(pulse_id=PULSE_ID):
    return SimpleNamespace(
        subentry_type=SUBENTRY_TYPE_CLOUD_FORWARDING,
        data={CONF_PULSE_ID: pulse_id, CONF_LOCAL_TOPIC: TOPIC},
    )


def test_both_status_requests_answered_confirm_the_topic(caplog):
    caplog.set_level(logging.DEBUG, logger=HUB_LOGGER)

    async def scenario():
        hub = make_hub()
        hub._ha_mqtt = FakeBridge(answer=lambda _n: hub._on_pulse_status(PULSE_ID, TOPIC))
        assert await hub.async_request_status(PULSE_ID, RECEIVE) is StatusReply.ANSWERED
        return hub

    hub = run(scenario())
    assert hub._ha_mqtt.published == [(RECEIVE, b"status", False)] * 2
    assert hub._status_waiters == {}
    assert "answered status request 2" in caplog.text


def test_a_pulse_that_never_answers_is_not_confirmed(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG, logger=HUB_LOGGER)
    monkeypatch.setattr(coordinator, "STATUS_REPLY_TIMEOUT", 0.01)

    async def scenario():
        hub = make_hub(bridge=FakeBridge())
        assert await hub.async_request_status(PULSE_ID, RECEIVE) is StatusReply.NO_ANSWER
        return hub

    hub = run(scenario())
    assert len(hub._ha_mqtt.published) == 1
    assert hub._status_waiters == {}
    assert "did not answer status request 1" in caplog.text
    assert not [record for record in caplog.records if record.levelno > logging.DEBUG]


def test_one_answer_is_not_enough(monkeypatch):
    monkeypatch.setattr(coordinator, "STATUS_REPLY_TIMEOUT", 0.01)

    async def scenario():
        hub = make_hub()
        hub._ha_mqtt = FakeBridge(
            answer=lambda count: hub._on_pulse_status(PULSE_ID, TOPIC) if count == 1 else None
        )
        return await hub.async_request_status(PULSE_ID, RECEIVE), hub

    confirmed, hub = run(scenario())
    assert confirmed is StatusReply.NO_ANSWER
    assert len(hub._ha_mqtt.published) == 2


def test_the_second_request_waits_since_a_pulse_drops_one_sent_right_after_its_answer(monkeypatch):
    """A Pulse P1 answered the first request but not one sent right after that answer."""
    monkeypatch.setattr(coordinator, "STATUS_REPLY_TIMEOUT", 0.2)
    monkeypatch.setattr(coordinator, "STATUS_REQUEST_PAUSE", 0.1)

    async def scenario():
        hub = make_hub()
        loop = asyncio.get_running_loop()
        answered_at: list[float] = []

        def answer(_count):
            if answered_at and loop.time() - answered_at[-1] < 0.05:
                return  # too soon after the last answer
            answered_at.append(loop.time())
            hub._on_pulse_status(PULSE_ID, TOPIC)

        hub._ha_mqtt = FakeBridge(answer=answer)
        return await hub.async_request_status(PULSE_ID, RECEIVE), hub

    reply, hub = run(scenario())
    assert reply is StatusReply.ANSWERED
    assert len(hub._ha_mqtt.published) == 2


def test_the_periodic_status_cannot_confirm_a_topic():
    """Both answers must fit well within the 120 seconds between two periodic STATUS."""
    longest = (
        coordinator.STATUS_REQUESTS * coordinator.STATUS_REPLY_TIMEOUT
        + (coordinator.STATUS_REQUESTS - 1) * REAL_REQUEST_PAUSE
    )
    assert REAL_REQUEST_PAUSE > 0
    assert longest < 60


def test_a_pulse_without_the_status_command_confirms_the_topic_at_once(caplog):
    caplog.set_level(logging.DEBUG, logger=HUB_LOGGER)

    async def scenario():
        hub = make_hub()
        hub._ha_mqtt = FakeBridge(
            answer=lambda _n: hub._on_pulse_text(PULSE_ID, TOPIC, "Debug: Unknown command 'status'")
        )
        # The timeout is not waited for, so this returns long before five seconds
        return await asyncio.wait_for(hub.async_request_status(PULSE_ID, RECEIVE), 1), hub

    confirmed, hub = run(scenario())
    assert confirmed is StatusReply.UNKNOWN_COMMAND
    assert len(hub._ha_mqtt.published) == 1
    assert "listens on" in caplog.text and "does not know the status command" in caplog.text


def test_other_pulse_texts_and_other_pulses_do_not_answer(monkeypatch):
    monkeypatch.setattr(coordinator, "STATUS_REPLY_TIMEOUT", 0.01)

    async def scenario():
        hub = make_hub()

        def answer(_count):
            hub._on_pulse_text(PULSE_ID, TOPIC, "Debug: Rebooting")
            hub._on_pulse_status("another-pulse", "other/publish")

        hub._ha_mqtt = FakeBridge(answer=answer)
        return await hub.async_request_status(PULSE_ID, RECEIVE)

    assert run(scenario()) is StatusReply.NO_ANSWER


@pytest.mark.parametrize("fail", [ConnectionError("down"), RuntimeError("unexpected")])
def test_a_failed_publish_only_means_no_answer(fail, caplog):
    caplog.set_level(logging.DEBUG, logger=HUB_LOGGER)

    async def scenario():
        hub = make_hub(bridge=FakeBridge(fail=fail))
        return await hub.async_request_status(PULSE_ID, RECEIVE), hub

    confirmed, hub = run(scenario())
    assert confirmed is StatusReply.NO_ANSWER
    assert hub._status_waiters == {}
    assert "Could not ask Pulse" in caplog.text
    assert not [record for record in caplog.records if record.levelno > logging.DEBUG]


def test_without_a_broker_connection_nothing_is_confirmed():
    async def scenario():
        return await make_hub(bridge=None).async_request_status(PULSE_ID, RECEIVE)

    assert run(scenario()) is StatusReply.NO_ANSWER


def test_the_external_broker_is_used_when_home_assistant_mqtt_is_not():
    async def scenario():
        hub = make_hub()
        hub._ext_mqtt = FakeBridge(answer=lambda _n: hub._on_pulse_status(PULSE_ID, TOPIC))
        return await hub.async_request_status(PULSE_ID, RECEIVE), hub

    confirmed, hub = run(scenario())
    assert confirmed is StatusReply.ANSWERED
    assert hub._ext_mqtt.published == [(RECEIVE, b"status", False)] * 2


def test_two_requests_for_the_same_pulse_are_both_answered():
    async def scenario():
        hub = make_hub()
        hub._ha_mqtt = FakeBridge(answer=lambda _n: hub._on_pulse_status(PULSE_ID, TOPIC))
        return await asyncio.gather(
            hub.async_request_status(PULSE_ID, RECEIVE),
            hub.async_request_status(PULSE_ID, "pulse/listens/here"),
        )

    assert run(scenario()) == [StatusReply.ANSWERED, StatusReply.ANSWERED]


# --------------------------------- echo filter --------------------------------


def test_messages_on_a_requested_topic_never_reach_the_dispatcher(monkeypatch):
    monkeypatch.setattr(coordinator, "STATUS_REPLY_TIMEOUT", 0.01)
    hub = make_hub(bridge=FakeBridge())
    run(hub.async_request_status(PULSE_ID, RECEIVE))

    hub._on_mqtt_message(RECEIVE, b"status")
    hub._on_mqtt_message(TOPIC, b"meter data")

    assert hub.dispatcher.messages == [TOPIC]


def test_the_receive_topic_of_a_forwarder_never_reaches_the_dispatcher(monkeypatch):
    class Forwarder:
        def __init__(self, hass, config, publish_local, on_state):
            self.config = config
            self.forwarded = []

        async def async_start(self):
            return None

        async def async_stop(self):
            return None

        def forward_upstream(self, topic, payload):
            self.forwarded.append(topic)

    monkeypatch.setattr(coordinator, "CloudForwarder", Forwarder)
    hub = make_hub(subentries=[forwarding(), settings()])
    forwarder = run(hub.async_add_forwarder(hub.forwarding_config(forwarding())))

    hub._on_mqtt_message("pulse/listens/here", b"batching_disable 900")
    hub._on_mqtt_message(TOPIC, b"meter data")

    assert forwarder.config.local_receive_topic == "pulse/listens/here"
    assert forwarder.forwarded == ["pulse/listens/here", TOPIC]
    assert hub.dispatcher.messages == [TOPIC]


def test_starting_the_hub_registers_the_topics_from_the_pulse_settings(monkeypatch, issues):
    issues.async_create_issue(None, *NO_ANSWER_ISSUE, data={})
    hub = make_hub(subentries=[settings(), settings("other", topic="")])
    hub.cfg = {"broker_mode": "homeassistant"}
    hub.hass.bus = SimpleNamespace(async_listen=lambda *args: lambda: None)

    class Bridge(FakeBridge):
        def __init__(self, hass):
            super().__init__()

        async def async_subscribe(self, topic, callback):
            return None

    async def noop(*_args):
        return None

    monkeypatch.setattr(coordinator, "HAMQTTBridge", Bridge)
    monkeypatch.setattr(coordinator.ha_mqtt, "async_subscribe_connection_status", lambda *a: None)
    hub.dispatcher.async_start = noop
    hub._async_start_cloud_forwarders = noop
    hub.entry.async_on_unload = lambda callback: None
    run(hub.async_start())

    assert hub._receive_topics == {"pulse/listens/here"}
    assert NO_ANSWER_ISSUE not in issues.issues  # the user has set the topic
    assert hub.dispatcher.on_status == hub._on_pulse_status
    assert hub.dispatcher.on_pulse_text == hub._on_pulse_text


# ------------------------------- pulse settings -------------------------------


def test_the_receive_topic_comes_from_the_settings_of_that_pulse():
    hub = make_hub(subentries=[settings("other", "other/listens"), settings()])
    assert hub.pulse_receive_topic(PULSE_ID) == "pulse/listens/here"
    assert hub.pulse_receive_topic("unknown") is None


def test_forwarding_without_pulse_settings_uses_the_derived_topic():
    hub = make_hub(subentries=[forwarding()])
    config = hub.forwarding_config(forwarding())
    assert config.local_receive_topic == RECEIVE


# ------------------------- detecting the receive topic ------------------------

UNKNOWN = "Debug: Unknown command 'status'"


def answering_hub(answer: str | None, subentries=(), pulse_topic: str = TOPIC):
    """A hub whose Pulse sends its STATUS on ``pulse_topic`` and answers a status
    request with STATUS ("status"), "Unknown command" ("unknown") or not at all (None).

    The Pulse ID is unknown until its first STATUS, as in a real start.
    """
    hub = make_hub(subentries=subentries, probe=True)

    def status():
        hub.dispatcher.pulses[PULSE_ID] = pulse_topic
        hub._on_pulse_status(PULSE_ID, pulse_topic)

    def reply(_count):
        if answer == "status":
            status()
        elif answer == "unknown":
            hub._on_pulse_text(hub.dispatcher.pulse_for_topic(pulse_topic), pulse_topic, UNKNOWN)

    hub._ha_mqtt = FakeBridge(answer=reply)
    hub.send_status = status
    return hub


async def finish_probes(hub) -> None:
    while hub._probe_tasks:
        await asyncio.gather(*hub._probe_tasks)
        # gather does not yield when every task is done, and the hub drops them in a callback
        await asyncio.sleep(0)
    await settle()


@pytest.fixture
def short_timeout(monkeypatch):
    monkeypatch.setattr(coordinator, "STATUS_REPLY_TIMEOUT", 0.01)


@pytest.mark.parametrize("status_first", [True, False])
def test_a_pulse_that_answers_on_the_derived_topic_needs_nothing(status_first, issues):
    async def scenario():
        hub = answering_hub("status")
        if status_first:
            hub.send_status()
        hub._on_mqtt_message(TOPIC, b"meter data")
        hub._on_mqtt_message(TOPIC, b"meter data")
        await finish_probes(hub)
        hub.send_status()  # a later STATUS does not ask again
        await finish_probes(hub)
        return hub

    hub = run(scenario())
    assert hub._ha_mqtt.published == [(RECEIVE, b"status", False)] * 2
    assert hub.receive_topic_reply(PULSE_ID) is StatusReply.ANSWERED
    assert RECEIVE in hub._receive_topics
    assert NO_ANSWER_ISSUE not in issues.issues


@pytest.mark.parametrize("status_first", [True, False])
def test_an_unknown_command_answer_confirms_the_topic(status_first, issues):
    async def scenario():
        hub = answering_hub("unknown")
        if status_first:
            hub.send_status()
        hub._on_mqtt_message(TOPIC, b"meter data")
        await finish_probes(hub)
        hub.send_status()
        await finish_probes(hub)
        return hub

    hub = run(scenario())
    assert hub._ha_mqtt.published == [(RECEIVE, b"status", False)]
    assert hub.receive_topic_reply(PULSE_ID) is StatusReply.UNKNOWN_COMMAND
    assert NO_ANSWER_ISSUE not in issues.issues


@pytest.mark.parametrize("status_first", [True, False])
def test_a_pulse_that_does_not_answer_is_offered_to_set_the_topic(
    status_first, issues, short_timeout, caplog
):
    caplog.set_level(logging.DEBUG, logger=HUB_LOGGER)

    async def scenario():
        hub = answering_hub(None)
        if status_first:
            hub.send_status()
        hub._on_mqtt_message(TOPIC, b"meter data")
        await finish_probes(hub)
        if not status_first:
            assert NO_ANSWER_ISSUE not in issues.issues  # the Pulse ID is not known yet
            hub.send_status()
            await finish_probes(hub)
        return hub

    hub = run(scenario())
    assert hub._ha_mqtt.published == [(RECEIVE, b"status", False)]
    assert hub.receive_topic_reply(PULSE_ID) is StatusReply.NO_ANSWER
    issue = issues.issues[NO_ANSWER_ISSUE]
    assert issue["config_entry_id"] == "e1"
    assert issue["is_fixable"] and issue["translation_key"] == "pulse_no_answer"
    assert issue["data"] == {"entry_id": "e1", "pulse_id": PULSE_ID, "topic": TOPIC}
    assert not [record for record in caplog.records if record.levelno > logging.DEBUG]


def test_an_ignored_notice_stays_ignored_after_a_restart(issues, short_timeout):
    async def start():
        hub = answering_hub(None)
        hub.send_status()
        await finish_probes(hub)

    run(start())
    issues.async_get(None).async_ignore(*NO_ANSWER_ISSUE, True)
    run(start())
    assert NO_ANSWER_ISSUE in issues.ignored


def test_messages_from_other_devices_are_never_asked(issues):
    """With a wide subscription such as "#" the hub sees other devices too."""

    async def scenario():
        hub = answering_hub("status")
        hub._on_mqtt_message("zigbee2mqtt/kitchen", b"{}")
        hub._on_mqtt_message("home/sensor/publish", b"21.5")
        await finish_probes(hub)
        return hub

    hub = run(scenario())
    assert hub._ha_mqtt.published == []
    assert hub._probe_tasks == set()


def test_a_pulse_on_another_topic_is_asked_after_its_first_status(issues, short_timeout):
    async def scenario():
        hub = answering_hub("status", pulse_topic="home/pulse/publish")
        hub._on_mqtt_message("home/pulse/publish", b"meter data")
        await finish_probes(hub)
        assert hub._ha_mqtt.published == []
        hub.send_status()
        await finish_probes(hub)
        return hub

    hub = run(scenario())
    assert hub._ha_mqtt.published == [("home/pulse/receive", b"status", False)] * 2
    assert NO_ANSWER_ISSUE not in issues.issues


def test_a_topic_without_publish_cannot_be_derived(issues):
    async def scenario():
        hub = answering_hub("status", pulse_topic="pulse")
        hub.send_status()
        await finish_probes(hub)
        return hub

    hub = run(scenario())
    assert hub._ha_mqtt.published == []
    assert hub.receive_topic_reply(PULSE_ID) is StatusReply.NO_ANSWER
    assert issues.issues[NO_ANSWER_ISSUE]["data"]["topic"] == "pulse"


def test_a_forwarded_pulse_is_asked_on_the_topic_of_its_settings(issues):
    local = SimpleNamespace(
        subentry_type=SUBENTRY_TYPE_CLOUD_FORWARDING,
        data={CONF_PULSE_ID: PULSE_ID, CONF_LOCAL_TOPIC: "home/pulse/publish"},
    )

    async def scenario():
        hub = answering_hub("status", subentries=[local, settings()], pulse_topic="home/pulse/publish")
        hub._on_mqtt_message("home/pulse/publish", b"meter data")  # known before STATUS
        await finish_probes(hub)
        return hub

    hub = run(scenario())
    assert hub._ha_mqtt.published == [("pulse/listens/here", b"status", False)] * 2
    assert hub.receive_topic_reply(PULSE_ID) is StatusReply.ANSWERED


def test_only_the_answer_on_the_topic_of_the_settings_counts(issues, short_timeout):
    """Before its first STATUS the hub cannot know a Pulse's settings, so it asks on
    the derived topic; once the Pulse is known it asks on the topic of its settings."""

    async def scenario():
        hub = make_hub(subentries=[settings()], probe=True)

        def reply(_count):
            if hub._ha_mqtt.published[-1][0] == RECEIVE:
                hub.dispatcher.pulses[PULSE_ID] = TOPIC
                hub._on_pulse_status(PULSE_ID, TOPIC)

        hub._ha_mqtt = FakeBridge(answer=reply)
        hub._on_mqtt_message(TOPIC, b"meter data")
        await finish_probes(hub)
        return hub

    hub = run(scenario())
    assert ("pulse/listens/here", b"status", False) in hub._ha_mqtt.published
    # The settings name the topic, so no notice even though nothing answered there
    assert hub.receive_topic_reply(PULSE_ID) is StatusReply.NO_ANSWER
    assert NO_ANSWER_ISSUE not in issues.issues


def test_forgetting_a_pulse_removes_its_notice(issues, short_timeout):
    async def scenario():
        hub = answering_hub(None)
        hub.dispatcher.forget_pulse = lambda pulse_id: None
        hub.sensor_manager = None
        hub.send_status()
        await finish_probes(hub)
        assert NO_ANSWER_ISSUE in issues.issues
        hub.async_forget_pulse(PULSE_ID)
        return hub

    hub = run(scenario())
    assert NO_ANSWER_ISSUE not in issues.issues
    assert hub.receive_topic_reply(PULSE_ID) is None


def test_stopping_the_hub_cancels_a_running_request(issues):
    async def scenario():
        hub = answering_hub(None)
        hub._unsub_ha_stop = hub._unsub_certificate_check = hub._unsub_broker_status = None

        async def stop():
            return None

        hub.dispatcher.async_stop = stop
        hub._ha_mqtt.async_stop = stop
        hub._on_mqtt_message(TOPIC, b"meter data")
        await settle()
        (task,) = hub._probe_tasks
        await hub.async_stop()
        await settle()
        return task

    task = run(scenario())
    assert task.cancelled()
    assert NO_ANSWER_ISSUE not in issues.issues


def test_a_request_without_pulse_id_or_publish_topic_asks_nothing():
    async def scenario():
        hub = make_hub(bridge=FakeBridge())
        return await hub.async_request_status(None, RECEIVE), hub

    reply, hub = run(scenario())
    assert reply is StatusReply.NO_ANSWER
    assert hub._ha_mqtt.published == []
