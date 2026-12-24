"""Tests for asking a Pulse for its STATUS on the topic it listens on, and for what the hub
does with the messages published on such topics."""
from __future__ import annotations

import asyncio
import base64
import logging
from types import SimpleNamespace

import pytest

from custom_components.tibber_pulse_mqtt import coordinator
from custom_components.tibber_pulse_mqtt.cloud_forwarder import receive_topic_for
from custom_components.tibber_pulse_mqtt.const import (
    CONF_LOCAL_TOPIC,
    CONF_PULSE_ID,
    CONF_PULSE_RECEIVE_TOPIC,
    SUBENTRY_TYPE_CLOUD_FORWARDING,
    SUBENTRY_TYPE_PULSE_SETTINGS,
    StatusReply,
)
from tests.cloud_helpers import PULSE_ID, TOPIC, FakeHass, run
from tests.test_raw_fixtures import (
    RAW_FIXTURES,
    _is_status_record,
    _load_fixture_records,
    _order_fixture_records,
)
from tests.test_dispatcher import make_dispatcher

RECEIVE = receive_topic_for(TOPIC)
HUB_LOGGER = coordinator.__name__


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
    dispatcher.on_status = reported.append
    records = _order_fixture_records(_load_fixture_records(raw_file), status_first)

    _replay(dispatcher, records)

    statuses = sum(_is_status_record(record) for record in records)
    assert len(reported) == statuses
    assert set(reported) == set(dispatcher.discovered_pulses)


def _debug_record(topic: str, text: str) -> dict:
    return {"topic": topic, "payload": base64.b64encode(text.encode()).decode()}


@pytest.mark.parametrize("raw_file", RAW_FIXTURES, ids=lambda path: path.name)
def test_pulse_texts_are_reported_once_the_pulse_is_known(raw_file, tmp_path):
    dispatcher, _manager = make_dispatcher(tmp_path)
    texts: list[tuple[str, str]] = []
    dispatcher.on_pulse_text = lambda pulse_id, text: texts.append((pulse_id, text))
    records = _order_fixture_records(_load_fixture_records(raw_file), status_first=False)
    topic = records[0]["topic"]

    _replay(dispatcher, [_debug_record(topic, "Debug: before STATUS")] + records)
    _replay(dispatcher, [_debug_record(topic, "Debug: Unknown command 'status'")])

    (pulse_id,) = dispatcher.discovered_pulses
    assert texts == [(pulse_id, "Debug: Unknown command 'status'")]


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


def make_hub(subentries=(), bridge=None):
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
    hub.dispatcher = SimpleNamespace(messages=[])
    hub.dispatcher.on_mqtt_message = lambda topic, payload: hub.dispatcher.messages.append(topic)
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
        hub._ha_mqtt = FakeBridge(answer=lambda _n: hub._on_pulse_status(PULSE_ID))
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
            answer=lambda count: hub._on_pulse_status(PULSE_ID) if count == 1 else None
        )
        return await hub.async_request_status(PULSE_ID, RECEIVE), hub

    confirmed, hub = run(scenario())
    assert confirmed is StatusReply.NO_ANSWER
    assert len(hub._ha_mqtt.published) == 2


def test_a_pulse_without_the_status_command_confirms_the_topic_at_once(caplog):
    caplog.set_level(logging.DEBUG, logger=HUB_LOGGER)

    async def scenario():
        hub = make_hub()
        hub._ha_mqtt = FakeBridge(
            answer=lambda _n: hub._on_pulse_text(PULSE_ID, "Debug: Unknown command 'status'")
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
            hub._on_pulse_text(PULSE_ID, "Debug: Rebooting")
            hub._on_pulse_status("another-pulse")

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
        hub._ext_mqtt = FakeBridge(answer=lambda _n: hub._on_pulse_status(PULSE_ID))
        return await hub.async_request_status(PULSE_ID, RECEIVE), hub

    confirmed, hub = run(scenario())
    assert confirmed is StatusReply.ANSWERED
    assert hub._ext_mqtt.published == [(RECEIVE, b"status", False)] * 2


def test_two_requests_for_the_same_pulse_are_both_answered():
    async def scenario():
        hub = make_hub()
        hub._ha_mqtt = FakeBridge(answer=lambda _n: hub._on_pulse_status(PULSE_ID))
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


def test_starting_the_hub_registers_the_topics_from_the_pulse_settings(monkeypatch):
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
