"""Tests for the compression switch of a Pulse, run against the real hub and dispatcher."""
from __future__ import annotations

import asyncio
import json
import base64
from types import SimpleNamespace

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory

from custom_components.tibber_pulse_mqtt import cloud_issues, coordinator
from custom_components.tibber_pulse_mqtt import cloud_entity
from custom_components.tibber_pulse_mqtt import entity as entity_module
from custom_components.tibber_pulse_mqtt import switch as switch_platform
from custom_components.tibber_pulse_mqtt.const import DOMAIN, StatusReply
from tests.cloud_helpers import PULSE_ID, TOPIC, FakeIssues, run
from tests.test_dispatcher import make_dispatcher
from tests.test_pulse_commands import RECEIVE, FakeBridge, _replay, make_hub
from tests.test_raw_fixtures import RAW_FIXTURES, _is_status_record, _load_fixture_records

TIMEOUT = 0.05
ON, OFF = {"mdb": 1, "mdb_zlib": 1}, {"mdb": 1, "mdb_zlib": 0}


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    monkeypatch.setattr(cloud_issues, "ir", FakeIssues())
    registry = SimpleNamespace(async_get_entity_id=lambda *args: None)
    monkeypatch.setattr(entity_module.er, "async_get", lambda hass: registry)
    monkeypatch.setattr(cloud_entity.er, "async_entries_for_config_entry", lambda *args: [])
    monkeypatch.setattr(coordinator, "COMMAND_ANSWER_TIMEOUT", TIMEOUT)


class FakePulse:
    """Answers like the Pulse P1 in docs/pulse-commands.md, then restarts.

    ``send_status`` is its first STATUS after the restart. ``answer`` is the text it gives,
    or None for no answer. A Pulse that is not restarting answers ``status``.
    """

    def __init__(self, status=None, *, answer="Debug: Data compression:{value} (rebooting ...)",
                 reply=StatusReply.ANSWERED, dlms=False, sends_status=False, fail=None):
        self.status = dict(ON if status is None else status)
        self.answer, self.sends_status = answer, sends_status
        self.hub = make_hub(bridge=FakeBridge(answer=self._receive, fail=fail))
        self.hub._receive_replies[PULSE_ID] = reply
        self.hub.dispatcher.sends_dlms = lambda pulse_id: dlms
        self._store()

    def _store(self):
        self.hub.dispatcher.discovered_pulses = {PULSE_ID: {"topic": TOPIC, "status": dict(self.status)}}

    def send_status(self):
        self._store()
        self.hub._on_pulse_status(PULSE_ID, TOPIC)

    def _receive(self, count):
        command = self.commands[count - 1]
        if command == "status":
            if self.sends_status:
                self.send_status()
            return
        value = command.partition(":")[2]
        self.status["mdb_zlib"] = int(value)
        if self.answer is not None:
            self.hub._on_pulse_text(PULSE_ID, TOPIC, self.answer.format(value=value, command=command))

    @property
    def commands(self):
        return [payload.decode() for _topic, payload, _retain in self.hub._ha_mqtt.published]

    @property
    def switch(self):
        return switch_platform.TibberCompressionSwitch(self.hub, PULSE_ID)


def set_up(hub) -> list:
    added: list = []
    entry = SimpleNamespace(
        entry_id="e1", runtime_data=hub, async_on_unload=lambda _: None,
        get_subentries_of_type=lambda kind: [],
    )
    run(switch_platform.async_setup_entry(hub.hass, entry, added.extend))
    return added


def turn(pulse, on: bool) -> None:
    run(pulse.switch.async_turn_on() if on else pulse.switch.async_turn_off())


# ------------------------------- which Pulses ---------------------------------


@pytest.mark.parametrize(
    ("status", "reply", "dlms", "count"),
    [
        (ON, StatusReply.ANSWERED, False, 1),
        (OFF, StatusReply.ANSWERED, False, 1),
        (ON, StatusReply.UNKNOWN_COMMAND, False, 1),
        (ON, StatusReply.NO_ANSWER, False, 0),
        (ON, None, False, 0),
        ({"mdb": 1}, StatusReply.ANSWERED, False, 0),
        (ON, StatusReply.ANSWERED, True, 0),
        (ON, StatusReply.ANSWERED, None, 0),
    ],
)
def test_the_switch_needs_the_setting_and_obis_text(status, reply, dlms, count):
    added = set_up(FakePulse(status, reply=reply, dlms=dlms).hub)
    assert [entity.unique_id for entity in added] == [f"tibber_{PULSE_ID}_compression"] * count


def test_the_switch_appears_once_the_data_format_is_known():
    pulse = FakePulse(dlms=None)
    added = set_up(pulse.hub)
    assert added == []
    pulse.hub.dispatcher.sends_dlms = lambda pulse_id: False
    pulse.send_status()
    pulse.send_status()
    assert len(added) == 1


