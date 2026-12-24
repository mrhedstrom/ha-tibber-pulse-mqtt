from __future__ import annotations

import logging
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Optional
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.components import mqtt as ha_mqtt
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import AbortFlow, FlowResult, section
from homeassistant.helpers import selector

from .cloud_certs import (
    CERT_FILE,
    KEY_FILE,
    CA_FILE,
    CertificateError,
    commit_staged_credentials,
    credentials_dir,
    discard_staged_credentials,
    stage_credentials,
)
from .cloud_forwarder import (
    CloudForwardingConfig,
    async_test_connection,
    receive_topic_for,
    validate_exact_topic,
)
from .mqtt_client import CONNACK_AUTH_FAILED, ExternalMQTTClient, topics_overlap
from .util.status import pulse_model
from .const import (
    DOMAIN,
    SUBENTRY_TYPE_CLOUD_FORWARDING,
    SUBENTRY_TYPE_PULSE_SETTINGS,
    pulse_settings_unique_id,
    StatusReply,
    CONF_PULSE_ID,
    CONF_PULSE_RECEIVE_TOPIC,
    CONF_LOCAL_TOPIC,
    CONF_ADVANCED,
    CONF_CLOUD_CERTIFICATE,
    CONF_CLOUD_PRIVATE_KEY,
    CONF_CLOUD_CA,
    CONF_CLOUD_HOST,
    CONF_CLOUD_PORT,
    CONF_CLOUD_PUBLISH_TOPIC,
    CONF_CLOUD_RECEIVE_TOPIC,
    CONF_CLOUD_TLS_VERSION,
    DEFAULT_CLOUD_HOST,
    DEFAULT_CLOUD_PORT,
    DEFAULT_CLOUD_TLS_VERSION,
    # Core
    CONF_BROKER_MODE,
    CONF_SUBSCRIBE,
    DEFAULT_TOPIC,
    # External MQTT
    CONF_HOST,
    CONF_PORT,
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_CLIENT_ID,
    CONF_TLS,
    CONF_TLS_INSECURE,
    CONF_CAFILE,
    CONF_CERTFILE,
    CONF_KEYFILE,
    CONF_TLS_VERSION,
    DEFAULT_PORT,
    # Debug flags
    CONF_DEBUG_LOG_COMPONENT,
    CONF_LOG_MISSED_BASE64,
    CONF_LOG_OBIS,
    CONF_SAVE_RAW_DATA,
    DEFAULT_DEBUG_LOG_COMPONENT,
    DEFAULT_LOG_MISSED_BASE64,
    DEFAULT_LOG_OBIS,
    DEFAULT_SAVE_RAW_DATA,
)

if TYPE_CHECKING:
    from .coordinator import TibberPulseConfigEntry

_LOGGER = logging.getLogger(__name__)

# Broker modes (values stored); their labels are translated under selector.broker_mode
BROKER_MODES = ["homeassistant", "external"]
BROKER_MODE_TRANSLATION_KEY = "broker_mode"

# TLS versions (labels shown, values stored); version names are not translated

TLS_VERSION_OPTIONS = [
    selector.SelectOptionDict(label="TLS 1.2", value="tlsv1.2"),
    selector.SelectOptionDict(label="TLS 1.3", value="tlsv1.3"),
]


def _effective_config(entry: config_entries.ConfigEntry) -> Dict[str, Any]:
    """Return a merged configuration where options override data."""
    return {**entry.data, **entry.options}


def _bool_toggle_selector() -> selector.BooleanSelector:
    """Boolean selector rendered as a toggle."""
    return selector.BooleanSelector()


def _text_selector() -> selector.TextSelector:
    """Plain text selector."""
    return selector.TextSelector(
        selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT)
    )


def _multiline_text_selector() -> selector.TextSelector:
    """Multiline text, used for pasted PEM certificates and keys."""
    return selector.TextSelector(
        selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT, multiline=True)
    )


def _password_selector() -> selector.TextSelector:
    """Password-masked text selector."""
    return selector.TextSelector(
        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
    )


def _broker_mode_selector() -> selector.SelectSelector:
    """Dropdown for broker mode."""
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=BROKER_MODES,
            mode=selector.SelectSelectorMode.DROPDOWN,
            translation_key=BROKER_MODE_TRANSLATION_KEY,
        )
    )


def _tls_version_selector() -> selector.SelectSelector:
    """Dropdown for TLS version."""
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=TLS_VERSION_OPTIONS, mode=selector.SelectSelectorMode.DROPDOWN
        )
    )


