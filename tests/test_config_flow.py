"""Tests for the main config flow, the broker connection test and the setup errors."""
from __future__ import annotations

import ssl
from types import SimpleNamespace

import pytest
from homeassistant.data_entry_flow import AbortFlow, FlowResultType
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ConfigEntryNotReady

from custom_components.tibber_pulse_mqtt import (
    async_setup_entry,
    config_flow,
    coordinator,
    mqtt_client,
)
import custom_components.tibber_pulse_mqtt as integration
from custom_components.tibber_pulse_mqtt.config_flow import TibberLocalConfigFlow
from custom_components.tibber_pulse_mqtt.const import (
    CONF_BROKER_MODE,
    CONF_HOST,
    CONF_PORT,
    CONF_SUBSCRIBE,
    CONF_TLS,
    DEFAULT_TOPIC,
    DOMAIN,
)
from tests.cloud_helpers import FakeHass, run

TOPIC = "tibber-pulse-+/publish"


# --------------------------------- helpers ------------------------------------


def make_flow(entries=(), mqtt_available=True, monkeypatch=None, check_result=None):
    hass = FakeHass()
    hass.config_entries = SimpleNamespace(async_entries=lambda *args, **kwargs: list(entries))
    flow = TibberLocalConfigFlow()
    flow.hass = hass
    flow.handler = DOMAIN
    flow.flow_id = "flow1"
    flow.context = {"source": "user"}
    flow.checked = []

    async def wait_for_mqtt(_hass):
        return mqtt_available

    def check(_hass, data):
        flow.checked.append(data)
        return check_result

    monkeypatch.setattr(config_flow.ha_mqtt, "async_wait_for_mqtt_client", wait_for_mqtt)
    monkeypatch.setattr(config_flow, "_check_external_broker", check)
    return flow


def existing_entry(**data):
    return SimpleNamespace(entry_id="old", data=data, options={}, source="user", unique_id=None)


def user_input(mode="homeassistant", topic=DEFAULT_TOPIC):
    return {
        CONF_BROKER_MODE: mode,
        CONF_SUBSCRIBE: topic,
        "debug_log_component": False,
        "log_missed_base64": True,
        "log_obis": True,
        "save_raw_data": False,
    }


EXTERNAL = {CONF_HOST: "broker.local", CONF_PORT: 1883, CONF_TLS: False}


def start_external(flow, topic=DEFAULT_TOPIC):
    return run(flow.async_step_user(user_input("external", topic)))


# --------------------------------- HA MQTT ------------------------------------


def test_ha_mqtt_entry_is_created_when_mqtt_is_available(monkeypatch):
    flow = make_flow(monkeypatch=monkeypatch)
    result = run(flow.async_step_user(user_input()))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_BROKER_MODE] == "homeassistant"
    # Debug flags are forced off when the master switch is off
    assert result["data"]["log_missed_base64"] is False
    assert result["data"]["log_obis"] is False


def test_ha_mqtt_flow_shows_an_error_when_mqtt_is_unavailable(monkeypatch):
    flow = make_flow(mqtt_available=False, monkeypatch=monkeypatch)
    result = run(flow.async_step_user(user_input(topic="custom/topic")))
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "mqtt_unavailable"}
    # What the user typed is kept
    suggested = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description and "suggested_value" in key.description
    }
    assert suggested[CONF_SUBSCRIBE] == "custom/topic"


def test_ha_mqtt_flow_can_recover_once_mqtt_is_set_up(monkeypatch):
    flow = make_flow(mqtt_available=False, monkeypatch=monkeypatch)
    assert run(flow.async_step_user(user_input()))["errors"] == {"base": "mqtt_unavailable"}

    async def mqtt_ready(_hass):
        return True

    monkeypatch.setattr(config_flow.ha_mqtt, "async_wait_for_mqtt_client", mqtt_ready)
    result = run(flow.async_step_user(user_input()))
    assert result["type"] == FlowResultType.CREATE_ENTRY


def test_ha_mqtt_flow_aborts_for_the_same_topic(monkeypatch):
    entries = [existing_entry(**{CONF_BROKER_MODE: "homeassistant", CONF_SUBSCRIBE: DEFAULT_TOPIC})]
    flow = make_flow(entries, monkeypatch=monkeypatch)
    with pytest.raises(AbortFlow) as err:
        run(flow.async_step_user(user_input()))
    assert err.value.reason == "already_configured"


