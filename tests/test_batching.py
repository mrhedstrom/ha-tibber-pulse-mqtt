"""Tests for the batching list and the pause length of a Pulse, run against the real hub."""
from __future__ import annotations

import asyncio
import base64
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from homeassistant.components.number import NumberDeviceClass
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory

from custom_components.tibber_pulse_mqtt import cloud_issues, coordinator
from custom_components.tibber_pulse_mqtt import entity as entity_module
from custom_components.tibber_pulse_mqtt import number as number_platform
from custom_components.tibber_pulse_mqtt import select as select_platform
from custom_components.tibber_pulse_mqtt.const import DOMAIN, StatusReply
from custom_components.tibber_pulse_mqtt.parsers.pulse_debug import parse_batching_answer
from tests.cloud_helpers import PULSE_ID, TOPIC, FakeIssues, run, settle
from tests.test_cloud_entities import with_state_writes
from tests.test_dispatcher import make_dispatcher
from tests.test_pulse_commands import RECEIVE, FakeBridge, _replay, finish_probes, make_hub
from tests.test_raw_fixtures import RAW_FIXTURES, _load_fixture_records

TIMEOUT = 0.05
ON, OFF, PAUSED = {"mdb": 1, "bdtl": 0}, {"mdb": 0, "bdtl": 0}, {"mdb": 1, "bdtl": 660}
UNKNOWN = "Debug: Unknown command '{command}'"


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    monkeypatch.setattr(cloud_issues, "ir", FakeIssues())
    registry = SimpleNamespace(async_get_entity_id=lambda *args: None)
    monkeypatch.setattr(entity_module.er, "async_get", lambda hass: registry)
    monkeypatch.setattr(coordinator, "BATCHING_ANSWER_TIMEOUT", TIMEOUT)
    monkeypatch.setattr(coordinator, "STATUS_REQUEST_PAUSE", 0)


class FakePulse:
    """A Pulse on the real hub that answers like the Pulse P1 in docs/pulse-commands.md.

    ``answer`` False gives no answer to batching commands, a text gives that text instead.
    """

    def __init__(self, status=None, *, answer=True, obeys=True, reply=StatusReply.ANSWERED,
                 sends_status=True, fail=None):
        self.status = dict(ON if status is None else status)
        self.answer, self.obeys, self.sends_status = answer, obeys, sends_status
        self.hub = make_hub(bridge=FakeBridge(answer=self._receive, fail=fail))
        self.hub._receive_replies[PULSE_ID] = reply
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
        name, _, argument = command.replace(":", " ").partition(" ")
        if self.obeys:
            self.status.update(
                {"mdb": {"mdb": int(argument or 0)}, "batching_disable": {"bdtl": int(argument or 0)},
                 "batching_enable": {"bdtl": 0}}[name]
            )
        if isinstance(self.answer, str):
            self.hub._on_pulse_text(PULSE_ID, TOPIC, self.answer.format(command=command))
        elif self.answer and name == "mdb":
            self.hub._on_pulse_text(PULSE_ID, TOPIC, f"Debug: Meter data batching:{argument}")
        elif self.answer:
            self.hub._on_batching_answer(PULSE_ID, name == "batching_enable")

    @property
    def commands(self):
        return [payload.decode() for _topic, payload, _retain in self.hub._ha_mqtt.published]

    @property
    def select(self):
        return select_platform.TibberBatchingSelect(self.hub, PULSE_ID)


def choose(pulse, option: str):
    """Choose an option; returns the option shown right after the call and the seconds it took."""

    async def scenario():
        started = time.monotonic()
        await pulse.select.async_select_option(option)
        took = time.monotonic() - started
        right_after = pulse.select.current_option
        await finish_probes(pulse.hub)
        await settle()
        return right_after, took

    return run(scenario())


def set_up(platform, hub) -> list:
    added: list = []
    entry = SimpleNamespace(entry_id="e1", runtime_data=hub, async_on_unload=lambda _: None)
    run(platform.async_setup_entry(hub.hass, entry, added.extend))
    return added


# ------------------------------- which Pulses ---------------------------------


