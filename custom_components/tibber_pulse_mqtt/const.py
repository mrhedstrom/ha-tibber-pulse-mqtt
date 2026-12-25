from enum import StrEnum

DOMAIN = "tibber_pulse_mqtt"

CONF_BROKER_MODE = "broker_mode"    # "homeassistant" | "external"

# External broker fields
CONF_HOST = "host"
CONF_PORT = "port"
CONF_USERNAME = "username"
CONF_PASSWORD = "password"
CONF_CLIENT_ID = "client_id"
CONF_TLS = "tls"
CONF_TLS_INSECURE = "tls_insecure"
CONF_CAFILE = "cafile"
CONF_CERTFILE = "certfile"
CONF_KEYFILE = "keyfile"
CONF_TLS_VERSION = "tls_version"

# Topics
CONF_SUBSCRIBE = "subscribe_topic"

# Debug flags
CONF_DEBUG_LOG_COMPONENT = "debug_log_component"
CONF_LOG_MISSED_BASE64 = "log_missed_base64"
CONF_LOG_OBIS = "log_obis"
CONF_SAVE_RAW_DATA = "save_raw_data"

DEFAULT_DEBUG_LOG_COMPONENT = False
DEFAULT_LOG_MISSED_BASE64 = False
DEFAULT_LOG_OBIS = False
DEFAULT_SAVE_RAW_DATA = False

# The settings kept in the entry options; everything else (the connection) is entry data
OPTION_KEYS = (CONF_DEBUG_LOG_COMPONENT, CONF_LOG_MISSED_BASE64, CONF_LOG_OBIS, CONF_SAVE_RAW_DATA)

# Defaults
DEFAULT_PORT = 1883
DEFAULT_TLS_PORT = 8883
DEFAULT_TOPIC = "tibber-pulse-+/publish"
DEFAULT_DEBUG = False

# Constants for raw capture management
RAW_CAPTURE_DIR = "www/tibber_pulse_mqtt/raw"
RAW_CAPTURE_API_URL = "/api/tibber_pulse_mqtt/raw_capture"
CAPTURE_RETENTION_DAYS = 10
CAPTURE_WARNING_FILES = 5
CAPTURE_WARNING_SIZE_MB = 25

# Tibber Cloud forwarding (built-in replacement for an external MQTT bridge)
CLOUD_STATE_DISABLED = "disabled"
CLOUD_STATE_CONNECTING = "connecting"
CLOUD_STATE_CONNECTED = "connected"
CLOUD_STATE_DISCONNECTED = "disconnected"
CLOUD_STATE_AUTH_FAILED = "auth_failed"
CLOUD_STATE_INVALID_CERTIFICATE = "invalid_certificate"
# Order of the options of the connection sensor
CLOUD_STATES = (
    CLOUD_STATE_CONNECTED,
    CLOUD_STATE_CONNECTING,
    CLOUD_STATE_DISCONNECTED,
    CLOUD_STATE_AUTH_FAILED,
    CLOUD_STATE_INVALID_CERTIFICATE,
    CLOUD_STATE_DISABLED,
)

# A Pulse that sends nothing for this long is treated as gone: its sensors become unavailable
PULSE_SILENCE_TIMEOUT = 600  # seconds

# A Pulse that sent anything this recently is in use, so the user cannot delete its device
PULSE_IN_USE_TIME = 60  # seconds

DEFAULT_CLOUD_HOST = "a1zhmn1192zl1a.iot.eu-west-1.amazonaws.com"
DEFAULT_CLOUD_PORT = 8883
DEFAULT_CLOUD_TLS_VERSION = "tlsv1.2"

# Tibber Cloud forwarding subentry (one per Pulse)
SUBENTRY_TYPE_CLOUD_FORWARDING = "cloud_forwarding"
CONF_PULSE_ID = "pulse_id"
CONF_LOCAL_TOPIC = "local_topic"  # topic the Pulse publishes on locally
CONF_ADVANCED = "advanced"  # form section; names below match the Pulse setup page
CONF_CLOUD_CERTIFICATE = "certificate"
CONF_CLOUD_PRIVATE_KEY = "private_key"
CONF_CLOUD_CA = "ca_cert"
CONF_CLOUD_HOST = "mqtt_url"
CONF_CLOUD_PORT = "mqtt_port"
CONF_CLOUD_PUBLISH_TOPIC = "mqtt_topic"
CONF_CLOUD_RECEIVE_TOPIC = "mqtt_topic_sub"
CONF_CLOUD_TLS_VERSION = "tls_version"

# Pulse settings subentry (one per Pulse): settings of the Pulse itself. The receive topic
# is the topic the Pulse listens on for commands, mqtt_topic_sub on its setup page. It is
# connection configuration only, never an identifier.
SUBENTRY_TYPE_PULSE_SETTINGS = "pulse_settings"
CONF_PULSE_RECEIVE_TOPIC = "mqtt_topic_sub"


def pulse_settings_unique_id(pulse_id: str) -> str:
    """The unique_id of a Pulse's settings subentry.

    Home Assistant requires it to be unique among the subentries of every type, and the
    Tibber Cloud forwarding of the same Pulse already uses the Pulse ID itself.
    """
    return f"{pulse_id}_settings"


class StatusReply(StrEnum):
    """How a Pulse answered a request for its STATUS on a topic."""

    ANSWERED = "answered"  # STATUS twice: the Pulse listens there and knows the command
    UNKNOWN_COMMAND = "unknown_command"  # the Pulse listens there but lacks the command
    NO_ANSWER = "no_answer"  # nothing, or not in time: the topic is not confirmed


# The replies that show that the Pulse listens on the topic
TOPIC_CONFIRMED = frozenset({StatusReply.ANSWERED, StatusReply.UNKNOWN_COMMAND})

# STATUS fields about batching: the setting, and the seconds left of a pause
STATUS_BATCHING = "mdb"
STATUS_BATCHING_PAUSE = "bdtl"
STATUS_COMPRESSION = "mdb_zlib"

# Minutes a pause of batching lasts when the user starts one
DEFAULT_BATCHING_PAUSE = 15
MIN_BATCHING_PAUSE = 1
MAX_BATCHING_PAUSE = 1440


class BatchingMode(StrEnum):
    """Whether a Pulse collects several meter telegrams per message."""

    ENABLED = "enabled"
    DISABLED = "disabled"  # until it is turned on again, also after a restart of the Pulse
    PAUSED = "paused"  # for a while; the setting itself is still on