def _check_external_broker(hass: HomeAssistant, data: Dict[str, Any]) -> str | None:
    """Connect once to the external broker; return a config flow error key, or None if it works.

    Blocking (it reads TLS files and waits for the broker), so run it in the executor.
    The test client has its own client ID so it never kicks a running connection.
    """
    try:
        client = ExternalMQTTClient(
            hass=hass,
            host=data.get(CONF_HOST),
            port=data.get(CONF_PORT, DEFAULT_PORT),
            topic=data.get(CONF_SUBSCRIBE, DEFAULT_TOPIC),
            cb=lambda topic, payload: None,
            username=data.get(CONF_USERNAME),
            password=data.get(CONF_PASSWORD),
            client_id=f"tibber-pulse-mqtt-test-{uuid.uuid4().hex[:8]}",
            tls=data.get(CONF_TLS, False),
            cafile=data.get(CONF_CAFILE),
            certfile=data.get(CONF_CERTFILE),
            keyfile=data.get(CONF_KEYFILE),
            tls_insecure=data.get(CONF_TLS_INSECURE, False),
            tls_version=data.get(CONF_TLS_VERSION, "tlsv1.2"),
        )
        return_code = client.check_connection()
    except (ValueError, OSError) as err:  # OSError covers TLS errors, timeouts and refused connections
        _LOGGER.debug("External MQTT broker connection test failed: %s", err)
        return "cannot_connect"
    except Exception:  # noqa: BLE001 - shown as "unknown" so the user can try again
        _LOGGER.exception("Unexpected error while testing the external MQTT broker")
        return "unknown"
    if return_code == 0:
        return None
    return "invalid_auth" if return_code in CONNACK_AUTH_FAILED else "cannot_connect"


def _topic_overlaps_entry(
    entries: Any,
    broker_mode: str,
    topic: str,
    host: Any = None,
    port: Any = None,
    exclude_entry_id: str | None = None,
) -> bool:
    """Return True if one of the entries already receives messages for this topic.

    Two entries listening to the same Pulse would feed it twice, whether the topics
    are identical or one is a wildcard that covers the other. Only entries on the
    same broker count: Home Assistant's MQTT, or an external broker with the same
    host and port.
    """
    for entry in entries:
        if entry.entry_id == exclude_entry_id or getattr(entry, "source", None) == "ignore":
            continue
        cfg = _effective_config(entry)
        if cfg.get(CONF_BROKER_MODE, "homeassistant") != broker_mode:
            continue
        if broker_mode == "external" and (
            str(cfg.get(CONF_HOST, "")).lower() != str(host).lower()
            or cfg.get(CONF_PORT) != port
        ):
            continue
        if topics_overlap(cfg.get(CONF_SUBSCRIBE, DEFAULT_TOPIC), topic):
            return True
    return False


TITLE_HA_MQTT = "Tibber Pulse MQTT (HA MQTT)"
TITLE_EXTERNAL = "Tibber Pulse MQTT (External MQTT)"
TITLE_EXTERNAL_TLS = "Tibber Pulse MQTT (External MQTT TLS)"


def _default_title(data: Dict[str, Any]) -> str:
    """The title an entry gets for its connection, until the user renames it."""
    if data.get(CONF_BROKER_MODE, "homeassistant") != "external":
        return TITLE_HA_MQTT
    return TITLE_EXTERNAL_TLS if data.get(CONF_TLS) else TITLE_EXTERNAL


def _debug_flags(user_input: Dict[str, Any]) -> Dict[str, Any]:
    """The debug and capture flags of a form, which are the entry options.

    The dependent log flags are turned off when debug logging is off.
    """
    debug_enabled = bool(user_input.get(CONF_DEBUG_LOG_COMPONENT, DEFAULT_DEBUG_LOG_COMPONENT))
    return {
        CONF_DEBUG_LOG_COMPONENT: debug_enabled,
        CONF_LOG_MISSED_BASE64: debug_enabled
        and bool(user_input.get(CONF_LOG_MISSED_BASE64, DEFAULT_LOG_MISSED_BASE64)),
        CONF_LOG_OBIS: debug_enabled and bool(user_input.get(CONF_LOG_OBIS, DEFAULT_LOG_OBIS)),
        CONF_SAVE_RAW_DATA: bool(user_input.get(CONF_SAVE_RAW_DATA, DEFAULT_SAVE_RAW_DATA)),
    }


def _debug_flags_schema() -> Dict[Any, Any]:
    return {
        vol.Required(CONF_DEBUG_LOG_COMPONENT, default=DEFAULT_DEBUG_LOG_COMPONENT): _bool_toggle_selector(),
        vol.Required(CONF_LOG_MISSED_BASE64, default=DEFAULT_LOG_MISSED_BASE64): _bool_toggle_selector(),
        vol.Required(CONF_LOG_OBIS, default=DEFAULT_LOG_OBIS): _bool_toggle_selector(),
        vol.Required(CONF_SAVE_RAW_DATA, default=DEFAULT_SAVE_RAW_DATA): _bool_toggle_selector(),
    }


def _connection_schema() -> Dict[Any, Any]:
    return {
        vol.Required(CONF_BROKER_MODE, default="homeassistant"): _broker_mode_selector(),
        vol.Required(CONF_SUBSCRIBE, default=DEFAULT_TOPIC): _text_selector(),
    }