@pytest.mark.parametrize(
    ("platform", "unique_id"),
    [
        (select_platform, f"tibber_{PULSE_ID}_batching"),
        (number_platform, f"tibber_{PULSE_ID}_batching_pause_length"),
    ],
    ids=["select", "number"],
)
@pytest.mark.parametrize(
    ("status", "reply", "count"),
    [
        (ON, StatusReply.ANSWERED, 1),
        (OFF, StatusReply.ANSWERED, 1),
        (ON, StatusReply.UNKNOWN_COMMAND, 1),
        (ON, StatusReply.NO_ANSWER, 0),
        (ON, None, 0),
        ({"hwmodel": "x"}, StatusReply.ANSWERED, 0),
        ({"mdb": "[redacted]"}, StatusReply.ANSWERED, 0),
    ],
)
def test_the_entities_need_a_confirmed_topic_and_the_setting(platform, unique_id, status, reply, count):
    added = set_up(platform, FakePulse(status, reply=reply).hub)
    assert [entity.unique_id for entity in added] == [unique_id] * count


def test_the_list_appears_when_a_later_status_has_the_setting():
    pulse = FakePulse({"hwmodel": "x"})
    added = set_up(select_platform, pulse.hub)
    assert added == []
    pulse.status = dict(ON)
    pulse.send_status()
    pulse.send_status()
    assert len(added) == 1


# --------------------------------- the list -----------------------------------


@pytest.mark.parametrize(
    ("status", "option"),
    [
        (ON, "enabled"),
        (PAUSED, "paused"),
        (OFF, "disabled"),
        ({"mdb": 0, "bdtl": 660}, "disabled"),
        ({"mdb": 1}, "enabled"),
        ({}, None),
    ],
)
def test_the_option_is_what_status_says(status, option):
    assert FakePulse(status).select.current_option == option


def test_the_end_of_a_pause_is_a_steady_time(monkeypatch):
    now = datetime(2026, 1, 1, 12, 0, 0, 400, tzinfo=timezone.utc)
    clock = {"now": now}
    monkeypatch.setattr(coordinator.dt_util, "utcnow", lambda: clock["now"])
    pulse = FakePulse(ON)

    def after(seconds, **status):
        clock["now"] = now + timedelta(seconds=seconds)
        pulse.status.update(status)
        pulse.send_status()
        return pulse.select.extra_state_attributes["paused_until"]

    end = datetime(2026, 1, 1, 12, 15, tzinfo=timezone.utc)
    assert after(0) is None
    assert after(0, bdtl=900) == end
    assert after(120, bdtl=778) == end, "two seconds of delay do not move it"
    assert after(240, bdtl=1800) == end + timedelta(minutes=19), "a new, longer pause does"
    assert after(300, bdtl=0) is None
    assert after(300, bdtl=900) is not None
    assert after(310, mdb=0) is None


def test_the_list_describes_itself():
    select = FakePulse().select
    assert select.options == ["enabled", "disabled", "paused"]
    assert select.translation_key == "batching"
    assert select.entity_category is EntityCategory.CONFIG
    assert select.entity_registry_enabled_default is True
    assert select.available


@pytest.mark.parametrize(
    ("status", "option", "commands"),
    [
        (OFF, "enabled", ["mdb:1"]),
        (ON, "disabled", ["mdb:0"]),
        (PAUSED, "disabled", ["mdb:0"]),
        (PAUSED, "enabled", ["batching_enable"]),
        (ON, "paused", ["batching_disable 900"]),
        (OFF, "paused", ["mdb:1", "batching_disable 900"]),
    ],
)
def test_each_choice_sends_its_commands_and_shows_with_the_next_status(status, option, commands):
    pulse = FakePulse(status)
    before = pulse.select.current_option
    right_after, took = choose(pulse, option)
    assert right_after == before, "only STATUS changes the option"
    assert took < TIMEOUT, "the call must not wait for STATUS"
    assert pulse.commands == [*commands, "status"]
    assert pulse.select.current_option == option
    assert {(topic, retain) for topic, _payload, retain in pulse.hub._ha_mqtt.published} == {(RECEIVE, False)}
    assert pulse.hub._batching_waiters == {} and pulse.hub._status_refreshes == set()


