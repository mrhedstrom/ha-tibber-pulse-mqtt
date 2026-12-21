from __future__ import annotations

import os
import re
import ssl
import threading
import logging
from typing import Callable, Optional, Pattern
from homeassistant.core import HomeAssistant
from homeassistant.components import mqtt as ha_mqtt
from homeassistant.exceptions import ConfigEntryNotReady
import paho.mqtt.client as paho

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# How long to wait for the broker to accept or refuse a connection (CONNACK).
BROKER_ANSWER_TIMEOUT = 10.0

# CONNACK return codes for a bad user name or password, and for not authorized
CONNACK_AUTH_FAILED = (4, 5)


class BrokerAuthError(Exception):
    """The broker refused the user name or password."""

MessageCallback = Callable[[str, bytes], None]  # topic, payload


# ------------------------------
# Helpers for extended '+' logic
# ------------------------------

def _has_extended_plus(topic: str) -> bool:
    """Return True if any topic level contains '+' not equal to '+' (i.e., embedded '+')."""
    for level in topic.split('/'):
        if '+' in level and level != '+':
            return True
    return False


def _derive_subscribe_topic(pattern: str) -> str:
    """
    Transform an extended '+' pattern into a valid MQTT subscribe topic.

    Rule:
    - If a level contains '+' and that level != '+', replace that entire level with '+'.
      e.g., 'tibber-pulse-+/update' -> '+/update'
    - Otherwise, keep each level as-is.
    """
    levels = pattern.split('/')
    sub_levels = []
    for lvl in levels:
        if '+' in lvl and lvl != '+':
            sub_levels.append('+')
        else:
            sub_levels.append(lvl)
    return '/'.join(sub_levels)


def _compile_topic_regex(pattern: str) -> Pattern:
    """
    Compile a regex from a topic pattern that may contain:
    - Standard MQTT '+' level wildcard (match any single level).
    - Extended embedded '+' inside a level (treated as [^/]+ at each '+' position).
    - Standard MQTT '#' (if present as a full level, treated as '.*' in regex).

    The resulting regex matches full topics (anchored).
    """
    regex_parts = []
    levels = pattern.split('/')
    has_hash = False

    for i, lvl in enumerate(levels):
        if lvl == '+':
            # Standard single-level wildcard
            regex_parts.append(r'[^/]+')
        elif lvl == '#':
            # Multi-level wildcard; normally only valid as the last level
            regex_parts.append(r'.*')
            has_hash = True
            # If '#' is not the last level, broker would reject, but our regex still tolerates it.
        elif '+' in lvl:
            # Extended embedded '+': treat each '+' as [^/]+ inside this level
            # Build by escaping the literal chunks and joining with [^/]+
            chunks = lvl.split('+')
            escaped = [re.escape(c) for c in chunks]
            # If pattern starts/ends with '+', we still require non-empty for each '+'
            part = r'[^/]+'.join(escaped)
            regex_parts.append(part)
        else:
            # Literal level
            regex_parts.append(re.escape(lvl))

    # Anchor regex; if '#' present, '.*' will consume tail anyway
    regex_str = '^' + '/'.join(regex_parts) + '$'
    return re.compile(regex_str)


def topics_overlap(first: str, second: str) -> bool:
    """Return True if some topic can match both subscription patterns.

    Understands the standard wildcards ('+' and '#') and the embedded '+' this
    integration supports. Two patterns that both have an embedded '+' in the same
    level count as overlapping, since proving otherwise is not worth the effort.
    """
    levels_a = first.split('/')
    levels_b = second.split('/')
    for level_a, level_b in zip(levels_a, levels_b):
        if level_a == '#' or level_b == '#':
            return True
        if level_a == '+' or level_b == '+' or level_a == level_b:
            continue
        plus_a = '+' in level_a
        plus_b = '+' in level_b
        if plus_a and plus_b:
            continue
        if plus_a and _compile_topic_regex(level_a).match(level_b):
            continue
        if plus_b and _compile_topic_regex(level_b).match(level_a):
            continue
        return False
    if len(levels_a) == len(levels_b):
        return True
    longer = levels_a if len(levels_a) > len(levels_b) else levels_b
    # 'a/#' also matches 'a', and a '#' right after the shorter pattern matches the rest
    return longer[min(len(levels_a), len(levels_b))] == '#' and len(longer) == min(len(levels_a), len(levels_b)) + 1


def _payload_to_bytes(payload) -> bytes:
    """Normalize payload to bytes."""
    return payload if isinstance(payload, (bytes, bytearray)) else str(payload).encode()


def _debug_log_rx(prefix: str, topic: str, payload: bytes, enabled: bool):
    """Log a compact RX line if debug is enabled."""
    if enabled:
        head = payload[:16].hex()
        _LOGGER.debug("[%s] RX topic=%s len=%d head=%s", prefix, topic, len(payload), head)