def test_ha_mqtt_flow_allows_another_topic(monkeypatch):
    entries = [existing_entry(**{CONF_BROKER_MODE: "homeassistant", CONF_SUBSCRIBE: DEFAULT_TOPIC})]
    flow = make_flow(entries, monkeypatch=monkeypatch)
    result = run(flow.async_step_user(user_input(topic="other/topic")))
    assert result["type"] == FlowResultType.CREATE_ENTRY


def test_entries_created_before_the_check_existed_still_block_duplicates(monkeypatch):
    """Existing entries have no unique ID, so matching is done on their data."""
    entries = [existing_entry(**{CONF_BROKER_MODE: "homeassistant", CONF_SUBSCRIBE: DEFAULT_TOPIC, "log_obis": False})]
    flow = make_flow(entries, monkeypatch=monkeypatch)
    with pytest.raises(AbortFlow):
        run(flow.async_step_user(user_input()))


# ----------------------------- external broker flow ----------------------------


def test_external_entry_is_created_after_a_working_connection_test(monkeypatch):
    flow = make_flow(monkeypatch=monkeypatch)
    assert start_external(flow)["step_id"] == "external_broker"
    result = run(flow.async_step_external_broker(dict(EXTERNAL)))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_HOST] == "broker.local"
    assert flow.checked[0][CONF_HOST] == "broker.local"


@pytest.mark.parametrize("error", ["cannot_connect", "invalid_auth", "unknown"])
def test_external_flow_shows_the_connection_error_and_keeps_the_input(monkeypatch, error):
    flow = make_flow(monkeypatch=monkeypatch, check_result=error)
    start_external(flow)
    result = run(flow.async_step_external_broker({**EXTERNAL, "username": "me"}))
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "external_broker"
    assert result["errors"] == {"base": error}
    suggested = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description and "suggested_value" in key.description
    }
    assert suggested[CONF_HOST] == "broker.local"
    assert suggested["username"] == "me"


@pytest.mark.parametrize("error", ["cannot_connect", "invalid_auth", "unknown"])
def test_external_flow_can_recover_after_an_error(monkeypatch, error):
    flow = make_flow(monkeypatch=monkeypatch, check_result=error)
    start_external(flow)
    assert run(flow.async_step_external_broker(dict(EXTERNAL)))["errors"]
    monkeypatch.setattr(config_flow, "_check_external_broker", lambda _hass, _data: None)
    assert run(flow.async_step_external_broker(dict(EXTERNAL)))["type"] == FlowResultType.CREATE_ENTRY


def test_external_flow_tests_the_connection_after_the_tls_step(monkeypatch):
    flow = make_flow(monkeypatch=monkeypatch, check_result="cannot_connect")
    start_external(flow)
    assert run(flow.async_step_external_broker({**EXTERNAL, CONF_TLS: True}))["step_id"] == "external_tls"
    assert flow.checked == []  # Nothing to test before the TLS settings are known
    result = run(flow.async_step_external_tls({"tls_version": "tlsv1.2", "tls_insecure": False}))
    assert result["step_id"] == "external_tls"
    assert result["errors"] == {"base": "cannot_connect"}
    assert flow.checked[0][CONF_TLS] is True
    monkeypatch.setattr(config_flow, "_check_external_broker", lambda _hass, _data: None)
    result = run(flow.async_step_external_tls({"tls_version": "tlsv1.2", "tls_insecure": False}))
    assert result["type"] == FlowResultType.CREATE_ENTRY


def test_external_flow_aborts_for_the_same_broker_and_topic(monkeypatch):
    entries = [
        existing_entry(
            **{CONF_BROKER_MODE: "external", CONF_SUBSCRIBE: DEFAULT_TOPIC, CONF_HOST: "broker.local", CONF_PORT: 1883.0}
        )
    ]
    flow = make_flow(entries, monkeypatch=monkeypatch)
    start_external(flow)
    with pytest.raises(AbortFlow) as err:
        run(flow.async_step_external_broker(dict(EXTERNAL)))
    assert err.value.reason == "already_configured"
    assert flow.checked == []


