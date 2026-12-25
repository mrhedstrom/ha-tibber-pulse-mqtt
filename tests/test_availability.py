"""Availability of the sensors, logging of connection changes and reauthentication."""
from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest
from homeassistant.data_entry_flow import FlowResultType

from custom_components.tibber_pulse_mqtt import config_flow, coordinator, mqtt_client
from custom_components.tibber_pulse_mqtt import sensor as sensor_module
from custom_components.tibber_pulse_mqtt.config_flow import TibberLocalConfigFlow
from custom_components.tibber_pulse_mqtt.const import (
    CONF_BROKER_MODE,
    CONF_HOST,
    CONF_PORT,
    CONF_SUBSCRIBE,
    DEFAULT_TOPIC,
    DOMAIN,
    PULSE_SILENCE_TIMEOUT,
)
from custom_components.tibber_pulse_mqtt.coordinator import TibberLocalHub
from custom_components.tibber_pulse_mqtt.sensor import SensorManager
from tests.cloud_helpers import FakeConfigEntries, FakeHass, FakeStore, run

DEV = "cb8158ec4600"
OTHER = "aabbccddeeff"
OBIS = "1-0:1.8.0"


# --------------------------------- sensors ------------------------------------


@pytest.fixture
def manager(monkeypatch):
    registry = SimpleNamespace(
        async_get_entity_id=lambda *args: None,
        async_get=lambda entity_id: None,
    )
    monkeypatch.setattr(sensor_module.er, "async_get", lambda hass: registry)
    monkeypatch.setattr(
        sensor_module,
        "async_generate_entity_id",
        lambda entity_id_format, name, hass: entity_id_format.format(name),
    )
    hass = SimpleNamespace(states=SimpleNamespace(async_available=lambda entity_id: True))
    manager = SensorManager(hass, SimpleNamespace(entry_id="e1", title="hub"), lambda ents: None)
    manager.set_obis_units({OBIS: "kWh"})
    return manager


def feed(manager, dev=DEV, value=1.0):
    run(manager.add_or_update(dev, OBIS, value, {}))


def available(manager, dev=DEV):
    return [ent.available for ent in manager._entities.values() if ent.dev_id == dev]


def test_sensors_are_available_while_the_pulse_sends(manager):
    feed(manager)
    assert available(manager) == [True]


def test_every_message_restarts_the_silence_timer(manager, silence_timers):
    feed(manager)
    feed(manager, value=2.0)
    first, second = silence_timers.pending
    assert first["cancelled"] and not second["cancelled"]
    assert second["delay"] == PULSE_SILENCE_TIMEOUT


def test_a_status_message_counts_as_the_pulse_being_alive(manager, silence_timers):
    manager.update_status_for_device(DEV, {"hwmodel": "x"})
    assert len(silence_timers.pending) == 1


def test_a_silent_pulse_becomes_unavailable_and_is_logged_once(manager, silence_timers, caplog):
    feed(manager)
    with caplog.at_level(logging.INFO):
        silence_timers.fire_all()
        manager._pulse_silent(DEV)  # a second timer firing must not log again
    assert available(manager) == [False]
    messages = [r for r in caplog.records if "has not sent anything" in r.getMessage()]
    # Quality scale rule log-when-unavailable: once, at info level
    assert len(messages) == 1 and messages[0].levelno == logging.INFO
    assert DEV in messages[0].getMessage()


def test_the_pulse_comes_back_with_its_next_message_and_that_is_logged(manager, silence_timers, caplog):
    feed(manager)
    silence_timers.fire_all()
    with caplog.at_level(logging.INFO):
        feed(manager, value=2.0)
    assert available(manager) == [True]
    assert [r.getMessage() for r in caplog.records if "sending data again" in r.getMessage()]


def test_only_the_silent_pulse_becomes_unavailable(manager, silence_timers):
    feed(manager)
    feed(manager, OTHER)
    manager._pulse_silent(DEV)
    assert available(manager) == [False]
    assert available(manager, OTHER) == [True]


def test_losing_the_broker_makes_everything_unavailable_and_it_recovers(manager):
    feed(manager)
    feed(manager, OTHER)
    manager.set_broker_connected(False)
    assert available(manager) + available(manager, OTHER) == [False, False]
    manager.set_broker_connected(True)
    assert available(manager) + available(manager, OTHER) == [True, True]


def test_a_sensor_created_while_the_broker_is_down_starts_unavailable(manager):
    manager.set_broker_connected(False)
    feed(manager)
    assert available(manager) == [False]


def test_a_broker_that_is_back_does_not_revive_a_silent_pulse(manager):
    feed(manager)
    manager._pulse_silent(DEV)
    manager.set_broker_connected(False)
    manager.set_broker_connected(True)
    assert available(manager) == [False]


def test_unloading_stops_the_timers(manager, silence_timers):
    feed(manager)
    feed(manager, OTHER)
    manager.async_cancel_timers()
    assert all(timer["cancelled"] for timer in silence_timers.pending)