@pytest.mark.parametrize("raw_file", RAW_FIXTURES, ids=lambda path: path.name)
def test_only_a_pulse_han_sends_dlms(raw_file, tmp_path):
    dispatcher, _manager = make_dispatcher(tmp_path)
    records = _load_fixture_records(raw_file)
    _replay(dispatcher, [record for record in records if _is_status_record(record)][:1])
    (pulse_id,) = dispatcher.discovered_pulses
    assert dispatcher.sends_dlms(pulse_id) is None, "not known before the first data"

    _replay(dispatcher, records)
    assert dispatcher.sends_dlms(pulse_id) is raw_file.name.startswith(("HAN-", "F-"))
    assert dispatcher.sends_dlms("another-pulse") is None
    dispatcher.forget_pulse(pulse_id)
    assert dispatcher._dlms_by_topic == {}


@pytest.mark.parametrize(
    "raw_file", [path for path in RAW_FIXTURES if path.name.startswith(("HAN-", "F-"))], ids=lambda path: path.name
)
def test_a_pulse_han_gets_no_switch_even_if_it_reports_the_setting(raw_file, tmp_path):
    """No capture shows compressed data of a Pulse HAN, so it could not be read."""
    dispatcher, _manager = make_dispatcher(tmp_path)
    records = _load_fixture_records(raw_file)
    for record in records:
        if _is_status_record(record):
            message = json.loads(base64.b64decode(record["payload"]))
            message["status"]["mdb_zlib"] = 0
            record["payload"] = base64.b64encode(json.dumps(message).encode()).decode()
    _replay(dispatcher, records)
    (pulse_id,) = dispatcher.discovered_pulses
    hub = make_hub()
    hub.dispatcher = dispatcher
    hub._receive_replies[pulse_id] = StatusReply.ANSWERED
    assert hub.compression(pulse_id) is False
    assert set_up(hub) == []


# -------------------------------- the switch ----------------------------------


@pytest.mark.parametrize(("status", "is_on"), [(ON, True), (OFF, False), ({}, None)])
def test_the_state_is_what_status_says(status, is_on):
    assert FakePulse(status).switch.is_on is is_on


def test_the_switch_describes_itself():
    switch = FakePulse().switch
    assert switch.translation_key == "compression"
    assert switch.entity_category is EntityCategory.CONFIG
    assert switch.entity_registry_enabled_default is False
    assert switch.available


@pytest.mark.parametrize(("status", "on"), [(ON, False), (OFF, True)])
def test_a_change_is_sent_once_and_shown_with_the_next_status(status, on):
    pulse = FakePulse(status)
    turn(pulse, on)
    assert pulse.switch.is_on is not on, "only STATUS changes the state"
    turn(pulse, on)  # the Pulse is restarting for this already
    assert pulse.hub._ha_mqtt.published == [(RECEIVE, f"compression:{int(on)}".encode(), False)]
    pulse.send_status()
    assert pulse.switch.is_on is on
    assert pulse.hub._compression_pending == {} and pulse.hub._command_waiters == {}


@pytest.mark.parametrize(("status", "on"), [(ON, True), (OFF, False)])
def test_a_value_that_is_already_set_is_not_sent(status, on):
    """The Pulse would restart for nothing."""
    pulse = FakePulse(status)
    turn(pulse, on)
    assert pulse.commands == []


def test_the_change_can_be_undone_while_the_pulse_restarts():
    pulse = FakePulse(ON)
    turn(pulse, False)
    turn(pulse, True)
    assert pulse.commands == ["compression:0", "compression:1"]


def test_two_presses_at_once_restart_the_pulse_once():
    pulse = FakePulse(ON)

    async def scenario():
        switch = pulse.switch
        await asyncio.gather(switch.async_turn_off(), switch.async_turn_off())

    run(scenario())
    assert pulse.commands == ["compression:0"]


@pytest.mark.parametrize("answer", [None, "Debug: some other text"])
def test_status_confirms_when_the_answer_is_missing_or_unknown(answer):
    pulse = FakePulse(ON, answer=answer, sends_status=True)
    turn(pulse, False)
    assert pulse.commands == ["compression:0", "status"]
    assert pulse.switch.is_on is False


@pytest.mark.parametrize(
    ("kwargs", "key"),
    [
        ({"answer": "Debug: Unknown command '{command}'"}, "pulse_command_unknown"),
        ({"answer": None}, "pulse_command_not_confirmed"),
        ({"answer": "Debug: Data compression:1 (rebooting ...)"}, "pulse_command_not_confirmed"),
        ({"fail": ConnectionError("broker down")}, "pulse_command_failed"),
    ],
    ids=["unknown", "no answer", "another value", "not sent"],
)
def test_a_failed_change_gives_an_error_and_can_be_tried_again(kwargs, key):
    pulse = FakePulse(ON, **kwargs)
    with pytest.raises(HomeAssistantError) as raised:
        turn(pulse, False)
    assert (raised.value.translation_domain, raised.value.translation_key) == (DOMAIN, key)
    assert raised.value.translation_placeholders["command"] == "compression:0"
    assert pulse.hub._compression_pending == {} and pulse.hub._command_waiters == {}
    sent = pulse.commands.count("compression:0")
    with pytest.raises(HomeAssistantError):
        turn(pulse, False)
    assert pulse.commands.count("compression:0") == 2 * sent


def test_a_deleted_pulse_is_forgotten():
    pulse = FakePulse(ON)
    pulse.hub.dispatcher.forget_pulse = lambda pulse_id: None
    turn(pulse, False)
    pulse.hub.async_forget_pulse(PULSE_ID)
    assert pulse.hub._compression_pending == {}
