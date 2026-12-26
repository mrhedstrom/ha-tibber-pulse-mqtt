from __future__ import annotations

import asyncio
import logging
import re
import ssl
from datetime import datetime, timedelta
from typing import Callable

from homeassistant.components import mqtt as ha_mqtt
from homeassistant.core import HomeAssistant, callback
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import *
from .mqtt_client import BROKER_ANSWER_TIMEOUT, BrokerAuthError, HAMQTTBridge, ExternalMQTTClient
from .dispatcher import TibberDispatcher
from .cloud_certs import credentials_dir, credentials_root, remove_orphaned_credentials
from .cloud_forwarder import (
    CloudForwarder,
    CloudForwardingConfig,
    config_from_subentry,
    receive_topic_for,
)
from .util.status import status_int
from .cloud_issues import (
    BATCHING_OFF_NOTICE_TIME,
    CloudIssueReporter,
    async_clear_pulse_discovered,
    async_clear_pulse_no_answer,
    async_remove_orphaned_issues,
    async_remove_stale_issues,
    async_report_pulse_discovered,
    async_report_pulse_no_answer,
)

_LOGGER = logging.getLogger(__name__)

CERTIFICATE_CHECK_INTERVAL = timedelta(hours=24)

# Asking a Pulse for its STATUS on the topic it listens on. Two answers in a row, each
# within the window, confirm the topic: the periodic STATUS comes every 120 seconds, so
# two of them cannot both fall inside the windows. "Unknown command 'status'" repeats our
# own command, so one such answer confirms the topic too. The pause is needed since a Pulse
# does not answer a request sent right after its previous answer.
STATUS_COMMAND = b"status"
STATUS_REQUESTS = 2
STATUS_REPLY_TIMEOUT = 5  # seconds per request
STATUS_REQUEST_PAUSE = 1  # second from an answer to the next request
UNKNOWN_COMMAND = "Debug: Unknown command '{command}'"
UNKNOWN_STATUS_COMMAND = UNKNOWN_COMMAND.format(command="status")

# Changing a setting. The Pulse answers at once with a text or JSON. If the answer does not
# come, for example since a firmware words it differently, STATUS is asked for instead. An
# automation may wait for the change, so both together take 2 seconds at most.
COMMAND_ANSWER_TIMEOUT = 1  # second, for the answer and then for STATUS
BATCHING_ANSWER = "Debug: Meter data batching:{value}"
COMPRESSION_ANSWER = "Debug: Data compression:{value}"  # followed by " (rebooting ...)"
# The end of a pause is worked out from the seconds left in each STATUS. Smaller differences
# than this come from the delivery and do not change it.
PAUSE_END_TOLERANCE = timedelta(seconds=10)

# Tibber's own topic naming. Messages on such a topic come from a Pulse, so it can be
# asked for its status before its first STATUS. Any other topic is only asked once its
# STATUS shows that it is a Pulse: with a wide subscription such as "#" the hub also sees
# other devices, which must never get our commands.
_PULSE_PUBLISH_TOPIC = re.compile(r"^tibber-pulse-[^/+#]+/publish$")