@pytest.mark.parametrize("answer", [False, "Debug: some other text"])
@pytest.mark.parametrize(
    ("status", "option"), [(ON, "disabled"), (PAUSED, "enabled"), (ON, "paused")]
)
def test_status_confirms_when_the_answer_is_missing_or_unknown(answer, status, option):
    pulse = FakePulse(status, answer=answer)
    choose(pulse, option)
    assert pulse.commands[1:] == ["status"]
    assert pulse.select.current_option == option


def test_a_pulse_without_the_status_command_is_not_asked_for_it():
    pulse = FakePulse(reply=StatusReply.UNKNOWN_COMMAND)
    choose(pulse, "disabled")
    assert pulse.commands == ["mdb:0"]
    assert pulse.select.current_option == "enabled"
    pulse.send_status()  # the periodic one
    assert pulse.select.current_option == "disabled"


@pytest.mark.parametrize("enabled", [True, False])
def test_a_change_by_the_tibber_app_is_shown_soon(enabled):
    """Its answer is seen too, so STATUS is asked for instead of waiting two minutes for it."""

    async def scenario():
        pulse = FakePulse(PAUSED if enabled else ON)
        pulse.status = dict(ON if enabled else PAUSED)
        pulse.hub._on_batching_answer(PULSE_ID, enabled)
        pulse.hub._on_batching_answer(PULSE_ID, enabled)
        await finish_probes(pulse.hub)
        await settle()
        return pulse

    pulse = run(scenario())
    assert pulse.commands == ["status"], "asked once although it answered twice"
    assert pulse.select.current_option == ("enabled" if enabled else "paused")


# ----------------------------------- errors -----------------------------------


def _error(pulse, option="disabled") -> tuple[str, float]:
    started = time.monotonic()
    with pytest.raises(HomeAssistantError) as raised:
        choose(pulse, option)
    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_placeholders["command"]
    assert pulse.hub._batching_waiters == {} and pulse.hub._status_refreshes == set()
    return raised.value.translation_key, time.monotonic() - started


@pytest.mark.parametrize("status", [ON, PAUSED, OFF])
@pytest.mark.parametrize("option", ["enabled", "disabled", "paused"])
def test_a_firmware_without_the_command_gives_an_error_at_once(status, option):
    pulse = FakePulse(status, answer=UNKNOWN, obeys=False)
    before = pulse.select.current_option
    assert _error(pulse, option)[0] == "pulse_command_unknown"
    assert len(pulse.commands) == 1
    assert pulse.select.current_option == before


@pytest.mark.parametrize(
    "pulse_kwargs",
    [
        {"obeys": False},  # STATUS still has the old mode
        {"sends_status": False},
        {"reply": StatusReply.UNKNOWN_COMMAND},
    ],
)
def test_a_change_that_is_not_confirmed_gives_an_error_in_time(pulse_kwargs):
    key, took = _error(FakePulse(answer=False, **pulse_kwargs))
    assert key == "pulse_command_not_confirmed"
    assert 1.8 * TIMEOUT < took < 2 * TIMEOUT + 1


def test_the_longest_wait_is_two_seconds(monkeypatch):
    """An automation such as the load balancing waits for it."""
    monkeypatch.undo()
    assert 2 * coordinator.BATCHING_ANSWER_TIMEOUT <= 2


def test_a_failed_publish_gives_an_error():
    assert _error(FakePulse(fail=ConnectionError("broker down")))[0] == "pulse_command_failed"


def test_a_failed_status_request_after_the_change_is_no_error(caplog):
    pulse = FakePulse()

    async def scenario():
        await pulse.select.async_select_option("disabled")
        pulse.hub._ha_mqtt.fail = ConnectionError("broker down")
        await finish_probes(pulse.hub)

    caplog.set_level("DEBUG")
    run(scenario())
    assert "Could not ask Pulse" in caplog.text and "broker down" in caplog.text


def test_two_changes_at_once_each_get_their_own_answer():
    pulse = FakePulse()

    async def scenario():
        select = pulse.select
        await asyncio.gather(select.async_select_option("disabled"), select.async_select_option("enabled"))
        await finish_probes(pulse.hub)

    run(scenario())
    assert pulse.commands[:2] == ["mdb:0", "mdb:1"]
    assert pulse.hub._batching_waiters == {}


# ------------------------------- the pause length -----------------------------