def test_external_flow_allows_the_same_broker_with_another_topic(monkeypatch):
    entries = [
        existing_entry(
            **{CONF_BROKER_MODE: "external", CONF_SUBSCRIBE: DEFAULT_TOPIC, CONF_HOST: "broker.local", CONF_PORT: 1883}
        )
    ]
    flow = make_flow(entries, monkeypatch=monkeypatch)
    start_external(flow, topic="other/topic")
    assert run(flow.async_step_external_broker(dict(EXTERNAL)))["type"] == FlowResultType.CREATE_ENTRY


# ------------------------------ the connection test ----------------------------


class FakePaho:
    """paho.Client stand-in that answers a connect with a CONNACK return code."""

    return_code: int | None = 0
    connect_error: Exception | None = None

    def __init__(self, *args, **kwargs):
        self.on_connect = None
        self.client_id = kwargs.get("client_id")
        self.calls: list[str] = []

    def username_pw_set(self, *args):
        pass

    def tls_set_context(self, ctx):
        pass

    def connect(self, host, port, keepalive=60):
        self.calls.append("connect")
        if self.connect_error:
            raise self.connect_error

    def loop_start(self):
        self.calls.append("loop_start")
        if self.return_code is not None:
            self.on_connect(self, None, {}, self.return_code)

    def loop_stop(self):
        self.calls.append("loop_stop")

    def disconnect(self):
        self.calls.append("disconnect")


@pytest.fixture
def fake_paho(monkeypatch):
    class Client(FakePaho):
        pass

    created: list[FakePaho] = []

    def factory(*args, **kwargs):
        client = Client(*args, **kwargs)
        created.append(client)
        return client

    monkeypatch.setattr(mqtt_client.paho, "Client", factory)
    Client.created = created
    return Client


def check(data=None):
    return config_flow._check_external_broker(
        SimpleNamespace(), {CONF_HOST: "broker.local", CONF_PORT: 1883, **(data or {})}
    )


def test_connection_test_succeeds_when_the_broker_accepts(fake_paho):
    assert check() is None
    client = fake_paho.created[0]
    assert client.calls == ["connect", "loop_start", "disconnect", "loop_stop"]
    # Never the client ID of a running connection
    assert client.client_id.startswith("tibber-pulse-mqtt-test-")


@pytest.mark.parametrize(
    ("return_code", "expected"),
    [(4, "invalid_auth"), (5, "invalid_auth"), (3, "cannot_connect"), (1, "cannot_connect")],
)
def test_connection_test_maps_connack_codes(fake_paho, return_code, expected):
    fake_paho.return_code = return_code
    assert check() == expected


@pytest.mark.parametrize(
    "error",
    [ConnectionRefusedError("refused"), TimeoutError("timeout"), ssl.SSLError("bad certificate")],
)
def test_connection_test_reports_unreachable_brokers(fake_paho, error):
    fake_paho.connect_error = error
    assert check() == "cannot_connect"


def test_connection_test_reports_an_unexpected_error_as_unknown(fake_paho, caplog):
    fake_paho.connect_error = RuntimeError("unexpected")
    assert check() == "unknown"
    assert "Unexpected error while testing the external MQTT broker" in caplog.text


def test_connection_test_rejects_invalid_settings(fake_paho):
    assert check({CONF_HOST: "  "}) == "cannot_connect"
    assert check({CONF_PORT: 70000}) == "cannot_connect"


def test_connection_test_times_out_when_the_broker_never_answers(fake_paho):
    fake_paho.return_code = None
    client = mqtt_client.ExternalMQTTClient(
        hass=SimpleNamespace(), host="broker.local", port=1883, topic="t", cb=lambda *_: None
    )
    with pytest.raises(TimeoutError):
        client.check_connection(timeout=0.01)
    assert "disconnect" in fake_paho.created[-1].calls
    assert "loop_stop" in fake_paho.created[-1].calls


# --------------------------------- setup errors --------------------------------


def make_hub(cfg, dispatcher=None):
    hub = coordinator.TibberLocalHub.__new__(coordinator.TibberLocalHub)
    hub.hass = FakeHass()
    hub.cfg = cfg
    hub.dispatcher = dispatcher or SimpleNamespace(async_start=_noop)
    hub._ha_mqtt = None
    hub._ext_mqtt = None
    return hub


async def _noop():
    return None


