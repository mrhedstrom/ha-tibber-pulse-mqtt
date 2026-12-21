"""Tests for the MQTT clients: Home Assistant bridge, external client and topic helpers."""
from __future__ import annotations

import logging
import ssl
from types import SimpleNamespace

import pytest

from custom_components.tibber_pulse_mqtt import mqtt_client
from tests.cloud_helpers import run, write_credentials


# ------------------------------- topic helpers --------------------------------


def test_the_topic_regex_handles_single_and_multi_level_wildcards():
    assert mqtt_client._compile_topic_regex("a/+/c").match("a/b/c")
    assert not mqtt_client._compile_topic_regex("a/+/c").match("a/b/d")
    assert mqtt_client._compile_topic_regex("a/#").match("a/b/c")
    assert mqtt_client._compile_topic_regex("tibber-pulse-+/publish").match("tibber-pulse-123/publish")


def test_payloads_become_bytes():
    assert mqtt_client._payload_to_bytes(b"ab") == b"ab"
    assert mqtt_client._payload_to_bytes(bytearray(b"ab")) == bytearray(b"ab")
    assert mqtt_client._payload_to_bytes("ab") == b"ab"


def test_received_messages_are_logged_in_debug_only(caplog):
    with caplog.at_level(logging.DEBUG, logger=mqtt_client.__name__):
        mqtt_client._debug_log_rx("X", "t", b"\x01\x02", False)
        assert caplog.text == ""
        mqtt_client._debug_log_rx("X", "t", b"\x01\x02", True)
    assert "[X] RX topic=t len=2 head=0102" in caplog.text


# --------------------------------- HA bridge ----------------------------------


class Msg:
    def __init__(self, topic, payload) -> None:
        self.topic, self.payload = topic, payload


@pytest.fixture
def ha_calls(monkeypatch):
    calls = SimpleNamespace(subscribed=[], published=[], unsubscribed=[], wrapped=None)

    async def ready(hass):
        return True

    async def subscribe(hass, topic, wrapped, qos=0, encoding="utf-8"):
        calls.subscribed.append((topic, qos, encoding))
        calls.wrapped = wrapped
        return lambda: calls.unsubscribed.append(topic)

    async def publish(hass, topic, payload, qos, retain, encoding=None):
        calls.published.append((topic, payload, qos, retain, encoding))

    monkeypatch.setattr(mqtt_client.ha_mqtt, "async_wait_for_mqtt_client", ready)
    monkeypatch.setattr(mqtt_client.ha_mqtt, "async_subscribe", subscribe)
    monkeypatch.setattr(mqtt_client.ha_mqtt, "async_publish", publish)
    return calls


def test_the_bridge_hands_messages_to_the_callback(ha_calls):
    received = []
    bridge = mqtt_client.HAMQTTBridge(SimpleNamespace())
    run(bridge.async_subscribe("tibber-pulse-abc/publish", lambda t, p: received.append((t, p))))
    assert ha_calls.subscribed == [("tibber-pulse-abc/publish", 1, None)]

    run(ha_calls.wrapped(Msg("tibber-pulse-abc/publish", b"\x01")))
    run(ha_calls.wrapped(Msg("tibber-pulse-abc/publish", "text")))
    assert received == [("tibber-pulse-abc/publish", b"\x01"), ("tibber-pulse-abc/publish", b"text")]


def test_an_embedded_plus_subscribes_broadly_and_filters_locally(ha_calls):
    received = []
    bridge = mqtt_client.HAMQTTBridge(SimpleNamespace())
    bridge._debug = True
    run(bridge.async_subscribe("tibber-pulse-+/publish", lambda t, p: received.append(t)))
    assert ha_calls.subscribed[0][0] == mqtt_client._derive_subscribe_topic("tibber-pulse-+/publish")

    run(ha_calls.wrapped(Msg("tibber-pulse-abc/publish", b"x")))
    run(ha_calls.wrapped(Msg("other-device/publish", b"x")))
    assert received == ["tibber-pulse-abc/publish"]