def test_a_sensor_writes_its_state_when_availability_changes(manager):
    feed(manager)
    ent = next(iter(manager._entities.values()))
    ent._added_to_hass = True
    writes = []
    ent._schedule_state_write = lambda: writes.append(1)
    ent.set_available(False)
    ent.set_available(False)
    assert writes == [1]


# ----------------------------------- hub --------------------------------------


def make_hub(tmp_path, monkeypatch):
    monkeypatch.setattr(coordinator, "Store", FakeStore)
    hass = FakeHass(tmp_path)
    entry = SimpleNamespace(
        entry_id="e1",
        data={CONF_BROKER_MODE: "external"},
        options={},
        reauth_started=0,
    )

    def start_reauth(_hass):
        entry.reauth_started += 1

    entry.async_start_reauth = start_reauth
    return TibberLocalHub(hass, entry)


def test_the_hub_logs_a_lost_connection_once_and_tells_the_sensors(tmp_path, monkeypatch, caplog):
    hub = make_hub(tmp_path, monkeypatch)
    hub.sensor_manager = SimpleNamespace(calls=[], set_broker_connected=lambda c: hub.sensor_manager.calls.append(c))
    with caplog.at_level(logging.INFO):
        hub._on_broker_connection(False)
        hub._on_broker_connection(False)
        hub._on_broker_connection(True)
        hub._on_broker_connection(True)
    assert hub.broker_connected is True
    assert hub.sensor_manager.calls == [False, True]
    assert [r.levelno for r in caplog.records if "MQTT broker" in r.getMessage()] == [logging.INFO, logging.INFO]


def test_the_hub_remembers_a_lost_connection_before_the_sensors_exist(tmp_path, monkeypatch):
    hub = make_hub(tmp_path, monkeypatch)
    hub._on_broker_connection(False)
    assert hub.broker_connected is False


def test_a_refused_password_starts_reauthentication(tmp_path, monkeypatch):
    hub = make_hub(tmp_path, monkeypatch)
    hub._on_broker_auth_failed()
    assert hub.entry.reauth_started == 1


def test_a_login_refused_at_every_attempt_is_logged_once_until_it_works(tmp_path, monkeypatch, caplog):
    hub = make_hub(tmp_path, monkeypatch)
    with caplog.at_level(logging.INFO):
        for _ in range(3):  # paho tries again and again
            hub._on_broker_connection(False)
            hub._on_broker_auth_failed()
        hub._on_broker_connection(True)
        hub._on_broker_connection(False)
        hub._on_broker_auth_failed()
    refused = [r for r in caplog.records if "rejected the user name or password" in r.getMessage()]
    assert len(refused) == 2
    # Home Assistant runs one reauthentication however often it is asked
    assert hub.entry.reauth_started == 4


# ------------------------------- external client -------------------------------


class FakePaho:
    def __init__(self, *args, **kwargs):
        self.subscribed = []

    def username_pw_set(self, *args):
        pass

    def subscribe(self, topic, qos=0):
        self.subscribed.append(topic)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(mqtt_client.paho, "Client", FakePaho)
    events = []
    hass = SimpleNamespace(loop=SimpleNamespace(call_soon_threadsafe=lambda fn, *args: fn(*args)))
    external = mqtt_client.ExternalMQTTClient(
        hass,
        "broker.local",
        1883,
        DEFAULT_TOPIC,
        lambda topic, payload: None,
        on_connection=lambda connected: events.append(("connection", connected)),
        on_auth_failed=lambda: events.append(("auth_failed",)),
    )
    external.events = events
    return external


@pytest.fixture
def started(client):
    """A client whose first connection was accepted, which start() waits for."""
    client._on_connect(client._client, None, {}, 0)
    client._client.subscribed.clear()
    return client


@pytest.mark.parametrize("code", [0, 3, 5])
def test_the_first_answer_is_left_to_start(client, code):
    """start() raises when the first answer is a refusal, so the hub hears nothing."""
    client._on_connect(client._client, None, {}, code)
    assert client.events == []
    assert client._client.subscribed == ([client._subscribe_topic] if code == 0 else [])


def test_the_client_reports_a_working_connection_and_subscribes(started):
    started._on_connect(started._client, None, {}, 0)
    assert started.events == [("connection", True)]
    assert started._client.subscribed == [started._subscribe_topic]


@pytest.mark.parametrize("code", [4, 5])
def test_a_refused_user_name_or_password_is_reported_as_an_auth_failure(started, code):
    started._on_connect(started._client, None, {}, code)
    assert started.events == [("connection", False), ("auth_failed",)]
    assert started._client.subscribed == []


def test_another_refusal_is_not_an_auth_failure(started):
    started._on_connect(started._client, None, {}, 3)
    assert started.events == [("connection", False)]


def test_reconnect_attempts_leave_the_logging_to_the_hub(client, caplog):
    """Every attempt ends in _on_connect; only the hub logs, once per change."""
    with caplog.at_level(logging.INFO, logger=mqtt_client.__name__):
        for code in (3, 5, 3, 0):
            client._on_connect(client._client, None, {}, code)
    assert caplog.records == []


def test_a_dropped_connection_is_reported(client):
    client._on_disconnect(client._client, None, 1)
    assert client.events == [("connection", False)]