def test_setup_is_retried_when_ha_mqtt_is_unavailable(monkeypatch):
    async def unavailable(_hass):
        return False

    monkeypatch.setattr(mqtt_client.ha_mqtt, "async_wait_for_mqtt_client", unavailable)
    hub = make_hub({CONF_BROKER_MODE: "homeassistant", CONF_SUBSCRIBE: DEFAULT_TOPIC})
    with pytest.raises(ConfigEntryNotReady) as raised:
        run(hub.async_start())
    assert raised.value.translation_key == "ha_mqtt_unavailable"


class FailingClient:
    error: Exception = OSError("down")

    def __init__(self, **kwargs):
        pass

    def start(self):
        raise self.error


@pytest.mark.parametrize(
    ("error", "expected", "key"),
    [
        (ConnectionRefusedError("refused"), ConfigEntryNotReady, "broker_unreachable"),
        (OSError("no route to host"), ConfigEntryNotReady, "broker_unreachable"),
        (TimeoutError("timeout"), ConfigEntryNotReady, "broker_no_answer"),
        (mqtt_client.BrokerAuthError("rc=5"), ConfigEntryAuthFailed, "broker_login_rejected"),
        (ValueError("MQTT host is empty"), ConfigEntryError, "broker_invalid_settings"),
        (ssl.SSLError("bad certificate"), ConfigEntryError, "broker_tls_error"),
    ],
)
def test_external_broker_errors_become_setup_errors(monkeypatch, error, expected, key):
    FailingClient.error = error
    monkeypatch.setattr(coordinator, "ExternalMQTTClient", FailingClient)
    hub = make_hub({CONF_BROKER_MODE: "external", CONF_HOST: "broker.local"})
    with pytest.raises(expected) as raised:
        run(hub.async_start())
    # A refused login is not retried but starts the reauthentication
    assert type(raised.value) is expected
    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == key
    assert hub._ext_mqtt is None


def test_failed_start_stops_the_hub_before_home_assistant_retries(monkeypatch):
    class Hub:
        stopped = False

        def __init__(self, hass, entry):
            pass

        async def async_start(self):
            raise ConfigEntryNotReady("down")

        async def async_stop(self):
            Hub.stopped = True

    monkeypatch.setattr(coordinator, "TibberLocalHub", Hub)

    async def keep_log_level(_hass, _enable_debug):
        """The real one changes the logger level for every later test."""

    monkeypatch.setattr(integration, "_apply_component_logging", keep_log_level)
    hass = FakeHass()
    hass.http = SimpleNamespace(register_view=lambda view: None)
    hass.services = SimpleNamespace(has_service=lambda *args: False)
    entry = SimpleNamespace(
        entry_id="e1",
        data={},
        options={},
        add_update_listener=lambda listener: (lambda: None),
        async_on_unload=lambda callback: None,
    )
    with pytest.raises(ConfigEntryNotReady):
        run(async_setup_entry(hass, entry))
    assert Hub.stopped


# ------------------------------- initial forms ---------------------------------


def test_the_flow_starts_with_the_user_form_and_the_external_forms(monkeypatch):
    flow = make_flow(monkeypatch=monkeypatch)
    assert run(flow.async_step_user())["step_id"] == "user"
    start_external(flow)
    assert run(flow.async_step_external_broker())["step_id"] == "external_broker"
    assert run(flow.async_step_external_tls())["step_id"] == "external_tls"


# -------------------------------- options flow ---------------------------------


def make_options_flow(**data):
    entry = SimpleNamespace(
        entry_id="e1",
        data={
            CONF_BROKER_MODE: "homeassistant",
            CONF_SUBSCRIBE: DEFAULT_TOPIC,
            "debug_log_component": True,
            "log_missed_base64": True,
            "log_obis": True,
            "save_raw_data": False,
            **data,
        },
        options={},
    )
    flow = TibberLocalConfigFlow.async_get_options_flow(entry)
    flow.hass = FakeHass()
    flow.hass.config_entries = SimpleNamespace(async_entries=lambda *a, **k: [entry])
    return flow


def defaults(result):
    return {str(key): key.default() for key in result["data_schema"].schema if callable(getattr(key, "default", None))}