def test_a_failing_callback_does_not_stop_the_bridge(ha_calls, caplog):
    def broken(topic, payload):
        raise RuntimeError("boom")

    bridge = mqtt_client.HAMQTTBridge(SimpleNamespace())
    run(bridge.async_subscribe("t", broken))
    with caplog.at_level(logging.ERROR, logger=mqtt_client.__name__):
        run(ha_calls.wrapped(Msg("t", b"x")))
    assert "Callback error" in caplog.text


def test_the_bridge_publishes_raw_bytes_and_unsubscribes(ha_calls):
    bridge = mqtt_client.HAMQTTBridge(SimpleNamespace())
    run(bridge.async_subscribe("t", lambda t, p: None))
    run(bridge.async_publish("t/receive", b"\x00\xff", qos=1, retain=True))
    assert ha_calls.published == [("t/receive", b"\x00\xff", 1, True, None)]

    run(bridge.async_stop())
    assert ha_calls.unsubscribed == ["t"]
    run(bridge.async_stop())
    assert ha_calls.unsubscribed == ["t"]


# ------------------------------- external client ------------------------------


class PahoStub:
    # The CONNACK return code the broker answers with when the loop starts (None: no answer)
    connack: int | None = 0

    def __init__(self, client_id=None, **kwargs) -> None:
        self.client_id = client_id
        self.calls: list = []
        self.credentials = None
        self.context = None
        self.publish_rc = 0

    def username_pw_set(self, username, password) -> None:
        self.credentials = (username, password)

    def tls_set_context(self, context) -> None:
        self.context = context

    def connect(self, host, port, keepalive=60) -> None:
        self.calls.append(("connect", host, port, keepalive))

    def loop_forever(self) -> None:
        self.calls.append("loop_forever")
        if self.connack is not None:
            self.on_connect(self, None, {}, self.connack)

    def subscribe(self, topic, qos=0) -> None:
        self.calls.append(("subscribe", topic, qos))

    def disconnect(self) -> None:
        self.calls.append("disconnect")

    def publish(self, topic, payload, qos=0, retain=False):
        self.calls.append(("publish", topic, payload, qos, retain))
        return SimpleNamespace(rc=self.publish_rc)


@pytest.fixture
def paho_stub(monkeypatch):
    clients: list[PahoStub] = []

    def factory(*args, **kwargs):
        clients.append(PahoStub(*args, **kwargs))
        return clients[-1]

    monkeypatch.setattr(mqtt_client.paho, "Client", factory)
    return clients


class LoopStub:
    def __init__(self) -> None:
        self.scheduled: list = []

    def call_soon_threadsafe(self, func, *args) -> None:
        self.scheduled.append((func, args))


def make_client(**kwargs):
    kwargs.setdefault("hass", SimpleNamespace(loop=LoopStub()))
    kwargs.setdefault("host", "broker.local")
    kwargs.setdefault("port", 1883)
    kwargs.setdefault("topic", "tibber-pulse-abc/publish")
    kwargs.setdefault("cb", lambda topic, payload: None)
    return mqtt_client.ExternalMQTTClient(**kwargs)


def test_credentials_are_given_to_the_client(paho_stub):
    make_client(username="user", password="secret", client_id="my-client")
    assert paho_stub[0].credentials == ("user", "secret")
    assert paho_stub[0].client_id == "my-client"


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("tlsv1.2", ssl.TLSVersion.TLSv1_2),
        ("tlsv1.3", ssl.TLSVersion.TLSv1_3),
    ],
)
def test_tls_uses_the_chosen_minimum_version(paho_stub, tmp_path, version, expected):
    cert, key = write_credentials(tmp_path)
    make_client(tls=True, tls_version=version, cafile=str(cert), certfile=str(cert), keyfile=str(key))
    context = paho_stub[0].context
    assert context.minimum_version == expected
    assert context.verify_mode == ssl.CERT_REQUIRED


def test_tls_without_a_ca_file_uses_the_system_certificates(paho_stub):
    make_client(tls=True, tls_version="default")
    assert paho_stub[0].context.verify_mode == ssl.CERT_REQUIRED


def test_insecure_tls_turns_certificate_checks_off(paho_stub):
    make_client(tls=True, tls_insecure=True)
    context = paho_stub[0].context
    assert context.verify_mode == ssl.CERT_NONE and context.check_hostname is False