def test_callbacks_are_optional_and_a_closed_loop_is_tolerated(monkeypatch):
    monkeypatch.setattr(mqtt_client.paho, "Client", FakePaho)

    def closed(fn, *args):
        raise RuntimeError("Event loop is closed")

    hass = SimpleNamespace(loop=SimpleNamespace(call_soon_threadsafe=closed))
    bare = mqtt_client.ExternalMQTTClient(hass, "h", 1, DEFAULT_TOPIC, lambda t, p: None)
    bare._on_disconnect(bare._client, None, 1)
    with_callback = mqtt_client.ExternalMQTTClient(
        hass, "h", 1, DEFAULT_TOPIC, lambda t, p: None, on_connection=lambda c: None
    )
    with_callback._on_disconnect(with_callback._client, None, 1)


# ------------------------------- reauthentication ------------------------------


def reauth_flow(monkeypatch, check_result=None, options=None):
    entry = SimpleNamespace(
        entry_id="e1",
        title="Tibber Pulse MQTT",
        data={
            CONF_BROKER_MODE: "external",
            CONF_SUBSCRIBE: DEFAULT_TOPIC,
            CONF_HOST: "broker.local",
            CONF_PORT: 1883,
            "username": "old",
            "password": "old-secret",
        },
        options=options or {},
    )
    flow = TibberLocalConfigFlow()
    flow.hass = FakeHass()
    flow.hass.config_entries = FakeConfigEntries([entry])
    flow.handler = DOMAIN
    flow.flow_id = "flow1"
    flow.context = {"source": "reauth", "entry_id": "e1"}
    flow.checked = []
    flow._get_reauth_entry = lambda: entry

    def check(_hass, data):
        flow.checked.append(data)
        return check_result

    monkeypatch.setattr(config_flow, "_check_external_broker", check)
    return flow, entry


def test_reauth_asks_for_credentials_and_suggests_the_current_user_name(monkeypatch):
    flow, _entry = reauth_flow(monkeypatch)
    result = run(flow.async_step_reauth({}))
    assert result["type"] == FlowResultType.FORM and result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"]["host"] == "broker.local"
    suggested = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description and "suggested_value" in key.description
    }
    assert suggested == {"username": "old"}


def test_new_credentials_are_tested_then_saved(monkeypatch):
    flow, entry = reauth_flow(monkeypatch)
    result = run(flow.async_step_reauth_confirm({"username": "new", "password": "new-secret"}))
    assert result["reason"] == "reauth_successful"
    assert flow.checked[0]["username"] == "new" and flow.checked[0][CONF_HOST] == "broker.local"
    assert entry.data["username"] == "new" and entry.data["password"] == "new-secret"
    assert entry.data[CONF_HOST] == "broker.local"
    # The update listener reloads the changed entry; the flow does not reload it again
    assert flow.hass.config_entries.reloads == []


def test_the_options_are_left_alone(monkeypatch):
    flow, entry = reauth_flow(monkeypatch, options={"log_obis": True})
    run(flow.async_step_reauth_confirm({"username": "new", "password": "new-secret"}))
    assert entry.options == {"log_obis": True}
    assert all("options" not in update for update in flow.hass.config_entries.updates)


def test_unchanged_credentials_reload_the_entry(monkeypatch):
    """The broker accepts the old login again, so nothing changes to trigger a reload."""
    flow, entry = reauth_flow(monkeypatch)
    result = run(flow.async_step_reauth_confirm({"username": "old", "password": "old-secret"}))
    assert result["reason"] == "reauth_successful"
    assert flow.hass.config_entries.reloads == ["e1"]


@pytest.mark.parametrize("error", ["invalid_auth", "cannot_connect", "unknown"])
def test_credentials_that_do_not_work_are_not_saved(monkeypatch, error):
    flow, _entry = reauth_flow(monkeypatch, check_result=error)
    result = run(flow.async_step_reauth_confirm({"username": "new", "password": "wrong"}))
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert flow.hass.config_entries.updates == []
    suggested = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description and "suggested_value" in key.description
    }
    assert suggested["username"] == "new"


@pytest.mark.parametrize("error", ["invalid_auth", "cannot_connect", "unknown"])
def test_reauthentication_can_be_finished_after_an_error(monkeypatch, error):
    flow, entry = reauth_flow(monkeypatch, check_result=error)
    assert run(flow.async_step_reauth_confirm({"username": "new", "password": "wrong"}))["errors"] == {"base": error}
    monkeypatch.setattr(config_flow, "_check_external_broker", lambda _hass, _data: None)
    result = run(flow.async_step_reauth_confirm({"username": "new", "password": "right"}))
    assert result["reason"] == "reauth_successful"
    assert entry.data["password"] == "right"


def test_a_change_of_availability_is_reported_for_one_pulse_or_all(manager):
    told: list = []
    manager.on_availability_changed = told.append
    feed(manager)
    manager._pulse_silent(DEV)
    feed(manager)
    manager.set_broker_connected(False)
    assert told == [DEV, DEV, None]