class TibberLocalHub:
    def __init__(self, hass: HomeAssistant, entry: TibberPulseConfigEntry):
        self.hass = hass
        self.entry = entry
        self.cfg = {**entry.data, **entry.options}
        self.dispatcher = TibberDispatcher(hass, entry)
        self._ha_mqtt: HAMQTTBridge | None = None
        self._ext_mqtt: ExternalMQTTClient | None = None
        self._forwarders: dict[str, CloudForwarder] = {}  # keyed by Pulse ID
        self._cloud_states: dict[str, str] = {}
        self._cloud_disabled: set[str] = set()  # forwardings switched off by the user
        self._cloud_listeners: list[Callable[[str], None]] = []
        self._reporters: dict[str, CloudIssueReporter] = {}
        # Pulse ID -> since when batching has been off while its forwarding is switched on
        self._batching_off_since: dict[str, datetime] = {}
        self._cloud_store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.cloud_forwarding")
        self._unsub_certificate_check: Callable[[], None] | None = None
        # Futures of running STATUS requests, keyed by ("pulse", Pulse ID) or, before the
        # Pulse's first STATUS, by ("topic", publish topic). See async_request_status.
        self._status_waiters: dict[tuple[str, str], list[asyncio.Future[bool]]] = {}
        # Running changes of a setting: Pulse ID -> (command, answer that confirms it, whether
        # STATUS confirms it, future). The future gives True when the Pulse confirms the
        # command, False when it does not know it.
        self._command_waiters: dict[
            str, list[tuple[str, str | bool, Callable[[], bool], asyncio.Future[bool]]]
        ] = {}
        self._batching_pauses: dict[str, int] = {}  # Pulse ID -> minutes, set by the user
        self._paused_until: dict[str, datetime] = {}  # Pulse ID -> end of its batching pause
        # Pulse ID -> compression sent to a Pulse that is restarting, until its next STATUS
        self._compression_pending: dict[str, bool] = {}
        self._status_refreshes: set[str] = set()  # Pulses about to be asked for a fresh STATUS
        # Detecting the receive topic of each Pulse, once per receive topic and start
        self._seen_topics: set[str] = set()
        self._probes: dict[str, StatusReply | None] = {}  # receive topic -> reply, None while asking
        self._probe_tasks: set[asyncio.Task] = set()
        self._receive_replies: dict[str, StatusReply] = {}  # Pulse ID -> reply on its receive topic
        # Entities that send commands to a Pulse, see async_add_pulse_listener
        self._pulse_listeners: list[Callable[[str | None], None]] = []
        # Topics Pulses listen on. What is published there is never meter data, so it
        # does not reach the dispatcher when the subscription happens to cover it.
        self._receive_topics: set[str] = set()
        self.sensor_manager = None  # set by sensor.py
        self._unsub_ha_stop = None  # type: Optional[callable]
        self._unsub_broker_status: Callable[[], None] | None = None
        # Whether the MQTT broker connection is up; the sensors follow it
        self.broker_connected = True
        # A refused login is logged once, until the broker accepts the connection again
        self._auth_failure_logged = False

    async def async_start(self):
        # Start dispatcher first so workers/lifecycle are ready
        await self.dispatcher.async_start()

        topic = self.cfg.get(CONF_SUBSCRIBE, DEFAULT_TOPIC)

        if self.cfg.get(CONF_BROKER_MODE) == "homeassistant":
            self._ha_mqtt = HAMQTTBridge(self.hass)
            await self._ha_mqtt.async_subscribe(topic, self._on_mqtt_message)
            self._unsub_broker_status = ha_mqtt.async_subscribe_connection_status(
                self.hass, self._on_broker_connection
            )
            _LOGGER.info("Tibber Pulse MQTT listening via HA MQTT on %s", topic)
        else:
            def _connect() -> ExternalMQTTClient:
                """Build (reads TLS files) and start the client; blocking, so run in the executor."""
                client = ExternalMQTTClient(
                    hass=self.hass,
                    host=self.cfg.get(CONF_HOST, "127.0.0.1"),
                    port=self.cfg.get(CONF_PORT, DEFAULT_PORT),
                    topic=topic,
                    cb=self._on_mqtt_message,
                    username=self.cfg.get(CONF_USERNAME),
                    password=self.cfg.get(CONF_PASSWORD),
                    client_id=self.cfg.get(CONF_CLIENT_ID),
                    tls=self.cfg.get(CONF_TLS, False),
                    cafile=self.cfg.get(CONF_CAFILE),
                    certfile=self.cfg.get(CONF_CERTFILE),
                    keyfile=self.cfg.get(CONF_KEYFILE),
                    tls_insecure=self.cfg.get(CONF_TLS_INSECURE, False),
                    tls_version=self.cfg.get(CONF_TLS_VERSION, "tlsv1.2"),
                    on_connection=self._on_broker_connection,
                    on_auth_failed=self._on_broker_auth_failed,
                )
                client.start()
                return client

            host = str(self.cfg.get(CONF_HOST, "127.0.0.1"))
            port = str(self.cfg.get(CONF_PORT, DEFAULT_PORT))
            try:
                # Waits until the broker accepts the connection, see ExternalMQTTClient.start
                self._ext_mqtt = await self.hass.async_add_executor_job(_connect)
            except BrokerAuthError as err:
                # Home Assistant starts the reauthentication flow
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN,
                    translation_key="broker_login_rejected",
                    translation_placeholders={"host": host, "port": port},
                ) from err
            except ValueError as err:
                raise ConfigEntryError(
                    translation_domain=DOMAIN,
                    translation_key="broker_invalid_settings",
                    translation_placeholders={"error": str(err)},
                ) from err
            except ssl.SSLError as err:
                raise ConfigEntryError(
                    translation_domain=DOMAIN,
                    translation_key="broker_tls_error",
                    translation_placeholders={"error": str(err)},
                ) from err
            except TimeoutError as err:
                raise ConfigEntryNotReady(
                    translation_domain=DOMAIN,
                    translation_key="broker_no_answer",
                    translation_placeholders={
                        "host": host,
                        "port": port,
                        "timeout": f"{BROKER_ANSWER_TIMEOUT:.0f}",
                    },
                ) from err
            except OSError as err:
                raise ConfigEntryNotReady(
                    translation_domain=DOMAIN,
                    translation_key="broker_unreachable",
                    translation_placeholders={"host": host, "port": port, "error": str(err)},
                ) from err
            _LOGGER.info(
                "Tibber Pulse MQTT listening via External MQTT on %s:%s topic=%s",
                self.cfg.get(CONF_HOST, "127.0.0.1"),
                self.cfg.get(CONF_PORT, DEFAULT_PORT),
                topic
            )

        self.dispatcher.on_pulse_discovered = self._on_pulse_discovered
        self.dispatcher.on_status = self._on_pulse_status
        self.dispatcher.on_pulse_text = self._on_pulse_text
        self.dispatcher.on_batching_answer = self._on_batching_answer
        for subentry in self.entry.get_subentries_of_type(SUBENTRY_TYPE_PULSE_SETTINGS):
            if subentry.data.get(CONF_PULSE_RECEIVE_TOPIC):
                self._receive_topics.add(subentry.data[CONF_PULSE_RECEIVE_TOPIC])
            # The user has set the topic, so the offer to set it is no longer needed
            async_clear_pulse_no_answer(self.hass, subentry.data.get(CONF_PULSE_ID))
        await self._async_start_cloud_forwarders()

        # Robust HA-stop listener (NOT listen_once). We self-unsubscribe on first fire.
        # Must be async so HA schedules it on the event loop (sync listeners run in executor).
        async def _on_ha_stop(_):
            if self._unsub_ha_stop is not None:
                try:
                    self._unsub_ha_stop()
                except Exception:
                    pass
                self._unsub_ha_stop = None
            await self.async_stop()

        self._unsub_ha_stop = self.hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, _on_ha_stop)

        # Unload callback should be an ASYNC FUNCTION so HA can create the Task itself
        async def _on_unload_async():
            await self.async_stop()

        self.entry.async_on_unload(_on_unload_async)

    async def _async_start_cloud_forwarders(self) -> None:
        """Start Tibber Cloud forwarding for every configured Pulse."""
        # Credentials of removed forwardings are deleted; every hub entry counts so
        # one entry never cleans up another's files.
        in_use = {
            subentry.data.get(CONF_PULSE_ID)
            for entry in self.hass.config_entries.async_entries(DOMAIN)
            for subentry in entry.get_subentries_of_type(SUBENTRY_TYPE_CLOUD_FORWARDING)
        }
        await self.hass.async_add_executor_job(
            remove_orphaned_credentials, credentials_root(self.hass.config.path), in_use
        )
        async_remove_stale_issues(self.hass, self.entry)
        async_remove_orphaned_issues(self.hass)

        stored = await self._cloud_store.async_load() or {}
        self._cloud_disabled = set(stored.get("disabled", []))
        await self._async_load_batching_off(stored.get("batching_off_since", {}))

        for subentry in self.entry.get_subentries_of_type(SUBENTRY_TYPE_CLOUD_FORWARDING):
            pulse_id = subentry.data.get(CONF_PULSE_ID)
            async_clear_pulse_discovered(self.hass, pulse_id)
            if pulse_id in self._cloud_disabled:
                self._cloud_states[pulse_id] = CLOUD_STATE_DISABLED
                continue
            try:
                config = self.forwarding_config(subentry)
            except (KeyError, TypeError, ValueError) as err:
                _LOGGER.warning(
                    "Skipping Tibber Cloud forwarding %s, its stored settings are invalid (%s)",
                    subentry.title,
                    err,
                )
                continue
            await self.async_add_forwarder(config)

        await self.async_check_certificates()
        self._unsub_certificate_check = async_track_time_interval(
            self.hass, self._async_certificate_check_due, CERTIFICATE_CHECK_INTERVAL
        )

    async def _async_load_batching_off(self, stored: dict[str, str]) -> None:
        """Restore since when batching is off, except for forwardings removed since then."""
        self._batching_off_since = {
            pulse_id: since
            for pulse_id, value in stored.items()
            if self._subentry_for(pulse_id) is not None
            and (since := dt_util.parse_datetime(value)) is not None
        }
        if len(self._batching_off_since) != len(stored):
            await self._async_save_cloud_store()

    async def _async_save_cloud_store(self) -> None:
        data: dict[str, list[str] | dict[str, str]] = {"disabled": sorted(self._cloud_disabled)}
        if self._batching_off_since:
            data["batching_off_since"] = {
                pulse_id: since.isoformat()
                for pulse_id, since in self._batching_off_since.items()
            }
        await self._cloud_store.async_save(data)

    # ----------------------------- Tibber Cloud state ----------------------------

    def cloud_state(self, pulse_id: str) -> str:
        """Return the connection state of a Pulse's forwarding."""
        return self._cloud_states.get(pulse_id, CLOUD_STATE_DISABLED)

    def cloud_enabled(self, pulse_id: str) -> bool:
        """Return False when the user switched the forwarding off."""
        return pulse_id not in self._cloud_disabled

    def async_add_cloud_listener(self, listener: Callable[[str], None]) -> Callable[[], None]:
        """Call ``listener(pulse_id)`` when a forwarding changes. Returns the unsubscribe."""
        self._cloud_listeners.append(listener)

        def _unsubscribe() -> None:
            if listener in self._cloud_listeners:
                self._cloud_listeners.remove(listener)

        return _unsubscribe

    def _notify_cloud_listeners(self, pulse_id: str) -> None:
        for listener in tuple(self._cloud_listeners):
            try:
                listener(pulse_id)
            except Exception:
                _LOGGER.exception("Tibber Cloud listener failed")

    def _subentry_for(self, pulse_id: str):
        return next(
            (
                subentry
                for subentry in self.entry.get_subentries_of_type(SUBENTRY_TYPE_CLOUD_FORWARDING)
                if subentry.data.get(CONF_PULSE_ID) == pulse_id
            ),
            None,
        )

    def pulse_receive_topic(self, pulse_id: str) -> str | None:
        """The topic set in the Pulse's settings subentry, or None if it has none."""
        return next(
            (
                subentry.data.get(CONF_PULSE_RECEIVE_TOPIC) or None
                for subentry in self.entry.get_subentries_of_type(SUBENTRY_TYPE_PULSE_SETTINGS)
                if subentry.data.get(CONF_PULSE_ID) == pulse_id
            ),
            None,
        )

    def forwarding_config(self, subentry) -> CloudForwardingConfig:
        """The forwarder configuration of a forwarding subentry, with the Pulse's receive topic."""
        return config_from_subentry(
            self.hass.config.path,
            subentry,
            self.pulse_receive_topic(subentry.data.get(CONF_PULSE_ID)),
        )

    def _reporter_for(self, pulse_id: str) -> CloudIssueReporter | None:
        reporter = self._reporters.get(pulse_id)
        if reporter is None:
            subentry = self._subentry_for(pulse_id)
            if subentry is None:
                return None
            reporter = self._reporters[pulse_id] = CloudIssueReporter(
                self.hass, self.entry.entry_id, subentry.subentry_id, pulse_id
            )
        return reporter

    @callback
    def _on_cloud_state(self, pulse_id: str, state: str) -> None:
        self._cloud_states[pulse_id] = state
        reporter = self._reporter_for(pulse_id)
        if reporter is not None:
            reporter.on_state(state)
        self._notify_cloud_listeners(pulse_id)

    async def async_set_cloud_enabled(self, pulse_id: str, enabled: bool) -> None:
        """Switch a forwarding on or off. The choice survives restarts and reloads."""
        subentry = self._subentry_for(pulse_id)
        if subentry is None:
            raise ValueError(f"No Tibber Cloud forwarding for Pulse {pulse_id}")
        if enabled:
            config = self.forwarding_config(subentry)
            self._cloud_disabled.discard(pulse_id)
        else:
            self._cloud_disabled.add(pulse_id)
            self._clear_batching_off(pulse_id)
        await self._async_save_cloud_store()

        if enabled:
            await self.async_add_forwarder(config)
        else:
            await self.async_remove_forwarder(pulse_id)
        self._notify_cloud_listeners(pulse_id)

    @callback
    def _check_batching_off(self, pulse_id: str) -> None:
        """A STATUS arrived: report batching that has been off for long during forwarding.

        A pause does not count, since it ends by itself. Neither does the connection to
        Tibber Cloud, only whether the forwarding is switched on.
        """
        reporter = self._reporter_for(pulse_id)
        if (
            reporter is None
            or not self.cloud_enabled(pulse_id)
            or self.batching_mode(pulse_id) is not BatchingMode.DISABLED
        ):
            self._clear_batching_off(pulse_id)
            return
        now = dt_util.utcnow()
        since = self._batching_off_since.get(pulse_id)
        if since is None:
            self._batching_off_since[pulse_id] = now
            self.hass.async_create_task(self._async_save_cloud_store())
        elif now - since >= BATCHING_OFF_NOTICE_TIME:
            reporter.report_batching_off()

    @callback
    def _clear_batching_off(self, pulse_id: str) -> None:
        """Batching is on or paused, or the forwarding is off: start over and drop the notice."""
        if self._batching_off_since.pop(pulse_id, None) is not None:
            self.hass.async_create_task(self._async_save_cloud_store())
        reporter = self._reporter_for(pulse_id)
        if reporter is not None:
            reporter.clear_batching_off()

    async def async_reset_cloud_connection(self, pulse_id: str) -> None:
        """Restart a forwarding and forget earlier connection drops (after removing a bridge)."""
        reporter = self._reporter_for(pulse_id)
        if reporter is not None:
            reporter.clear_unstable()
        subentry = self._subentry_for(pulse_id)
        if subentry is not None and self.cloud_enabled(pulse_id):
            await self.async_add_forwarder(self.forwarding_config(subentry))

    async def async_check_certificates(self) -> None:
        """Report certificates that cannot be read, have expired or expire soon."""
        for subentry in self.entry.get_subentries_of_type(SUBENTRY_TYPE_CLOUD_FORWARDING):
            pulse_id = subentry.data.get(CONF_PULSE_ID)
            reporter = self._reporter_for(pulse_id)
            try:
                directory = credentials_dir(self.hass.config.path, pulse_id)
            except ValueError:
                continue
            if reporter is not None:
                await reporter.async_check_certificate(directory / "cert.pem")

    async def _async_certificate_check_due(self, _now: datetime) -> None:
        await self.async_check_certificates()

    @callback
    def _on_broker_connection(self, connected: bool) -> None:
        """The MQTT broker connection came or went. Log it once per change."""
        if connected:
            self._auth_failure_logged = False
        if connected == self.broker_connected:
            return
        self.broker_connected = connected
        if connected:
            _LOGGER.info("Tibber Pulse MQTT is connected to the MQTT broker again")
        else:
            _LOGGER.info(
                "Tibber Pulse MQTT lost the connection to the MQTT broker, so the sensors are "
                "unavailable until it is back"
            )
        if self.sensor_manager is not None:
            self.sensor_manager.set_broker_connected(connected)

    @callback
    def _on_broker_auth_failed(self) -> None:
        """The external broker refused the user name or password: ask the user for new ones.

        paho tries again and again, so this runs at every attempt. Home Assistant starts
        only one reauthentication; the log gets one line until the login works again.
        """
        if not self._auth_failure_logged:
            self._auth_failure_logged = True
            _LOGGER.error("The external MQTT broker rejected the user name or password")
        self.entry.async_start_reauth(self.hass)

    @callback
    def _on_pulse_discovered(self, pulse_id: str, topic: str) -> None:
        """Offer forwarding for a Pulse that has none. An ignored offer stays ignored."""
        if self._subentry_for(pulse_id) is not None:
            async_clear_pulse_discovered(self.hass, pulse_id)
            return
        try:
            receive_topic_for(topic)
            credentials_dir(self.hass.config.path, pulse_id)
        except ValueError:
            return  # forwarding cannot be built from this topic or ID
        async_report_pulse_discovered(self.hass, self.entry.entry_id, pulse_id, topic)

    def _on_mqtt_message(self, topic: str, payload: bytes) -> None:
        """Hand every local message to the cloud forwarders, then to the dispatcher."""
        for forwarder in tuple(self._forwarders.values()):
            try:
                forwarder.forward_upstream(topic, payload)
            except Exception:
                _LOGGER.exception("Tibber Cloud forwarding failed")
        if topic in self._receive_topics:
            return  # a command to a Pulse (ours or Tibber Cloud's), not meter data
        if topic not in self._seen_topics:
            self._seen_topics.add(topic)
            pulse_id = self._forwarded_pulse(topic)
            if pulse_id is not None or _PULSE_PUBLISH_TOPIC.match(topic):
                self._start_probe(pulse_id, topic)
        self.dispatcher.on_mqtt_message(topic, payload)

    async def _async_publish_local(self, topic: str, payload: bytes) -> None:
        """Publish a message (from the cloud) on the local broker."""
        if self._ha_mqtt is not None:
            await self._ha_mqtt.async_publish(topic, payload)
        elif self._ext_mqtt is not None:
            await self._ext_mqtt.async_publish(topic, payload)
        else:
            raise ConnectionError("Local MQTT is not running")

    async def async_add_forwarder(self, config: CloudForwardingConfig) -> CloudForwarder:
        """Start forwarding one Pulse to Tibber Cloud, replacing any previous setup."""
        await self.async_remove_forwarder(config.pulse_id)
        forwarder = CloudForwarder(
            self.hass, config, self._async_publish_local, self._on_cloud_state
        )
        self._forwarders[config.pulse_id] = forwarder
        self._receive_topics.add(config.local_receive_topic)
        await forwarder.async_start()
        return forwarder

    # ------------------------------ Pulse commands -------------------------------

    async def async_request_status(
        self, pulse_id: str | None, topic: str, *, publish_topic: str | None = None
    ) -> StatusReply:
        """Ask a Pulse for its STATUS on ``topic``, twice, and say how it answered.

        ANSWERED: both requests got a STATUS. UNKNOWN_COMMAND: the Pulse answered
        "Debug: Unknown command 'status'", so it listens on the topic but its firmware
        lacks the command; this is returned at once. NO_ANSWER otherwise.

        The answer is the STATUS of ``pulse_id``. Before the Pulse's first STATUS its ID
        is unknown: then pass None and its ``publish_topic``, where the answer arrives.

        A Pulse that does not answer is normal (it may be offline), so this never
        raises: a timeout, a failed publish or a lost broker connection gives
        NO_ANSWER, and nothing is logged above debug level.
        """
        key = ("pulse", pulse_id) if pulse_id else ("topic", publish_topic)
        if key[1] is None:
            return StatusReply.NO_ANSWER
        pulse = pulse_id or publish_topic
        self._receive_topics.add(topic)
        loop = asyncio.get_running_loop()
        for attempt in range(1, STATUS_REQUESTS + 1):
            if attempt > 1:
                await asyncio.sleep(STATUS_REQUEST_PAUSE)
            future: asyncio.Future[bool] = loop.create_future()
            waiters = self._status_waiters.setdefault(key, [])
            waiters.append(future)
            started = loop.time()
            try:
                await self._async_publish_local(topic, STATUS_COMMAND)
                answered = await asyncio.wait_for(future, STATUS_REPLY_TIMEOUT)
            except TimeoutError:
                _LOGGER.debug(
                    "Pulse %s did not answer status request %d on %s within %d seconds",
                    pulse, attempt, topic, STATUS_REPLY_TIMEOUT,
                )
                return StatusReply.NO_ANSWER
            except Exception as err:  # noqa: BLE001 - a failed request only means "no answer"
                _LOGGER.debug(
                    "Could not ask Pulse %s for its status on %s (%s: %s)",
                    pulse, topic, type(err).__name__, err,
                )
                return StatusReply.NO_ANSWER
            finally:
                if future in waiters:
                    waiters.remove(future)
                if not waiters:
                    self._status_waiters.pop(key, None)
            if not answered:
                _LOGGER.debug(
                    "Pulse %s listens on %s but does not know the status command", pulse, topic
                )
                return StatusReply.UNKNOWN_COMMAND
            _LOGGER.debug(
                "Pulse %s answered status request %d on %s after %.1f seconds",
                pulse, attempt, topic, loop.time() - started,
            )
        return StatusReply.ANSWERED

    async def async_send_command(self, pulse_id: str, command: str) -> None:
        """Publish a command on the Pulse's receive topic. Never retained: the broker
        would send a retained command again every time the Pulse connects."""
        try:
            if not self.broker_connected:
                # The client would keep the message and send it whenever the broker is back
                raise ConnectionError("not connected to the MQTT broker")
            publish_topic = self.dispatcher.discovered_pulses.get(pulse_id, {}).get("topic", "")
            topic = self._expected_receive_topic(pulse_id, publish_topic)
            if topic is None:
                raise ValueError("the topic the Pulse listens on is not known")
            await self._async_publish_local(topic, command.encode("utf-8"))
        except Exception as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="pulse_command_failed",
                translation_placeholders={
                    "pulse_id": pulse_id,
                    "command": command,
                    "error": str(err),
                },
            ) from err

    def batching_mode(self, pulse_id: str) -> BatchingMode | None:
        """The batching mode in the latest STATUS, or None if the Pulse does not report it."""
        status = self.dispatcher.discovered_pulses.get(pulse_id, {}).get("status")
        setting = status_int(status, STATUS_BATCHING)
        if setting is None:
            return None
        if setting == 0:
            return BatchingMode.DISABLED
        paused = (status_int(status, STATUS_BATCHING_PAUSE) or 0) > 0
        return BatchingMode.PAUSED if paused else BatchingMode.ENABLED

    def batching_paused_until(self, pulse_id: str) -> datetime | None:
        """When the current pause ends by the latest STATUS, or None if there is no pause."""
        return self._paused_until.get(pulse_id)

    def _update_pause_end(self, pulse_id: str) -> None:
        """A STATUS arrived just now: it has the seconds left of a pause."""
        if self.batching_mode(pulse_id) is not BatchingMode.PAUSED:
            self._paused_until.pop(pulse_id, None)
            return
        status = self.dispatcher.discovered_pulses[pulse_id]["status"]
        left = timedelta(seconds=status_int(status, STATUS_BATCHING_PAUSE))
        end = (dt_util.utcnow() + left).replace(microsecond=0)
        known = self._paused_until.get(pulse_id)
        if known is None or abs(end - known) > PAUSE_END_TOLERANCE:
            self._paused_until[pulse_id] = end

    def batching_pause(self, pulse_id: str) -> int:
        """Minutes a pause lasts that is started here."""
        return self._batching_pauses.get(pulse_id, DEFAULT_BATCHING_PAUSE)

    def set_batching_pause(self, pulse_id: str, minutes: int) -> None:
        self._batching_pauses[pulse_id] = min(max(minutes, MIN_BATCHING_PAUSE), MAX_BATCHING_PAUSE)

    async def async_set_batching(self, pulse_id: str, mode: BatchingMode) -> None:
        """Turn batching on or off, or pause it, and wait until the Pulse confirms it.

        Raises a translated error if it does not. Turning it on or off takes two seconds at
        most, since automations wait for it.
        """
        current = self.batching_mode(pulse_id)

        def _shown() -> bool:
            return self.batching_mode(pulse_id) is mode

        if mode is BatchingMode.PAUSED:
            if current is BatchingMode.DISABLED:
                # Only batching that is turned on can be paused
                # A Pulse may drop a command sent together with another, so STATUS waits
                self._status_refreshes.add(pulse_id)
                try:
                    await self._async_confirmed_command(
                        pulse_id, "mdb:1", BATCHING_ANSWER.format(value=1),
                        lambda: self.batching_mode(pulse_id) is BatchingMode.ENABLED,
                    )
                    await asyncio.sleep(STATUS_REQUEST_PAUSE)
                finally:
                    self._status_refreshes.discard(pulse_id)
            seconds = self.batching_pause(pulse_id) * 60
            await self._async_confirmed_command(pulse_id, f"batching_disable {seconds}", False, _shown)
        elif mode is BatchingMode.ENABLED and current is BatchingMode.PAUSED:
            await self._async_confirmed_command(pulse_id, "batching_enable", True, _shown)
        else:
            value = int(mode is BatchingMode.ENABLED)
            await self._async_confirmed_command(
                pulse_id, f"mdb:{value}", BATCHING_ANSWER.format(value=value), _shown
            )
        if mode is not BatchingMode.DISABLED:
            self._clear_batching_off(pulse_id)

    def compression(self, pulse_id: str) -> bool | None:
        """Whether batched data is compressed by the latest STATUS, or None if not reported."""
        status = self.dispatcher.discovered_pulses.get(pulse_id, {}).get("status")
        setting = status_int(status, STATUS_COMPRESSION)
        return None if setting is None else setting != 0

    async def async_set_compression(self, pulse_id: str, enabled: bool) -> None:
        """Turn compression on or off, which restarts the Pulse, and wait until it confirms it.

        The Pulse restarts also when the value is already set, so nothing is sent then, nor
        while it restarts to set that value.
        """
        if self._compression_pending.get(pulse_id, self.compression(pulse_id)) is enabled:
            return
        value = int(enabled)
        self._compression_pending[pulse_id] = enabled
        try:
            await self._async_confirmed_command(
                pulse_id,
                f"compression:{value}",
                COMPRESSION_ANSWER.format(value=value),
                lambda: self.compression(pulse_id) is enabled,
            )
        except BaseException:
            self._compression_pending.pop(pulse_id, None)
            raise

    async def _async_confirmed_command(
        self, pulse_id: str, command: str, answer: str | bool, shown: Callable[[], bool]
    ) -> None:
        """Send a command and wait until the Pulse gives ``answer`` or ``shown`` says that its
        STATUS has the new setting."""
        future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        waiter = (command, answer, shown, future)
        self._command_waiters.setdefault(pulse_id, []).append(waiter)
        try:
            await self.async_send_command(pulse_id, command)
            await asyncio.wait([future], timeout=COMMAND_ANSWER_TIMEOUT)
            if not future.done():
                if self._receive_replies.get(pulse_id) is StatusReply.ANSWERED:
                    await self.async_send_command(pulse_id, STATUS_COMMAND.decode())
                await asyncio.wait([future], timeout=COMMAND_ANSWER_TIMEOUT)
        finally:
            waiters = self._command_waiters[pulse_id]
            waiters.remove(waiter)
            if not waiters:
                del self._command_waiters[pulse_id]
        if not future.done():
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="pulse_command_not_confirmed",
                translation_placeholders={"pulse_id": pulse_id, "command": command},
            )
        if not future.result():
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="pulse_command_unknown",
                translation_placeholders={"pulse_id": pulse_id, "command": command},
            )

    def _confirm_command(self, pulse_id: str, answer: str | bool) -> None:
        for _command, expected, _shown, future in self._command_waiters.get(pulse_id, ()):
            if expected == answer and not future.done():
                future.set_result(True)

    @callback
    def _on_batching_answer(self, pulse_id: str, answer: str | bool) -> None:
        """A Pulse answered a batching command: ours, the Tibber app's or one sent by hand.

        The entities show what STATUS says, so a fresh one is asked for.
        """
        self._confirm_command(pulse_id, answer)
        if (
            self._receive_replies.get(pulse_id) is not StatusReply.ANSWERED
            or pulse_id in self._status_refreshes
        ):
            return
        self._status_refreshes.add(pulse_id)
        task = self.hass.async_create_background_task(
            self._async_refresh_status(pulse_id), name=f"tibber_pulse_status:{pulse_id}"
        )
        self._probe_tasks.add(task)
        task.add_done_callback(self._probe_tasks.discard)

    async def _async_refresh_status(self, pulse_id: str) -> None:
        """Ask for STATUS after an answer. If it fails, the periodic one comes later."""
        try:
            await asyncio.sleep(STATUS_REQUEST_PAUSE)
        finally:
            # An answer from now on may be newer than this STATUS, so it gets its own
            self._status_refreshes.discard(pulse_id)
        try:
            await self.async_send_command(pulse_id, STATUS_COMMAND.decode())
        except HomeAssistantError as err:
            _LOGGER.debug("Could not ask Pulse %s for its status (%s)", pulse_id, err.__cause__)

    def _resolve_command_waiters(self, pulse_id: str, unknown_text: str | None = None) -> None:
        """STATUS arrived, or a text that may say that the Pulse does not know a command."""
        for command, _answer, shown, future in self._command_waiters.get(pulse_id, ()):
            if future.done():
                continue
            if unknown_text is not None:
                if unknown_text == UNKNOWN_COMMAND.format(command=command):
                    future.set_result(False)
            # Another value is no refusal: the STATUS may be older than the command
            elif shown():
                future.set_result(True)

    def accepts_commands(self, pulse_id: str) -> bool:
        """True while the Pulse can be sent commands: it has answered on its receive topic
        since the start, still sends data, and the broker is connected."""
        return (
            self._receive_replies.get(pulse_id) in TOPIC_CONFIRMED
            and self.broker_connected
            and (self.sensor_manager is None or self.sensor_manager.is_available(pulse_id))
        )

    @callback
    def async_add_pulse_listener(
        self, listener: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Call ``listener(pulse_id)`` when a Pulse sent STATUS, answered on its receive topic,
        was forgotten or changed availability; None means all. Returns the unsubscribe."""
        self._pulse_listeners.append(listener)

        def _unsubscribe() -> None:
            if listener in self._pulse_listeners:
                self._pulse_listeners.remove(listener)

        return _unsubscribe

    @callback
    def notify_pulse_listeners(self, pulse_id: str | None) -> None:
        for listener in tuple(self._pulse_listeners):
            try:
                listener(pulse_id)
            except Exception:
                _LOGGER.exception("Pulse listener failed")

    def _resolve_status_waiters(self, pulse_id: str | None, topic: str, answered: bool) -> None:
        keys = [("topic", topic)] + ([("pulse", pulse_id)] if pulse_id else [])
        for key in keys:
            for future in self._status_waiters.get(key, ()):
                if not future.done():
                    future.set_result(answered)

    @callback
    def _on_pulse_status(self, pulse_id: str, topic: str) -> None:
        """A Pulse sent STATUS: it answers running requests, and is asked if it was not."""
        self._resolve_status_waiters(pulse_id, topic, True)
        self._update_pause_end(pulse_id)
        self._check_batching_off(pulse_id)
        self._compression_pending.pop(pulse_id, None)
        self._resolve_command_waiters(pulse_id)
        self._start_probe(pulse_id, topic)
        self.notify_pulse_listeners(pulse_id)

    @callback
    def _on_pulse_text(self, pulse_id: str | None, topic: str, text: str) -> None:
        """A Pulse sent a Debug text; it may answer a command, or say that it does not know it."""
        if text == UNKNOWN_STATUS_COMMAND:
            self._resolve_status_waiters(pulse_id, topic, False)
        if pulse_id is not None:
            self._resolve_command_waiters(pulse_id, text)
            if text.startswith(BATCHING_ANSWER.format(value="")):
                self._on_batching_answer(pulse_id, text)
            for value in (0, 1):
                answer = COMPRESSION_ANSWER.format(value=value)
                if text.startswith(answer):
                    self._confirm_command(pulse_id, answer)

    # ------------------------- detecting the receive topic -----------------------

    def receive_topic_reply(self, pulse_id: str) -> StatusReply | None:
        """How a Pulse answered on its receive topic since the start; None if not asked yet."""
        return self._receive_replies.get(pulse_id)

    def _forwarded_pulse(self, publish_topic: str) -> str | None:
        """The Pulse whose Tibber Cloud forwarding uses this publish topic, if any."""
        return next(
            (
                subentry.data.get(CONF_PULSE_ID)
                for subentry in self.entry.get_subentries_of_type(SUBENTRY_TYPE_CLOUD_FORWARDING)
                if subentry.data.get(CONF_LOCAL_TOPIC) == publish_topic
            ),
            None,
        )

    def _expected_receive_topic(self, pulse_id: str | None, publish_topic: str) -> str | None:
        """The topic from the Pulse settings, else the publish topic with /receive."""
        if pulse_id is not None and (topic := self.pulse_receive_topic(pulse_id)):
            return topic
        try:
            return receive_topic_for(publish_topic)
        except ValueError:
            return None

    @callback
    def _start_probe(self, pulse_id: str | None, publish_topic: str) -> None:
        """Ask a Pulse for its status on its receive topic, once per topic and start."""
        if pulse_id is not None and pulse_id in self._receive_replies:
            return
        receive_topic = self._expected_receive_topic(pulse_id, publish_topic)
        if receive_topic is None:
            if pulse_id is not None:  # nothing to ask, so the user has to set the topic
                self._apply_reply(pulse_id, publish_topic, StatusReply.NO_ANSWER)
            return
        if receive_topic in self._probes:
            reply = self._probes[receive_topic]
            if reply is not None and pulse_id is not None:  # asked before its first STATUS
                self._apply_reply(pulse_id, publish_topic, reply)
            return
        self._probes[receive_topic] = None
        task = self.hass.async_create_background_task(
            self._async_probe(pulse_id, publish_topic, receive_topic),
            name=f"tibber_pulse_probe:{receive_topic}",
        )
        self._probe_tasks.add(task)
        task.add_done_callback(self._probe_tasks.discard)

    async def _async_probe(
        self, pulse_id: str | None, publish_topic: str, receive_topic: str
    ) -> None:
        reply = await self.async_request_status(
            pulse_id, receive_topic, publish_topic=publish_topic
        )
        self._probes[receive_topic] = reply
        pulse_id = pulse_id or self.dispatcher.pulse_for_topic(publish_topic)
        # Otherwise applied at the Pulse's first STATUS. A Pulse whose settings name
        # another topic is asked there instead, and only that answer counts.
        if pulse_id is not None and receive_topic == self._expected_receive_topic(
            pulse_id, publish_topic
        ):
            self._apply_reply(pulse_id, publish_topic, reply)

    @callback
    def _apply_reply(self, pulse_id: str, publish_topic: str, reply: StatusReply) -> None:
        """Remember the answer; offer to set the topic only when nothing answered.

        A Pulse that answered "Unknown command" listens on the topic, and one with Pulse
        settings already has the topic the user chose, so neither gets the notice.
        """
        self._receive_replies[pulse_id] = reply
        if reply is StatusReply.NO_ANSWER and self.pulse_receive_topic(pulse_id) is None:
            async_report_pulse_no_answer(self.hass, self.entry.entry_id, pulse_id, publish_topic)
        else:
            async_clear_pulse_no_answer(self.hass, pulse_id)
        self.notify_pulse_listeners(pulse_id)

    def pulse_is_sending(self, pulse_id: str) -> bool:
        """True if the Pulse has sent anything within PULSE_IN_USE_TIME."""
        return self.sensor_manager is not None and self.sensor_manager.is_sending(pulse_id)

    @callback
    def async_forget_pulse(self, pulse_id: str) -> None:
        """Forget a Pulse whose device the user deleted, and its offer to forward it."""
        self.dispatcher.forget_pulse(pulse_id)
        if self.sensor_manager is not None:
            self.sensor_manager.async_forget_pulse(pulse_id)
        self._receive_replies.pop(pulse_id, None)
        self._batching_pauses.pop(pulse_id, None)
        self._paused_until.pop(pulse_id, None)
        self._compression_pending.pop(pulse_id, None)
        async_clear_pulse_discovered(self.hass, pulse_id)
        async_clear_pulse_no_answer(self.hass, pulse_id)
        self.notify_pulse_listeners(pulse_id)

    def has_forwarder(self, pulse_id: str) -> bool:
        """Return True while a Pulse is being forwarded to Tibber Cloud."""
        return pulse_id in self._forwarders

    async def async_remove_forwarder(self, pulse_id: str) -> None:
        """Stop forwarding a Pulse to Tibber Cloud."""
        forwarder = self._forwarders.pop(pulse_id, None)
        if forwarder is not None:
            await forwarder.async_stop()

    async def async_stop(self):
        # Idempotent stop: safe to call multiple times
        if self._unsub_ha_stop is not None:
            try:
                self._unsub_ha_stop()
            except Exception:
                pass
            self._unsub_ha_stop = None

        if self._unsub_certificate_check is not None:
            self._unsub_certificate_check()
            self._unsub_certificate_check = None

        # A request cut short by the stop must not look like a Pulse that did not answer
        for task in list(self._probe_tasks):
            task.cancel()

        if self._unsub_broker_status is not None:
            self._unsub_broker_status()
            self._unsub_broker_status = None

        # Stop cloud forwarders before the local MQTT clients they publish through
        for pulse_id in list(self._forwarders):
            try:
                await self.async_remove_forwarder(pulse_id)
            except Exception:
                pass

        # Stop dispatcher (cancels and awaits worker tasks)
        try:
            await self.dispatcher.async_stop()
        except Exception:
            pass

        # Stop MQTT bridges/clients
        try:
            if self._ha_mqtt is not None:
                await self._ha_mqtt.async_stop()
        except Exception:
            pass
        finally:
            self._ha_mqtt = None

        try:
            if self._ext_mqtt is not None:
                await self.hass.async_add_executor_job(self._ext_mqtt.stop)
        except Exception:
            pass
        finally:
            self._ext_mqtt = None


# The config entry of this integration, with the hub as its runtime data.
type TibberPulseConfigEntry = ConfigEntry[TibberLocalHub]