def test_messages_are_handed_to_the_event_loop(paho_stub):
    client = make_client()
    client._on_message(None, None, Msg("tibber-pulse-abc/publish", "text"))
    func, args = client.hass.loop.scheduled[0]
    assert (func, args) == (client._dispatch, ("tibber-pulse-abc/publish", b"text"))


def test_dispatching_calls_the_callback():
    received = []
    client = mqtt_client.ExternalMQTTClient.__new__(mqtt_client.ExternalMQTTClient)
    client.cb = lambda topic, payload: received.append((topic, payload))
    client._dispatch("t", b"x")
    assert received == [("t", b"x")]


def test_other_topics_are_filtered_when_the_subscription_is_broad(paho_stub):
    client = make_client(topic="tibber-pulse-+/publish")
    client._debug = True
    client._on_message(None, None, Msg("tibber-pulse-abc/publish", b"x"))
    client._on_message(None, None, Msg("other/publish", b"x"))
    assert len(client.hass.loop.scheduled) == 1


def test_a_closed_loop_is_logged_when_a_message_arrives(paho_stub, caplog):
    client = make_client()

    def closed(func, *args):
        raise RuntimeError("loop closed")

    client.hass.loop.call_soon_threadsafe = closed
    with caplog.at_level(logging.ERROR, logger=mqtt_client.__name__):
        client._on_message(None, None, Msg("t", b"x"))
    assert "Callback error" in caplog.text


def test_publishing_fails_loudly_when_the_broker_refuses(paho_stub):
    client = make_client()
    run(client.async_publish("t/receive", b"x", qos=1, retain=False))
    assert paho_stub[0].calls[-1] == ("publish", "t/receive", b"x", 1, False)

    paho_stub[0].publish_rc = 4
    with pytest.raises(ConnectionError):
        run(client.async_publish("t/receive", b"x"))


class Unprintable:
    def __str__(self) -> str:
        raise RuntimeError("no text")


@pytest.mark.parametrize(
    ("host", "port"),
    [
        (None, 1883),
        (Unprintable(), 1883),
        ("  ", 1883),
        ("broker", object()),
        ("broker", "abc"),
        ("broker", 0),
        ("broker", 65536),
    ],
)
def test_invalid_endpoints_are_rejected(paho_stub, host, port):
    client = make_client(host=host, port=port)
    with pytest.raises(ValueError):
        client.start()


def test_start_connects_and_stop_waits_for_the_thread(paho_stub):
    client = make_client(host=" broker.local ", port="1884")
    client.start()
    client._thread.join(timeout=5)
    assert ("connect", "broker.local", 1884, 60) in paho_stub[0].calls
    assert ("subscribe", client._subscribe_topic, 1) in paho_stub[0].calls
    assert "disconnect" not in paho_stub[0].calls

    client.stop()
    assert "disconnect" in paho_stub[0].calls


@pytest.mark.parametrize(
    ("connack", "error"),
    [
        (4, mqtt_client.BrokerAuthError),
        (5, mqtt_client.BrokerAuthError),
        (3, ConnectionRefusedError),
        (None, TimeoutError),
    ],
)
def test_start_waits_for_the_broker_and_stops_when_it_refuses(paho_stub, monkeypatch, connack, error):
    monkeypatch.setattr(PahoStub, "connack", connack)
    events = []
    loop = SimpleNamespace(call_soon_threadsafe=lambda fn, *args: events.append(fn))
    client = make_client(hass=SimpleNamespace(loop=loop), on_connection=lambda connected: None)
    with pytest.raises(error):
        client.start(timeout=0.2)
    # The client is stopped, and the hub only hears about it through the error
    assert paho_stub[0].calls[-1] == "disconnect"
    assert not client._thread.is_alive()
    assert events == []


def test_the_default_wait_for_the_broker_is_ten_seconds():
    assert mqtt_client.BROKER_ANSWER_TIMEOUT == 10.0


def test_stop_before_start_only_disconnects(paho_stub):
    client = make_client()
    client.stop()
    assert paho_stub[0].calls == ["disconnect"]