def make_number(pulse, last=None):
    number = with_state_writes(number_platform.TibberBatchingPauseLength(pulse.hub, PULSE_ID))
    number.async_on_remove = lambda remove: None

    async def last_data():
        return last

    number.async_get_last_number_data = last_data
    return number


def test_the_pause_length_describes_itself():
    number = make_number(FakePulse())
    assert number.translation_key == "batching_pause_length"
    assert number.device_class is NumberDeviceClass.DURATION
    assert number.native_unit_of_measurement == "min"
    assert (number.native_min_value, number.native_max_value, number.native_step) == (1, 1440, 1)
    assert number.entity_category is EntityCategory.CONFIG
    assert number.entity_registry_enabled_default is False


def test_the_chosen_length_is_used_for_the_next_pause():
    pulse = FakePulse()
    number = make_number(pulse)
    assert number.native_value == 15
    run(number.async_set_native_value(30.0))
    assert number.native_value == 30 and number.writes == 1
    assert pulse.commands == [], "nothing is sent when the length is changed"
    choose(pulse, "paused")
    assert pulse.commands[0] == "batching_disable 1800"


@pytest.mark.parametrize(
    ("last", "minutes"),
    [
        (None, 15),
        (SimpleNamespace(native_value=None), 15),
        (SimpleNamespace(native_value=45.0), 45),
        (SimpleNamespace(native_value=0), 1),
        (SimpleNamespace(native_value=99999), 1440),
    ],
)
def test_the_length_is_restored_after_a_restart(last, minutes):
    number = make_number(FakePulse(), last)
    run(number.async_added_to_hass())
    assert number.native_value == minutes


def test_the_length_of_a_deleted_pulse_is_forgotten():
    hub = FakePulse().hub
    hub.dispatcher.forget_pulse = lambda pulse_id: None
    hub.set_batching_pause(PULSE_ID, 60)
    hub._paused_until[PULSE_ID] = datetime(2026, 1, 1, tzinfo=timezone.utc)
    hub.async_forget_pulse(PULSE_ID)
    assert hub.batching_pause(PULSE_ID) == 15
    assert hub.batching_paused_until(PULSE_ID) is None


# --------------------------- the answers of the Pulse -------------------------


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (b'{"batching": "enabled"}', True),
        (b'{"batching": "disabled", "timeout": 900}', False),
        (b'{"batching": ["x"]}', None),
        (b'{"other": 1}', None),
        (b'{"batching": "enabled"', None),
        (b'{"batching": "enabled", "x": "' + b"a" * 300 + b'"}', None),
        (b"{\xff}", None),
        (b"Debug: x", None),
        (b"", None),
    ],
)
def test_only_batching_answers_are_recognized(payload, expected):
    assert parse_batching_answer(payload) is expected


@pytest.mark.parametrize("debug", [True, False])
@pytest.mark.parametrize("raw_file", RAW_FIXTURES, ids=lambda path: path.name)
def test_a_batching_answer_is_reported_and_is_no_decode_error(raw_file, debug, tmp_path):
    dispatcher, _manager = make_dispatcher(tmp_path, debug=debug)
    answers: list = []
    dispatcher.on_batching_answer = lambda *args: answers.append(args)
    records = _load_fixture_records(raw_file)
    topic = records[0]["topic"]
    answer = {"topic": topic, "payload": base64.b64encode(b'{"batching": "enabled"}').decode()}

    _replay(dispatcher, [answer])
    assert answers == [], "the Pulse is not known before its first STATUS"
    _replay(dispatcher, records)
    (pulse_id,) = dispatcher.discovered_pulses
    counters = dispatcher.decode_counters(pulse_id)
    _replay(dispatcher, [answer])
    assert answers == [(pulse_id, True)]
    assert dispatcher.decode_counters(pulse_id) == counters


def test_a_failing_or_missing_batching_listener_is_ignored(tmp_path, caplog):
    dispatcher, _manager = make_dispatcher(tmp_path)
    dispatcher._notify_batching_answer(PULSE_ID, True)

    def broken(*_args):
        raise RuntimeError("listener")

    dispatcher.on_batching_answer = broken
    dispatcher._notify_batching_answer(PULSE_ID, True)
    assert "Pulse batching listener failed" in caplog.text