def test_options_flow_starts_with_the_current_settings():
    result = run(make_options_flow().async_step_init())
    assert result["step_id"] == "init"
    assert defaults(result)[CONF_SUBSCRIBE] == DEFAULT_TOPIC
    assert defaults(result)["debug_log_component"] is True


def test_options_flow_saves_ha_mqtt_settings_and_turns_dependent_debug_flags_off():
    flow = make_options_flow()
    result = run(flow.async_step_init({**user_input(topic="new/topic"), "debug_log_component": False}))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_SUBSCRIBE] == "new/topic"
    assert result["data"]["log_obis"] is False
    assert result["data"]["log_missed_base64"] is False


def test_options_flow_walks_through_the_external_broker_and_tls_steps():
    flow = make_options_flow(**{CONF_HOST: "old.local", "username": "me", "password": "secret", CONF_TLS: True})
    assert run(flow.async_step_init(user_input("external")))["step_id"] == "external_broker_options"
    form = run(flow.async_step_external_broker_options())
    assert defaults(form)[CONF_HOST] == "old.local"
    result = run(
        flow.async_step_external_broker_options(
            {CONF_HOST: "new.local", CONF_PORT: 8883, "username": "me", "password": "", CONF_TLS: True}
        )
    )
    assert result["step_id"] == "external_tls_options"
    assert defaults(run(flow.async_step_external_tls_options()))["tls_version"] == "tlsv1.2"
    result = run(flow.async_step_external_tls_options({"tls_version": "tlsv1.3", "tls_insecure": False}))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_HOST] == "new.local"
    assert result["data"]["password"] == "secret", "an empty password field keeps the stored one"
    assert result["data"]["tls_version"] == "tlsv1.3"


def test_options_flow_without_tls_ends_after_the_broker_step_and_drops_an_unset_password():
    flow = make_options_flow(**{CONF_HOST: "old.local"})
    run(flow.async_step_init(user_input("external")))
    result = run(
        flow.async_step_external_broker_options(
            {CONF_HOST: "new.local", CONF_PORT: 1883, "password": "", CONF_TLS: False}
        )
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert "password" not in result["data"]


# ------------------------------ overlapping topics -----------------------------


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ("tibber-pulse-+/publish", "tibber-pulse-12345/publish", True),
        ("tibber-pulse-12345/publish", "tibber-pulse-+/publish", True),
        ("tibber-pulse-+/publish", "tibber-pulse-+/publish", True),
        ("+/publish", "tibber-pulse-12345/publish", True),
        ("tibber/#", "tibber/pulse/publish", True),
        ("tibber/#", "tibber", True),
        ("tibber-pulse-12345/publish", "tibber-pulse-12345/publish", True),
        ("tibber-pulse-12345/publish", "tibber-pulse-67890/publish", False),
        ("tibber-pulse-+/publish", "other-12345/publish", False),
        ("tibber-pulse-+/publish", "tibber-pulse-12345/update", False),
        ("tibber/publish", "tibber/publish/extra", False),
    ],
)
def test_topics_overlap(first, second, expected):
    assert mqtt_client.topics_overlap(first, second) is expected
    assert mqtt_client.topics_overlap(second, first) is expected


def test_ha_mqtt_flow_aborts_when_a_wildcard_topic_already_covers_the_new_one(monkeypatch):
    entries = [existing_entry(**{CONF_BROKER_MODE: "homeassistant", CONF_SUBSCRIBE: "tibber-pulse-+/publish"})]
    flow = make_flow(entries, monkeypatch=monkeypatch)
    with pytest.raises(AbortFlow) as err:
        run(flow.async_step_user(user_input(topic="tibber-pulse-12345/publish")))
    assert err.value.reason == "already_configured"


def test_ha_mqtt_flow_aborts_when_the_new_topic_covers_an_existing_one(monkeypatch):
    entries = [existing_entry(**{CONF_BROKER_MODE: "homeassistant", CONF_SUBSCRIBE: "tibber-pulse-12345/publish"})]
    flow = make_flow(entries, monkeypatch=monkeypatch)
    with pytest.raises(AbortFlow):
        run(flow.async_step_user(user_input(topic="tibber-pulse-+/publish")))


