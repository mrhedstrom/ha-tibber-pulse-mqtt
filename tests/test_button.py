"""Tests for the buttons that send commands to a Pulse, run against the real hub."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from homeassistant.components.button import ButtonDeviceClass
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory

from custom_components.tibber_pulse_mqtt import button as button_platform
from custom_components.tibber_pulse_mqtt import cloud_issues, coordinator
from custom_components.tibber_pulse_mqtt import entity as entity_module
from custom_components.tibber_pulse_mqtt.const import DOMAIN, StatusReply
from tests.cloud_helpers import PULSE_ID, TOPIC, FakeIssues, run
from tests.test_cloud_entities import device_fields, with_state_writes
from tests.test_pulse_commands import RECEIVE, FakeBridge, finish_probes, make_hub, settings

STATUS = {"hwmodel": "TLC01", "Build": "1.0.8", "Hw": "C"}
REBOOT_ID, STATUS_ID = f"tibber_{PULSE_ID}_reboot", f"tibber_{PULSE_ID}_status"


@pytest.fixture(autouse=True)
def issues(monkeypatch):
    monkeypatch.setattr(cloud_issues, "ir", FakeIssues())


@pytest.fixture(autouse=True)
def owners(monkeypatch):
    """The entity registry: unique ID -> ID of the entry that owns the button."""
    owners: dict[str, str] = {}
    registry = SimpleNamespace(
        async_get_entity_id=lambda domain, platform, unique_id: unique_id
        if (domain, platform) == ("button", DOMAIN) and unique_id in owners
        else None,
        async_get=lambda entity_id: SimpleNamespace(config_entry_id=owners[entity_id]),
    )
    monkeypatch.setattr(entity_module.er, "async_get", lambda hass: registry)
    return owners


class Setup:
    """The button platform on a real hub, with a Pulse that has sent STATUS."""

    def __init__(self, reply: StatusReply | None = None, subentries=(), bridge=None) -> None:
        self.hub = make_hub(subentries=subentries, bridge=bridge or FakeBridge())
        self.discover()
        self.hub.dispatcher.forget_pulse = lambda pulse_id: self.hub.dispatcher.discovered_pulses.pop(
            pulse_id, None
        )
        if reply is not None:
            self.answer(reply)
        self.added: list = []
        self.unload: list = []
        entry = SimpleNamespace(
            entry_id="e1", runtime_data=self.hub, async_on_unload=self.unload.append
        )
        run(button_platform.async_setup_entry(self.hub.hass, entry, self.added.extend))

    def discover(self) -> None:
        self.hub.dispatcher.discovered_pulses = {PULSE_ID: {"topic": TOPIC, "status": STATUS}}

    def answer(self, reply: StatusReply) -> None:
        self.hub._apply_reply(PULSE_ID, TOPIC, reply)

    @property
    def ids(self) -> list[str]:
        return [button.unique_id for button in self.added]


# ------------------------------- which buttons --------------------------------


@pytest.mark.parametrize(
    ("reply", "ids"),
    [
        (None, []),
        (StatusReply.NO_ANSWER, []),
        (StatusReply.UNKNOWN_COMMAND, [REBOOT_ID]),
        (StatusReply.ANSWERED, [REBOOT_ID, STATUS_ID]),
    ],
)
@pytest.mark.parametrize("answers_first", [True, False])
def test_a_pulse_gets_the_buttons_its_answer_allows(reply, ids, answers_first):
    if answers_first:
        setup = Setup(reply)
    else:
        setup = Setup()
        assert setup.ids == []
        if reply is not None:
            setup.answer(reply)
    assert setup.ids == ids


@pytest.mark.parametrize(
    ("answers", "ids"), [(1, []), (2, [REBOOT_ID, STATUS_ID])], ids=["one-status", "two-status"]
)
def test_one_status_in_time_is_not_enough_for_the_buttons(monkeypatch, answers, ids):
    """A periodic STATUS can happen to arrive right after the first request."""
    pause = 0.05
    monkeypatch.setattr(coordinator, "STATUS_REPLY_TIMEOUT", 0.2)
    monkeypatch.setattr(coordinator, "STATUS_REQUEST_PAUSE", pause)
    asked: list[float] = []

    async def scenario():
        hub = make_hub(probe=True)

        def answer(count):
            asked.append(asyncio.get_running_loop().time())
            if count <= answers:
                hub._on_pulse_status(PULSE_ID, TOPIC)

        hub._ha_mqtt = FakeBridge(answer=answer)
        hub.dispatcher.pulses[PULSE_ID] = TOPIC
        hub.dispatcher.discovered_pulses = {PULSE_ID: {"topic": TOPIC, "status": STATUS}}
        added: list = []
        entry = SimpleNamespace(entry_id="e1", runtime_data=hub, async_on_unload=lambda _: None)
        await button_platform.async_setup_entry(hub.hass, entry, added.extend)
        hub._on_pulse_status(PULSE_ID, TOPIC)
        await finish_probes(hub)
        return [button.unique_id for button in added]

    assert run(scenario()) == ids
    assert len(asked) == 2
    assert asked[1] - asked[0] >= pause * 0.9


def test_buttons_are_added_once():
    setup = Setup(StatusReply.ANSWERED)
    setup.hub._on_pulse_status(PULSE_ID, TOPIC)
    setup.hub.notify_pulse_listeners(None)
    assert setup.ids == [REBOOT_ID, STATUS_ID]


def test_an_answer_before_the_first_status_waits_for_it():
    """The device gets its model and name from STATUS, so the buttons wait for it."""
    setup = Setup()
    setup.hub.dispatcher.discovered_pulses = {}
    setup.answer(StatusReply.UNKNOWN_COMMAND)
    assert setup.ids == []
    setup.discover()
    setup.hub._on_pulse_status(PULSE_ID, TOPIC)
    assert setup.ids == [REBOOT_ID]


def test_a_deleted_pulse_that_comes_back_gets_its_buttons_again():
    setup = Setup(StatusReply.ANSWERED)
    setup.hub.async_forget_pulse(PULSE_ID)
    setup.discover()
    setup.answer(StatusReply.ANSWERED)
    assert setup.ids == [REBOOT_ID, STATUS_ID] * 2


@pytest.mark.parametrize(("owner", "count"), [("other", 0), ("e1", 2)])
def test_buttons_of_another_entry_with_the_same_pulse_are_not_added_twice(owners, owner, count):
    owners.update({REBOOT_ID: owner, STATUS_ID: owner})
    assert len(Setup(StatusReply.ANSWERED).ids) == count


def test_unloading_stops_listening():
    setup = Setup()
    (unload,) = setup.unload
    unload()
    unload()
    setup.answer(StatusReply.ANSWERED)
    assert setup.ids == []


def test_a_failing_listener_does_not_stop_the_others(caplog):
    hub = make_hub()
    told: list = []

    def broken(_pulse_id):
        raise RuntimeError("listener")

    hub.async_add_pulse_listener(broken)
    hub.async_add_pulse_listener(told.append)
    hub.notify_pulse_listeners(PULSE_ID)
    assert told == [PULSE_ID]
    assert "Pulse listener failed" in caplog.text


# ------------------------------- the entities ---------------------------------


def test_the_buttons_describe_themselves():
    restart, status = Setup(StatusReply.ANSWERED).added
    assert (restart.translation_key, restart.device_class) == ("restart", ButtonDeviceClass.RESTART)
    assert restart.entity_category is EntityCategory.CONFIG
    assert (status.translation_key, status.device_class) == ("request_status", None)
    assert status.entity_category is EntityCategory.DIAGNOSTIC
    for button in (restart, status):
        assert button.has_entity_name and not button.should_poll
        assert button.entity_registry_enabled_default
        info = device_fields(button.device_info)
        assert info["identifiers"] == {(f"tibber_pulse_{PULSE_ID}",)}
        assert (info["model"], info["sw_version"], info["hw_version"]) == ("TLC01", "1.0.8", "C")


def test_buttons_are_available_while_the_pulse_can_get_commands():
    setup = Setup(StatusReply.ANSWERED)
    button = setup.added[0]
    assert button.available

    setup.hub.broker_connected = False
    assert not button.available
    setup.hub.broker_connected = True

    silent = {PULSE_ID}
    setup.hub.sensor_manager = SimpleNamespace(is_available=lambda pulse_id: pulse_id not in silent)
    assert not button.available
    silent.clear()
    assert button.available

    setup.answer(StatusReply.NO_ANSWER)
    assert not button.available


def test_a_button_writes_its_state_when_its_pulse_changes():
    async def scenario():
        hub = make_hub(bridge=FakeBridge())
        button = with_state_writes(
            button_platform.TibberPulseButton(hub, PULSE_ID, button_platform.BUTTONS[0])
        )
        removers: list = []
        button.async_on_remove = removers.append
        await button.async_added_to_hass()
        for pulse_id in (PULSE_ID, None, "other"):
            hub.notify_pulse_listeners(pulse_id)
        assert button.writes == 2
        removers[0]()
        hub.notify_pulse_listeners(PULSE_ID)
        assert button.writes == 2

    run(scenario())


# -------------------------------- the commands --------------------------------


@pytest.mark.parametrize(("index", "command"), [(0, b"reboot"), (1, b"status")])
@pytest.mark.parametrize("subentries", [(), (settings(),)], ids=["derived-topic", "pulse-settings"])
def test_a_press_sends_the_command_and_never_retained(index, command, subentries):
    setup = Setup(StatusReply.ANSWERED, subentries=subentries)
    run(setup.added[index].async_press())
    topic = "pulse/listens/here" if subentries else RECEIVE
    assert setup.hub._ha_mqtt.published == [(topic, command, False)]


def _press_error(setup) -> dict:
    with pytest.raises(HomeAssistantError) as raised:
        run(setup.added[0].async_press())
    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "pulse_command_failed"
    return raised.value.translation_placeholders


def test_a_failed_publish_is_shown():
    setup = Setup(StatusReply.ANSWERED, bridge=FakeBridge(fail=ConnectionError("broker down")))
    assert _press_error(setup) == {
        "pulse_id": PULSE_ID, "command": "reboot", "error": "broker down"
    }


def test_nothing_is_queued_while_the_broker_is_away():
    """Otherwise the Pulse would restart whenever the broker is back."""
    setup = Setup(StatusReply.ANSWERED)
    setup.hub.broker_connected = False
    assert "not connected" in _press_error(setup)["error"]
    assert setup.hub._ha_mqtt.published == []


def test_a_pulse_without_a_known_topic_gets_no_command():
    setup = Setup(StatusReply.ANSWERED)
    setup.hub.dispatcher.discovered_pulses = {}
    assert "not known" in _press_error(setup)["error"]
    assert setup.hub._ha_mqtt.published == []