class HAMQTTBridge:
    """Subscribe via Home Assistant's MQTT integration with extended '+' support."""

    def __init__(self, hass: HomeAssistant):
        self.hass = hass
        self._unsubs = []
        self._debug = _LOGGER.isEnabledFor(logging.DEBUG)

    async def async_subscribe(self, topic: str, cb: MessageCallback):
        """
        Subscribe with support for embedded '+':
        - If the topic contains an embedded '+', subscribe to a derived topic with '+' as the whole level.
        - Filter messages locally to ensure they match the original pattern.
        """
        if not await ha_mqtt.async_wait_for_mqtt_client(self.hass):
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN, translation_key="ha_mqtt_unavailable"
            )

        needs_filter = _has_extended_plus(topic)
        subscribe_topic = _derive_subscribe_topic(topic) if needs_filter else topic
        filter_regex = _compile_topic_regex(topic) if needs_filter else None

        async def _wrapped(msg):
            if filter_regex and not filter_regex.match(msg.topic):
                if self._debug:
                    _LOGGER.debug("[HA MQTT] Filtered topic (no match): wanted=%s got=%s", topic, msg.topic)
                return

            payload = _payload_to_bytes(msg.payload)
            _debug_log_rx("HA MQTT", msg.topic, payload, self._debug)

            try:
                cb(msg.topic, payload)
            except Exception as e:
                _LOGGER.exception("Callback error: %s", e)

        unsub = await ha_mqtt.async_subscribe(self.hass, subscribe_topic, _wrapped, qos=1, encoding=None)
        self._unsubs.append(unsub)

    async def async_publish(
        self, topic: str, payload: bytes, *, qos: int = 1, retain: bool = False
    ) -> None:
        """Publish raw bytes through Home Assistant's MQTT integration."""
        await ha_mqtt.async_publish(self.hass, topic, payload, qos, retain, encoding=None)

    async def async_stop(self):
        for u in self._unsubs:
            u()
        self._unsubs.clear()