def test_ha_mqtt_flow_uses_options_when_comparing_topics(monkeypatch):
    old = existing_entry(**{CONF_BROKER_MODE: "homeassistant", CONF_SUBSCRIBE: "other/topic"})
    old.options = {CONF_SUBSCRIBE: "tibber-pulse-+/publish"}
    flow = make_flow([old], monkeypatch=monkeypatch)
    with pytest.raises(AbortFlow):
        run(flow.async_step_user(user_input(topic="tibber-pulse-12345/publish")))


def test_overlap_is_only_checked_against_the_same_broker(monkeypatch):
    entries = [
        existing_entry(**{CONF_BROKER_MODE: "external", CONF_SUBSCRIBE: "tibber-pulse-+/publish", CONF_HOST: "a", CONF_PORT: 1883})
    ]
    flow = make_flow(entries, monkeypatch=monkeypatch)
    # Home Assistant's MQTT broker is a different broker than the external one
    result = run(flow.async_step_user(user_input(topic="tibber-pulse-12345/publish")))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    # Same mode but another host is another broker too
    flow = make_flow(entries, monkeypatch=monkeypatch)
    start_external(flow, "tibber-pulse-12345/publish")
    result = run(flow.async_step_external_broker({**EXTERNAL, CONF_HOST: "b"}))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    # Same host and port: overlap
    flow = make_flow(entries, monkeypatch=monkeypatch)
    start_external(flow, "tibber-pulse-12345/publish")
    with pytest.raises(AbortFlow):
        run(flow.async_step_external_broker({**EXTERNAL, CONF_HOST: "A"}))


def options_flow_with_other_entry(other, **data):
    flow = make_options_flow(**data)
    flow.hass.config_entries = SimpleNamespace(async_entries=lambda *a, **k: [flow.entry, other])
    return flow


def test_options_flow_rejects_a_topic_that_overlaps_another_entry():
    other = existing_entry(**{CONF_BROKER_MODE: "homeassistant", CONF_SUBSCRIBE: "tibber-pulse-+/publish"})
    other.entry_id = "other"
    flow = options_flow_with_other_entry(other, **{CONF_SUBSCRIBE: "unrelated/topic"})
    result = run(flow.async_step_init(user_input(topic="tibber-pulse-12345/publish")))
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "init"
    assert result["errors"] == {"base": "topic_overlap"}
    assert defaults(result)[CONF_SUBSCRIBE] == "tibber-pulse-12345/publish"  # the input is kept
    # Another topic is accepted
    result = run(flow.async_step_init(user_input(topic="somewhere/else")))
    assert result["type"] == FlowResultType.CREATE_ENTRY


def test_options_flow_does_not_compare_an_entry_with_itself():
    flow = options_flow_with_other_entry(
        existing_entry(**{CONF_BROKER_MODE: "external", CONF_SUBSCRIBE: "x", CONF_HOST: "h", CONF_PORT: 1}),
        **{CONF_SUBSCRIBE: "tibber-pulse-+/publish"},
    )
    result = run(flow.async_step_init(user_input(topic="tibber-pulse-12345/publish")))
    assert result["type"] == FlowResultType.CREATE_ENTRY


def test_options_flow_rejects_an_overlapping_topic_on_the_same_external_broker():
    other = existing_entry(
        **{CONF_BROKER_MODE: "external", CONF_SUBSCRIBE: "tibber-pulse-+/publish", CONF_HOST: "broker.local", CONF_PORT: 1883}
    )
    other.entry_id = "other"
    flow = options_flow_with_other_entry(other, **{CONF_HOST: "old.local", CONF_PORT: 1883})
    assert run(flow.async_step_init(user_input("external", "tibber-pulse-12345/publish")))["step_id"] == "external_broker_options"
    result = run(flow.async_step_external_broker_options({**EXTERNAL, "password": ""}))
    assert result["step_id"] == "external_broker_options"
    assert result["errors"] == {"base": "topic_overlap"}
    assert defaults(result)[CONF_HOST] == "broker.local"
    result = run(flow.async_step_external_broker_options({**EXTERNAL, CONF_HOST: "elsewhere.local", "password": ""}))
    assert result["type"] == FlowResultType.CREATE_ENTRY


def test_ignored_entries_do_not_block_a_topic():
    ignored = existing_entry()
    ignored.source = "ignore"
    flow = make_flow([ignored], monkeypatch=pytest.MonkeyPatch())
    assert run(flow.async_step_user(user_input()))["type"] == FlowResultType.CREATE_ENTRY