def _external_broker_schema() -> vol.Schema:
    return vol.Schema({
        vol.Required(CONF_HOST): _text_selector(),
        vol.Required(CONF_PORT, default=DEFAULT_PORT): selector.NumberSelector(
            selector.NumberSelectorConfig(min=1, max=65535, mode=selector.NumberSelectorMode.BOX)
        ),
        vol.Optional(CONF_USERNAME): _text_selector(),
        vol.Optional(CONF_PASSWORD): _password_selector(),
        vol.Optional(CONF_CLIENT_ID): _text_selector(),
        vol.Required(CONF_TLS, default=False): _bool_toggle_selector(),
    })


def _external_tls_schema() -> vol.Schema:
    return vol.Schema({
        vol.Optional(CONF_CAFILE): _text_selector(),
        vol.Optional(CONF_CERTFILE): _text_selector(),
        vol.Optional(CONF_KEYFILE): _text_selector(),
        vol.Optional(CONF_TLS_VERSION, default="tlsv1.2"): _tls_version_selector(),
        vol.Required(CONF_TLS_INSECURE, default=False): _bool_toggle_selector(),
    })


def _without_password(values: Dict[str, Any]) -> Dict[str, Any]:
    """Form values to suggest: a password is never shown again."""
    return {key: value for key, value in values.items() if key != CONF_PASSWORD}


class TibberLocalConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Set up, reconfigure and reauthenticate a hub.

    The connection (broker mode, topic, broker settings) is entry data and is changed
    with Reconfigure, which tests it first. The debug and capture flags are options.
    """
    VERSION = 1
    MINOR_VERSION = 2

    _cached_step1: Dict[str, Any]
    _cached_ext: Dict[str, Any]
    _options: Dict[str, Any]

    def _abort_if_topic_overlaps(
        self, broker_mode: str, topic: str, host: str | None = None, port: Any = None
    ) -> None:
        """Abort if an entry on the same broker already receives messages for this topic."""
        # Exact duplicates are matched by Home Assistant's own helper; the check below
        # adds topics that overlap through wildcards.
        match: Dict[str, Any] = {CONF_BROKER_MODE: broker_mode, CONF_SUBSCRIBE: topic}
        if broker_mode == "external":
            match.update({CONF_HOST: host, CONF_PORT: port})
        self._async_abort_entries_match(match)
        if _topic_overlaps_entry(self._async_current_entries(), broker_mode, topic, host, port):
            raise AbortFlow("already_configured")

    def _overlaps_another_entry(
        self, broker_mode: str, topic: str, host: Any = None, port: Any = None
    ) -> bool:
        """While reconfiguring: True if another entry on the same broker receives this topic."""
        return _topic_overlaps_entry(
            self._async_current_entries(),
            broker_mode,
            topic,
            host,
            port,
            exclude_entry_id=self._get_reconfigure_entry().entry_id,
        )

    @callback
    def _async_save_and_finish(
        self, entry: config_entries.ConfigEntry, data: Dict[str, Any], title: str | None = None
    ) -> FlowResult:
        """Save new data and end the flow.

        The update listener reloads a changed entry. An unchanged entry is reloaded
        here, so a broker that works again is used at once. The flow does not reload
        a changed entry itself, which would reload it twice.
        """
        unchanged = dict(entry.data) == data and title in (None, entry.title)
        if title is None:
            result = self.async_update_and_abort(entry, data=data)
        else:
            result = self.async_update_and_abort(entry, data=data, title=title)
        if unchanged:
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return result

    # ------------------------------------------------------------------ setup

    def _show_user_form(
        self, user_input: Optional[Dict[str, Any]] = None, errors: Optional[Dict[str, str]] = None
    ) -> FlowResult:
        schema = vol.Schema({**_connection_schema(), **_debug_flags_schema()})
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )

    async def async_step_user(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """Step where the user configures broker mode, topic and debug flags."""
        if user_input is None:
            return self._show_user_form()

        self._options = _debug_flags(user_input)
        broker_mode = user_input.get(CONF_BROKER_MODE, "homeassistant")
        data = {
            CONF_BROKER_MODE: broker_mode,
            CONF_SUBSCRIBE: user_input.get(CONF_SUBSCRIBE, DEFAULT_TOPIC),
        }

        if broker_mode == "homeassistant":
            # The same topic through the same broker would subscribe twice
            self._abort_if_topic_overlaps("homeassistant", data[CONF_SUBSCRIBE])
            if not await ha_mqtt.async_wait_for_mqtt_client(self.hass):
                return self._show_user_form(user_input, {"base": "mqtt_unavailable"})
            return self.async_create_entry(title=_default_title(data), data=data, options=self._options)

        # For external broker, cache step 1 values and continue
        self._cached_step1 = {**data, CONF_BROKER_MODE: "external"}
        return await self.async_step_external_broker()

    def _show_external_broker_form(
        self, user_input: Optional[Dict[str, Any]] = None, errors: Optional[Dict[str, str]] = None
    ) -> FlowResult:
        return self.async_show_form(
            step_id="external_broker",
            data_schema=self.add_suggested_values_to_schema(_external_broker_schema(), user_input),
            errors=errors,
        )

    async def async_step_external_broker(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """External broker details (host/port/auth/TLS switch)."""
        if user_input is None:
            return self._show_external_broker_form()

        self._abort_if_topic_overlaps(
            "external",
            self._cached_step1[CONF_SUBSCRIBE],
            host=user_input[CONF_HOST],
            port=user_input[CONF_PORT],
        )

        if user_input.get(CONF_TLS):
            self._cached_ext = user_input
            return await self.async_step_external_tls()

        data = {**self._cached_step1, **user_input}
        error = await self.hass.async_add_executor_job(_check_external_broker, self.hass, data)
        if error:
            return self._show_external_broker_form(user_input, {"base": error})
        return self.async_create_entry(title=_default_title(data), data=data, options=self._options)

    async def async_step_external_tls(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """TLS-specific options for external broker."""
        errors: Dict[str, str] = {}
        if user_input is not None:
            data = {**self._cached_step1, **self._cached_ext, **user_input}
            error = await self.hass.async_add_executor_job(_check_external_broker, self.hass, data)
            if not error:
                return self.async_create_entry(title=_default_title(data), data=data, options=self._options)
            errors["base"] = error

        return self.async_show_form(
            step_id="external_tls",
            data_schema=self.add_suggested_values_to_schema(_external_tls_schema(), user_input),
            errors=errors,
        )

    # ------------------------------------------------------------ reconfigure

    async def async_step_reconfigure(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """Change the connection. Nothing is saved before it has been tested."""
        entry = self._get_reconfigure_entry()
        errors: Dict[str, str] = {}

        if user_input is not None:
            broker_mode = user_input.get(CONF_BROKER_MODE, "homeassistant")
            topic = user_input.get(CONF_SUBSCRIBE, DEFAULT_TOPIC)
            if broker_mode == "external":
                self._cached_step1 = {CONF_BROKER_MODE: "external", CONF_SUBSCRIBE: topic}
                return await self.async_step_reconfigure_external_broker()
            if self._overlaps_another_entry("homeassistant", topic):
                errors["base"] = "topic_overlap"
            elif not await ha_mqtt.async_wait_for_mqtt_client(self.hass):
                errors["base"] = "mqtt_unavailable"
            else:
                return self._async_finish_reconfigure(
                    {CONF_BROKER_MODE: "homeassistant", CONF_SUBSCRIBE: topic}
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(_connection_schema()), user_input or _effective_config(entry)
            ),
            errors=errors,
        )

    async def async_step_reconfigure_external_broker(
        self, user_input: Optional[Dict[str, Any]] = None
    ) -> FlowResult:
        """Reconfigure: external broker details. An empty password keeps the stored one."""
        cfg = _effective_config(self._get_reconfigure_entry())
        errors: Dict[str, str] = {}

        if user_input is not None:
            if not user_input.get(CONF_PASSWORD):
                # The stored password is kept as long as there is a user name to go with it
                user_input = _without_password(user_input)
                if user_input.get(CONF_USERNAME) and cfg.get(CONF_PASSWORD):
                    user_input[CONF_PASSWORD] = cfg[CONF_PASSWORD]
            if self._overlaps_another_entry(
                "external", self._cached_step1[CONF_SUBSCRIBE], user_input[CONF_HOST], user_input[CONF_PORT]
            ):
                errors["base"] = "topic_overlap"
            elif user_input.get(CONF_TLS):
                self._cached_ext = user_input
                return await self.async_step_reconfigure_external_tls()
            else:
                data = {**self._cached_step1, **user_input}
                error = await self.hass.async_add_executor_job(_check_external_broker, self.hass, data)
                if error is None:
                    return self._async_finish_reconfigure(data)
                errors["base"] = error

        return self.async_show_form(
            step_id="reconfigure_external_broker",
            data_schema=self.add_suggested_values_to_schema(
                _external_broker_schema(), _without_password(user_input or cfg)
            ),
            errors=errors,
        )

    async def async_step_reconfigure_external_tls(
        self, user_input: Optional[Dict[str, Any]] = None
    ) -> FlowResult:
        """Reconfigure: TLS settings of the external broker."""
        cfg = _effective_config(self._get_reconfigure_entry())
        errors: Dict[str, str] = {}

        if user_input is not None:
            data = {**self._cached_step1, **self._cached_ext, **user_input}
            error = await self.hass.async_add_executor_job(_check_external_broker, self.hass, data)
            if error is None:
                return self._async_finish_reconfigure(data)
            errors["base"] = error

        return self.async_show_form(
            step_id="reconfigure_external_tls",
            data_schema=self.add_suggested_values_to_schema(_external_tls_schema(), user_input or cfg),
            errors=errors,
        )

    @callback
    def _async_finish_reconfigure(self, data: Dict[str, Any]) -> FlowResult:
        """Save the tested connection. A title the user has not changed follows it."""
        entry = self._get_reconfigure_entry()
        title = _default_title(data) if entry.title == _default_title(dict(entry.data)) else None
        return self._async_save_and_finish(entry, data, title)

    # ---------------------------------------------------------- reauthenticate

    async def async_step_reauth(self, entry_data: Dict[str, Any]) -> FlowResult:
        """The external broker refused the user name or password."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """Ask for a new user name and password and test them before they are saved."""
        entry = self._get_reauth_entry()
        cfg = _effective_config(entry)
        errors: Dict[str, str] = {}

        if user_input is not None:
            credentials = {
                CONF_USERNAME: user_input[CONF_USERNAME],
                CONF_PASSWORD: user_input[CONF_PASSWORD],
            }
            error = await self.hass.async_add_executor_job(
                _check_external_broker, self.hass, {**cfg, **credentials}
            )
            if error is None:
                return self._async_save_and_finish(entry, {**entry.data, **credentials})
            errors["base"] = error

        schema = vol.Schema({
            vol.Required(CONF_USERNAME): _text_selector(),
            vol.Required(CONF_PASSWORD): _password_selector(),
        })
        suggested = user_input or {CONF_USERNAME: cfg.get(CONF_USERNAME, "")}
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
            description_placeholders={"host": str(cfg.get(CONF_HOST, ""))},
        )

    @staticmethod
    def async_get_options_flow(entry: TibberPulseConfigEntry) -> TibberLocalOptionsFlow:
        """Return the OptionsFlow for editing after initial setup."""
        return TibberLocalOptionsFlow(entry)

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: config_entries.ConfigEntry
    ) -> dict[str, type[config_entries.ConfigSubentryFlow]]:
        """Tibber Cloud forwarding and the settings of a Pulse are subentries, one per Pulse."""
        return {
            SUBENTRY_TYPE_CLOUD_FORWARDING: CloudForwardingSubentryFlow,
            SUBENTRY_TYPE_PULSE_SETTINGS: PulseSettingsSubentryFlow,
        }


class TibberLocalOptionsFlow(config_entries.OptionsFlow):
    """The debug and capture flags. The connection is changed with Reconfigure."""

    def __init__(self, entry: TibberPulseConfigEntry) -> None:
        self.entry = entry

    async def async_step_init(self, user_input: Optional[Dict[str, Any]] = None) -> FlowResult:
        """The only options step; the update listener reloads the entry."""
        if user_input is not None:
            return self.async_create_entry(title="", data=_debug_flags(user_input))

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(_debug_flags_schema()), dict(self.entry.options)
            ),
        )


class CloudForwardingSubentryFlow(config_entries.ConfigSubentryFlow):
    """Add or reconfigure Tibber Cloud forwarding for one Pulse.

    The user only has to paste the certificate and private key shown on the Pulse
    setup page. Everything else has a default and sits in a collapsed section.
    """

    def __init__(self) -> None:
        self._pulse_id: Optional[str] = None

    # ------------------------------ helpers -----------------------------------

    def _hub(self):
        return getattr(self._get_entry(), "runtime_data", None)

    def _free_pulses(self, hub) -> Dict[str, Dict[str, Any]]:
        """Discovered Pulse devices that do not have forwarding yet."""
        taken = {
            subentry.unique_id
            for subentry in self._get_entry().get_subentries_of_type(SUBENTRY_TYPE_CLOUD_FORWARDING)
        }
        free: Dict[str, Dict[str, Any]] = {}
        for pulse_id, info in hub.dispatcher.discovered_pulses.items():
            if pulse_id in taken:
                continue
            try:
                receive_topic_for(info["topic"])
                credentials_dir(self.hass.config.path, pulse_id)
            except ValueError:
                continue  # a topic or ID that forwarding cannot be built from
            free[pulse_id] = info
        return free

    @staticmethod
    def _pulse_label(pulse_id: str, status: Dict[str, Any]) -> str:
        return f"{pulse_model(status)} ({pulse_id})"

    # ------------------------------- steps ------------------------------------

    async def async_step_user(self, user_input: Optional[Dict[str, Any]] = None):
        """Choose which discovered Pulse to forward."""
        hub = self._hub()
        if hub is None:
            return self.async_abort(reason="entry_not_loaded")
        free = self._free_pulses(hub)
        if not free:
            return self.async_abort(reason="no_pulse_available")

        if user_input is not None:
            self._pulse_id = user_input[CONF_PULSE_ID]
            return await self.async_step_credentials()

        options = [
            selector.SelectOptionDict(
                value=pulse_id, label=self._pulse_label(pulse_id, info["status"])
            )
            for pulse_id, info in free.items()
        ]
        schema = vol.Schema(
            {
                vol.Required(CONF_PULSE_ID, default=options[0]["value"]): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=options, mode=selector.SelectSelectorMode.DROPDOWN
                    )
                )
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)

    async def async_step_credentials(self, user_input: Optional[Dict[str, Any]] = None):
        """Paste certificate and private key for the chosen Pulse."""
        hub = self._hub()
        if hub is None:
            return self.async_abort(reason="entry_not_loaded")
        pulse = self._free_pulses(hub).get(self._pulse_id or "")
        if pulse is None:
            return self.async_abort(reason="no_pulse_available")
        return await self._async_credentials_step(
            "credentials", user_input, hub, self._pulse_id, pulse["topic"], {}, None
        )

    async def async_step_reconfigure(self, user_input: Optional[Dict[str, Any]] = None):
        """Replace credentials or change settings of an existing forwarding."""
        hub = self._hub()
        if hub is None:
            return self.async_abort(reason="entry_not_loaded")
        subentry = self._get_reconfigure_subentry()
        return await self._async_credentials_step(
            "reconfigure",
            user_input,
            hub,
            subentry.data[CONF_PULSE_ID],
            subentry.data[CONF_LOCAL_TOPIC],
            dict(subentry.data),
            subentry,
        )

    async def _async_credentials_step(
        self,
        step_id: str,
        user_input: Optional[Dict[str, Any]],
        hub,
        pulse_id: str,
        local_topic: str,
        current: Dict[str, Any],
        subentry,
    ):
        errors: Dict[str, str] = {}
        if user_input is not None:
            outcome = await self._async_save(hub, pulse_id, local_topic, user_input, subentry)
            if isinstance(outcome, str):
                errors["base"] = outcome
            else:
                return outcome

        schema = self._credentials_schema(local_topic, current, optional=subentry is not None)
        if user_input is not None:
            schema = self.add_suggested_values_to_schema(schema, user_input)
        return self.async_show_form(
            step_id=step_id,
            data_schema=schema,
            errors=errors,
            description_placeholders={"pulse": pulse_id},
        )

    @staticmethod
    def _credentials_schema(local_topic: str, current: Dict[str, Any], optional: bool) -> vol.Schema:
        """Certificate and key on top, everything else in a collapsed section.

        When reconfiguring, certificate and key are optional: leaving both empty keeps
        the stored credentials and only the settings change.
        """
        credential = vol.Optional if optional else vol.Required
        advanced = vol.Schema(
            {
                vol.Optional(CONF_CLOUD_CA): _multiline_text_selector(),
                vol.Required(
                    CONF_CLOUD_PUBLISH_TOPIC,
                    default=current.get(CONF_CLOUD_PUBLISH_TOPIC) or local_topic,
                ): _text_selector(),
                vol.Required(
                    CONF_CLOUD_RECEIVE_TOPIC,
                    default=current.get(CONF_CLOUD_RECEIVE_TOPIC) or receive_topic_for(local_topic),
                ): _text_selector(),
                vol.Required(
                    CONF_CLOUD_HOST, default=current.get(CONF_CLOUD_HOST, DEFAULT_CLOUD_HOST)
                ): _text_selector(),
                vol.Required(
                    CONF_CLOUD_PORT, default=current.get(CONF_CLOUD_PORT, DEFAULT_CLOUD_PORT)
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(min=1, max=65535, mode=selector.NumberSelectorMode.BOX)
                ),
                vol.Required(
                    CONF_CLOUD_TLS_VERSION,
                    default=current.get(CONF_CLOUD_TLS_VERSION, DEFAULT_CLOUD_TLS_VERSION),
                ): _tls_version_selector(),
            }
        )
        return vol.Schema(
            {
                credential(CONF_CLOUD_CERTIFICATE): _multiline_text_selector(),
                credential(CONF_CLOUD_PRIVATE_KEY): _multiline_text_selector(),
                vol.Required(CONF_ADVANCED): section(advanced, {"collapsed": True}),
            }
        )

    # ------------------------------- saving -----------------------------------

    async def _async_save(
        self,
        hub,
        pulse_id: str,
        local_topic: str,
        user_input: Dict[str, Any],
        subentry,
    ):
        """Validate, test and store. Returns an error key (str) or the flow result."""
        advanced = user_input.get(CONF_ADVANCED) or {}
        certificate = (user_input.get(CONF_CLOUD_CERTIFICATE) or "").strip()
        private_key = (user_input.get(CONF_CLOUD_PRIVATE_KEY) or "").strip()
        ca_cert = (advanced.get(CONF_CLOUD_CA) or "").strip()
        reconfigure = subentry is not None
        new_credentials = bool(certificate or private_key)

        if bool(certificate) != bool(private_key) or (not reconfigure and not new_credentials):
            return "credentials_incomplete"

        default_receive = receive_topic_for(local_topic)
        try:
            host = str(advanced.get(CONF_CLOUD_HOST, DEFAULT_CLOUD_HOST)).strip()
            port = int(advanced.get(CONF_CLOUD_PORT, DEFAULT_CLOUD_PORT))
            publish_topic = str(advanced.get(CONF_CLOUD_PUBLISH_TOPIC) or local_topic).strip()
            receive_topic = str(advanced.get(CONF_CLOUD_RECEIVE_TOPIC) or default_receive).strip()
            tls_version = advanced.get(CONF_CLOUD_TLS_VERSION, DEFAULT_CLOUD_TLS_VERSION)
        except (TypeError, ValueError):
            return "invalid_settings"

        directory = credentials_dir(self.hass.config.path, pulse_id)
        stage: Optional[Path] = None
        if new_credentials:
            try:
                stage = await self.hass.async_add_executor_job(
                    stage_credentials, directory, certificate, private_key, ca_cert or None
                )
            except CertificateError as err:
                return err.reason
            except OSError:
                return "storage_failed"
        source = stage or directory

        try:
            config = CloudForwardingConfig(
                pulse_id=pulse_id,
                local_publish_topic=local_topic,
                cert_path=source / CERT_FILE,
                key_path=source / KEY_FILE,
                ca_path=source / CA_FILE if (source / CA_FILE).is_file() else None,
                host=host,
                port=port,
                tls_version=tls_version,
                aws_publish_topic=publish_topic,
                aws_receive_topic=receive_topic,
            )
        except (TypeError, ValueError):
            if stage is not None:
                await self.hass.async_add_executor_job(discard_staged_credentials, stage)
            return "invalid_settings"

        # The cloud allows one connection per client ID, so a running forwarder has to
        # step aside while the new settings are tested.
        previous_config = None
        was_running = reconfigure and hub.has_forwarder(pulse_id)
        if was_running:
            try:
                previous_config = hub.forwarding_config(subentry)
            except (KeyError, TypeError, ValueError):
                previous_config = None
            await hub.async_remove_forwarder(pulse_id)

        error = await async_test_connection(self.hass, config)
        if error is not None:
            if stage is not None:
                await self.hass.async_add_executor_job(discard_staged_credentials, stage)
            if previous_config is not None:
                await hub.async_add_forwarder(previous_config)
            return error

        if stage is not None:
            await self.hass.async_add_executor_job(commit_staged_credentials, stage, directory)

        # Only deviations from the defaults are stored, so a changed default reaches everyone.
        data: Dict[str, Any] = {CONF_PULSE_ID: pulse_id, CONF_LOCAL_TOPIC: local_topic}
        if host != DEFAULT_CLOUD_HOST:
            data[CONF_CLOUD_HOST] = host
        if port != DEFAULT_CLOUD_PORT:
            data[CONF_CLOUD_PORT] = port
        if tls_version != DEFAULT_CLOUD_TLS_VERSION:
            data[CONF_CLOUD_TLS_VERSION] = tls_version
        if publish_topic != local_topic:
            data[CONF_CLOUD_PUBLISH_TOPIC] = publish_topic
        if receive_topic != default_receive:
            data[CONF_CLOUD_RECEIVE_TOPIC] = receive_topic

        title = f"Pulse {pulse_id}"
        if not reconfigure:
            return self.async_create_entry(title=title, data=data, unique_id=pulse_id)

        changed = self.hass.config_entries.async_update_subentry(
            self._get_entry(), subentry, title=title, data=data
        )
        if not changed and was_running:
            # Nothing triggers a reload, so start forwarding again with the saved files.
            await hub.async_add_forwarder(hub.forwarding_config(subentry))
        return self.async_abort(reason="reconfigure_successful")


class PulseTopicSteps:
    """The steps that test and save the topic a Pulse listens on (mqtt_topic_sub).

    The topic is tested before it is saved by asking the Pulse for its STATUS twice; a
    Pulse that does not answer can still be saved, since not every firmware may know the
    command and the Pulse may be offline. Shared by the Pulse settings subentry flow and
    the Repairs flow for a Pulse that does not answer. A flow using it sets the Pulse,
    its publish topic and the form step, and provides ``_hub`` and ``_async_finish``.
    """

    _pulse_id: Optional[str] = None
    _publish_topic: Optional[str] = None
    _form_step: str = "topic"
    _topic: Optional[str] = None

    @staticmethod
    def _default_topic(publish_topic: Optional[str]) -> Optional[str]:
        """The receive topic that goes with the publish topic, if it ends with /publish."""
        try:
            return receive_topic_for(publish_topic or "")
        except ValueError:
            return None

    async def _async_topic_step(
        self, user_input: Optional[Dict[str, Any]], current: Optional[str]
    ):
        errors: Dict[str, str] = {}
        if user_input is not None:
            topic = str(user_input.get(CONF_PULSE_RECEIVE_TOPIC) or "").strip()
            try:
                validate_exact_topic(topic)
                if topic == self._publish_topic:
                    raise ValueError("The receive topic is the publish topic")
            except ValueError:
                errors[CONF_PULSE_RECEIVE_TOPIC] = "invalid_topic"
            else:
                hub = self._hub()
                if hub is None:
                    return self.async_abort(reason="entry_not_loaded")
                self._topic = topic
                # A Pulse that lacks the command still proves that it listens there
                reply = await hub.async_request_status(self._pulse_id, topic)
                if reply is not StatusReply.NO_ANSWER:
                    return self._async_finish()
                return await self.async_step_no_answer()
        return self._show_topic_form(
            user_input.get(CONF_PULSE_RECEIVE_TOPIC) if user_input else current, errors
        )

    def _show_topic_form(self, topic: Optional[str], errors: Dict[str, str]):
        field = (
            vol.Required(CONF_PULSE_RECEIVE_TOPIC, default=topic)
            if topic
            else vol.Required(CONF_PULSE_RECEIVE_TOPIC)
        )
        return self.async_show_form(
            step_id=self._form_step,
            data_schema=vol.Schema({field: _text_selector()}),
            errors=errors,
            description_placeholders={"pulse": self._pulse_id or ""},
        )

    async def async_step_no_answer(self, user_input: Optional[Dict[str, Any]] = None):
        """The Pulse did not answer on the topic: save anyway or go back."""
        return self.async_show_menu(
            step_id="no_answer",
            menu_options=["save_anyway", "back"],
            description_placeholders={"pulse": self._pulse_id or "", "topic": self._topic or ""},
        )

    async def async_step_save_anyway(self, user_input: Optional[Dict[str, Any]] = None):
        """Save the topic although the Pulse did not answer on it."""
        return self._async_finish()

    async def async_step_back(self, user_input: Optional[Dict[str, Any]] = None):
        """Show the topic form again, with the topic that was tested."""
        return self._show_topic_form(self._topic, {})


class PulseSettingsSubentryFlow(PulseTopicSteps, config_entries.ConfigSubentryFlow):
    """Settings of one Pulse itself: the topic it listens on (mqtt_topic_sub).

    Tibber Cloud forwarding publishes cloud messages there, and commands to the Pulse
    use it.
    """

    def _hub(self):
        return getattr(self._get_entry(), "runtime_data", None)

    def _free_pulses(self, hub) -> Dict[str, Dict[str, Any]]:
        """Discovered Pulse devices that have no settings yet."""
        taken = {
            subentry.data.get(CONF_PULSE_ID)
            for subentry in self._get_entry().get_subentries_of_type(SUBENTRY_TYPE_PULSE_SETTINGS)
        }
        return {
            pulse_id: info
            for pulse_id, info in hub.dispatcher.discovered_pulses.items()
            if pulse_id not in taken
        }

    # ------------------------------- steps ------------------------------------

    async def async_step_user(self, user_input: Optional[Dict[str, Any]] = None):
        """Choose which discovered Pulse to configure."""
        hub = self._hub()
        if hub is None:
            return self.async_abort(reason="entry_not_loaded")
        free = self._free_pulses(hub)
        if not free:
            return self.async_abort(reason="no_pulse_available")

        if user_input is not None:
            self._pulse_id = user_input[CONF_PULSE_ID]
            self._publish_topic = free.get(self._pulse_id, {}).get("topic")
            return await self.async_step_topic()

        options = [
            selector.SelectOptionDict(
                value=pulse_id, label=f"{pulse_model(info['status'])} ({pulse_id})"
            )
            for pulse_id, info in free.items()
        ]
        schema = vol.Schema(
            {
                vol.Required(CONF_PULSE_ID, default=options[0]["value"]): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=options, mode=selector.SelectSelectorMode.DROPDOWN
                    )
                )
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)

    async def async_step_topic(self, user_input: Optional[Dict[str, Any]] = None):
        """Enter the topic the chosen Pulse listens on."""
        self._form_step = "topic"
        return await self._async_topic_step(
            user_input, self._default_topic(self._publish_topic)
        )

    async def async_step_reconfigure(self, user_input: Optional[Dict[str, Any]] = None):
        """Change the topic of a Pulse that already has settings."""
        hub = self._hub()
        if hub is None:
            return self.async_abort(reason="entry_not_loaded")
        subentry = self._get_reconfigure_subentry()
        self._form_step = "reconfigure"
        self._pulse_id = subentry.data[CONF_PULSE_ID]
        self._publish_topic = (
            hub.dispatcher.discovered_pulses.get(self._pulse_id, {}).get("topic")
        )
        return await self._async_topic_step(
            user_input, subentry.data.get(CONF_PULSE_RECEIVE_TOPIC)
        )

    def _async_finish(self):
        data = {CONF_PULSE_ID: self._pulse_id, CONF_PULSE_RECEIVE_TOPIC: self._topic}
        title = f"Pulse {self._pulse_id}"
        if self._form_step != "reconfigure":
            return self.async_create_entry(
                title=title, data=data, unique_id=pulse_settings_unique_id(self._pulse_id)
            )
        self.hass.config_entries.async_update_subentry(
            self._get_entry(), self._get_reconfigure_subentry(), title=title, data=data
        )
        return self.async_abort(reason="reconfigure_successful")