class ExternalMQTTClient:
    """Own paho client in a background thread with extended '+' support."""

    def __init__(
        self,
        hass,
        host: str,
        port: int,
        topic: str,
        cb: MessageCallback,
        username: Optional[str] = None,
        password: Optional[str] = None,
        client_id: Optional[str] = None,
        tls: bool = False,
        cafile: Optional[str] = None,
        certfile: Optional[str] = None,
        keyfile: Optional[str] = None,
        tls_insecure: bool = False,
        tls_version: str = "tlsv1.2",
        on_connection: Optional[Callable[[bool], None]] = None,
        on_auth_failed: Optional[Callable[[], None]] = None,
    ):
        self.hass = hass
        # Called on the event loop when the connection comes or goes, and when the
        # broker refuses the user name or password.
        self._on_connection = on_connection
        self._on_auth_failed = on_auth_failed
        self.host, self.port = host, port
        self.topic = topic
        self.cb = cb
        self.username, self.password = username, password
        self.client_id = client_id or f"tibber-pulse-mqtt-{os.getpid()}"
        self.tls = tls
        self.cafile, self.certfile, self.keyfile = cafile, certfile, keyfile
        self.tls_insecure = tls_insecure
        self.tls_version = tls_version
        self._debug = _LOGGER.isEnabledFor(logging.DEBUG)

        # Prepare extended '+' handling for paho client:
        # - If topic contains embedded '+', subscribe to a broadened topic and filter locally.
        self._needs_filter = _has_extended_plus(self.topic)
        self._subscribe_topic = _derive_subscribe_topic(self.topic) if self._needs_filter else self.topic
        self._filter_regex = _compile_topic_regex(self.topic) if self._needs_filter else None

        self._client = paho.Client(client_id=self.client_id)
        # The broker's first answer is handled by start(); later ones go to the hub.
        self._first_answer = threading.Event()
        self._first_return_code: Optional[int] = None
        if self.username:
            self._client.username_pw_set(self.username, self.password)
        if self.tls:
            ctx = ssl.create_default_context(cafile=self.cafile) if self.cafile else ssl.create_default_context()
            if self.certfile and self.keyfile:
                ctx.load_cert_chain(certfile=self.certfile, keyfile=self.keyfile)
            if self.tls_version == "tlsv1.2":
                ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            elif self.tls_version == "tlsv1.3":
                ctx.minimum_version = ssl.TLSVersion.TLSv1_3
            if self.tls_insecure:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            self._client.tls_set_context(ctx)

        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message
        self._thread: Optional[threading.Thread] = None

    def _notify(self, callback: Optional[Callable[..., None]], *args) -> None:
        """Run a callback on the event loop; paho calls us from its own thread."""
        if callback is None:
            return
        try:
            self.hass.loop.call_soon_threadsafe(callback, *args)
        except RuntimeError:
            pass  # the loop is closed, Home Assistant is stopping

    def _on_connect(self, client, userdata, flags, rc, properties=None):
        code = int(rc)
        # start() waits for the first answer and raises if it is a refusal, so the hub
        # is only told about the answers after that.
        first = not self._first_answer.is_set()
        if first:
            self._first_return_code = code
            self._first_answer.set()
        if code != 0:
            # Every reconnect attempt ends here while the broker refuses; the hub logs
            # the lost connection and a refused login once.
            _LOGGER.debug("[Ext MQTT] The broker refused the connection (rc=%s)", code)
            if not first:
                self._notify(self._on_connection, False)
                if code in CONNACK_AUTH_FAILED:
                    self._notify(self._on_auth_failed)
            return
        _LOGGER.debug("[Ext MQTT] Connected, subscribing to %s (derived=%s)",
                     self.topic, self._subscribe_topic)
        client.subscribe(self._subscribe_topic, qos=1)
        if not first:
            self._notify(self._on_connection, True)

    def _on_disconnect(self, client, userdata, *args):
        self._notify(self._on_connection, False)

    def _on_message(self, client, userdata, msg):
        if self._filter_regex and not self._filter_regex.match(msg.topic):
            if self._debug:
                _LOGGER.debug("[Ext MQTT] Filtered topic (no match): wanted=%s got=%s", self.topic, msg.topic)
            return

        payload = _payload_to_bytes(msg.payload)
        _debug_log_rx("Ext MQTT", msg.topic, payload, self._debug)

        try:
            self.hass.loop.call_soon_threadsafe(
                    self._dispatch,
                    msg.topic,
                    payload,
                )
        except Exception as e:
            _LOGGER.exception("Callback error: %s", e)

    def _dispatch(self, topic, payload):
        self.cb(topic, payload)

    async def async_publish(
        self, topic: str, payload: bytes, *, qos: int = 1, retain: bool = False
    ) -> None:
        """Publish raw bytes through the external broker client.

        paho's publish() is thread-safe and does not block, so it can be called
        directly from the event loop.
        """
        result = self._client.publish(topic, payload, qos=qos, retain=retain)
        if result.rc != paho.MQTT_ERR_SUCCESS:
            raise ConnectionError(f"External MQTT publish failed (rc={result.rc})")

    def _endpoint(self) -> tuple[str, int]:
        """Return the validated (host, port) of the broker."""
        if self.host is None:
            raise ValueError("MQTT host is None")

        try:
            host = str(self.host).strip()
        except Exception:
            raise ValueError(f"Invalid MQTT host: {self.host!r}")

        if not host:
            raise ValueError("MQTT host is empty")

        if not isinstance(self.port, (int, float, str)):
            raise ValueError(f"Invalid MQTT port type: {self.port!r}")

        try:
            port = int(self.port)
        except (TypeError, ValueError):
            raise ValueError(f"Invalid MQTT port value: {self.port!r}")

        if not (1 <= port <= 65535):
            raise ValueError(f"MQTT port out of range: {port}")

        return host, port

    def start(self, timeout: float = BROKER_ANSWER_TIMEOUT) -> None:
        """Connect and wait until the broker accepts the connection.

        Blocking, so run it in the executor. Raises ValueError for invalid settings,
        OSError when the broker cannot be reached, refuses the connection
        (ConnectionRefusedError) or does not answer in time (TimeoutError), and
        BrokerAuthError when it refuses the user name or password. The client is
        stopped before any of these is raised. Once connected, paho reconnects by
        itself and the hub is told when the connection comes or goes.
        """
        host, port = self._endpoint()
        self._client.connect(host, port, keepalive=60)
        self._thread = threading.Thread(target=self._client.loop_forever, daemon=True)
        self._thread.start()
        try:
            if not self._first_answer.wait(timeout):
                raise TimeoutError(f"No answer from the MQTT broker within {timeout:.0f} s")
            code = self._first_return_code
            if code in CONNACK_AUTH_FAILED:
                raise BrokerAuthError(f"The broker refused the user name or password (rc={code})")
            if code != 0:
                raise ConnectionRefusedError(f"The broker refused the connection (rc={code})")
        except BaseException:
            self.stop()
            raise

    def check_connection(self, timeout: float = BROKER_ANSWER_TIMEOUT) -> int:
        """Connect once and return the broker's CONNACK return code (0 means accepted).

        Blocking, so run it in the executor. It is meant for a client that is thrown
        away afterwards: it replaces the connect callback and does not subscribe.
        Raises ValueError for invalid settings and OSError (TimeoutError included) when
        the broker cannot be reached.
        """
        host, port = self._endpoint()
        answered = threading.Event()
        outcome: dict[str, int] = {}

        def _on_connect(client, userdata, flags, rc, properties=None):
            outcome["rc"] = int(rc)
            answered.set()

        self._client.on_connect = _on_connect
        self._client.connect(host, port, keepalive=60)
        self._client.loop_start()
        try:
            if not answered.wait(timeout):
                raise TimeoutError(f"No answer from the MQTT broker within {timeout:.0f} s")
            return outcome["rc"]
        finally:
            try:
                self._client.disconnect()
            finally:
                self._client.loop_stop()

    def stop(self):
        try:
            self._client.disconnect()
        finally:
            if self._thread:
                self._thread.join(timeout=5)