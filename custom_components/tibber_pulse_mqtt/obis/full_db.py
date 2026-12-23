import re
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.helpers.entity import EntityCategory

# Common DSMR/OBIS subset. Extend as needed.
obis_meta = {
    # Energy (kWh)
    "1-0:1.8.0": {"unit": "Wh", "device_class": SensorDeviceClass.ENERGY, "state_class": SensorStateClass.TOTAL_INCREASING, "display_precision": 0},
    "1-0:1.8.1": {"unit": "Wh", "device_class": SensorDeviceClass.ENERGY, "state_class": SensorStateClass.TOTAL_INCREASING, "display_precision": 0},
    "1-0:1.8.2": {"unit": "Wh", "device_class": SensorDeviceClass.ENERGY, "state_class": SensorStateClass.TOTAL_INCREASING, "display_precision": 0},
    "1-0:2.8.0": {"unit": "Wh", "device_class": SensorDeviceClass.ENERGY, "state_class": SensorStateClass.TOTAL_INCREASING, "display_precision": 0},
    "1-0:2.8.1": {"unit": "Wh", "device_class": SensorDeviceClass.ENERGY, "state_class": SensorStateClass.TOTAL_INCREASING, "display_precision": 0},
    "1-0:2.8.2": {"unit": "Wh", "device_class": SensorDeviceClass.ENERGY, "state_class": SensorStateClass.TOTAL_INCREASING, "display_precision": 0},

    # Active power (kW)
    "1-0:1.7.0": {"unit": "W", "device_class": SensorDeviceClass.POWER, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 0},
    "1-0:2.7.0": {"unit": "W", "device_class": SensorDeviceClass.POWER, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 0},
    "1-0:21.7.0": {"unit": "W", "device_class": SensorDeviceClass.POWER, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 0},
    "1-0:22.7.0": {"unit": "W", "device_class": SensorDeviceClass.POWER, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 0},
    "1-0:41.7.0": {"unit": "W", "device_class": SensorDeviceClass.POWER, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 0},
    "1-0:42.7.0": {"unit": "W", "device_class": SensorDeviceClass.POWER, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 0},
    "1-0:61.7.0": {"unit": "W", "device_class": SensorDeviceClass.POWER, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 0},
    "1-0:62.7.0": {"unit": "W", "device_class": SensorDeviceClass.POWER, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 0},
    
    # Total reactive energy (kVArh), cumulative. Reactive values matter to few users, so their
    # sensors are disabled by default; this only affects sensors registered from now on.
    "1-0:3.8.0": {"unit": "VArh", "device_class": SensorDeviceClass.REACTIVE_ENERGY, "state_class": SensorStateClass.TOTAL_INCREASING, "display_precision": 0, "entity_registry_enabled_default": False},
    "1-0:4.8.0": {"unit": "VArh", "device_class": SensorDeviceClass.REACTIVE_ENERGY, "state_class": SensorStateClass.TOTAL_INCREASING, "display_precision": 0, "entity_registry_enabled_default": False},

    # Reactive power (kVAr)
    "1-0:3.7.0": {"unit": "VAr", "device_class": SensorDeviceClass.REACTIVE_POWER, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 0, "entity_registry_enabled_default": False},
    "1-0:4.7.0": {"unit": "VAr", "device_class": SensorDeviceClass.REACTIVE_POWER, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 0, "entity_registry_enabled_default": False},
    "1-0:23.7.0": {"unit": "VAr", "device_class": SensorDeviceClass.REACTIVE_POWER, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 0, "entity_registry_enabled_default": False},
    "1-0:24.7.0": {"unit": "VAr", "device_class": SensorDeviceClass.REACTIVE_POWER, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 0, "entity_registry_enabled_default": False},
    "1-0:43.7.0": {"unit": "VAr", "device_class": SensorDeviceClass.REACTIVE_POWER, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 0, "entity_registry_enabled_default": False},
    "1-0:44.7.0": {"unit": "VAr", "device_class": SensorDeviceClass.REACTIVE_POWER, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 0, "entity_registry_enabled_default": False},
    "1-0:63.7.0": {"unit": "VAr", "device_class": SensorDeviceClass.REACTIVE_POWER, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 0, "entity_registry_enabled_default": False},
    "1-0:64.7.0": {"unit": "VAr", "device_class": SensorDeviceClass.REACTIVE_POWER, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 0, "entity_registry_enabled_default": False},

    # Voltage (V)
    "1-0:32.7.0": {"unit": "V", "device_class": SensorDeviceClass.VOLTAGE, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 1},
    "1-0:52.7.0": {"unit": "V", "device_class": SensorDeviceClass.VOLTAGE, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 1},
    "1-0:72.7.0": {"unit": "V", "device_class": SensorDeviceClass.VOLTAGE, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 1},

    # Current (A)
    "1-0:31.7.0": {"unit": "A", "device_class": SensorDeviceClass.CURRENT, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 1},
    "1-0:51.7.0": {"unit": "A", "device_class": SensorDeviceClass.CURRENT, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 1},
    "1-0:71.7.0": {"unit": "A", "device_class": SensorDeviceClass.CURRENT, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 1},

    # Frequency (Hz)
    "1-0:14.7.0": {"unit": "Hz", "device_class": SensorDeviceClass.FREQUENCY, "state_class": SensorStateClass.MEASUREMENT, "display_precision": 0},

    # Identifiers & time
    "0-0:1.0.0": {"attribute_only": True, "attribute_name": "meter_datetime",},
    "0-0:96.1.0": {"attribute_only": True, "attribute_name": "meter_serial",},
    "0-0:96.1.1": {"attribute_only": True, "attribute_name": "meter_id",},
    "0-0:96.1.7": {"attribute_only": True, "attribute_name": "meter_type",},
    "0-0:42.0.0": {"attribute_only": True, "attribute_name": "alt_id",},
    "1-3:0.2.8": {"attribute_only": True, "attribute_name": "dsmr_version", "as_integer": True},  # raw value, 50 = DSMR 5.0

    # Power quality (DSMR). Counters since installation, kept by the meter.
    # The L2/L3 codes follow the DSMR definition of the L1 codes; no capture contains them yet.
    "0-0:96.7.21": {"state_class": SensorStateClass.TOTAL_INCREASING, "display_precision": 0, "entity_category": EntityCategory.DIAGNOSTIC},  # short power failures
    "0-0:96.7.9": {"state_class": SensorStateClass.TOTAL_INCREASING, "display_precision": 0, "entity_category": EntityCategory.DIAGNOSTIC},   # long power failures
    "1-0:32.32.0": {"state_class": SensorStateClass.TOTAL_INCREASING, "display_precision": 0, "entity_category": EntityCategory.DIAGNOSTIC},  # voltage sags L1
    "1-0:52.32.0": {"state_class": SensorStateClass.TOTAL_INCREASING, "display_precision": 0, "entity_category": EntityCategory.DIAGNOSTIC},  # voltage sags L2
    "1-0:72.32.0": {"state_class": SensorStateClass.TOTAL_INCREASING, "display_precision": 0, "entity_category": EntityCategory.DIAGNOSTIC},  # voltage sags L3
    "1-0:32.36.0": {"state_class": SensorStateClass.TOTAL_INCREASING, "display_precision": 0, "entity_category": EntityCategory.DIAGNOSTIC},  # voltage swells L1
    "1-0:52.36.0": {"state_class": SensorStateClass.TOTAL_INCREASING, "display_precision": 0, "entity_category": EntityCategory.DIAGNOSTIC},  # voltage swells L2
    "1-0:72.36.0": {"state_class": SensorStateClass.TOTAL_INCREASING, "display_precision": 0, "entity_category": EntityCategory.DIAGNOSTIC},  # voltage swells L3

    # Log of the latest long power failures. The state is the number of entries in the log
    # (the meter keeps a limited number, so it can be lower than the counter 0-0:96.7.9);
    # the entries are exposed in the "events" attribute of this sensor only.
    "1-0:99.97.0": {"as_integer": True, "entity_category": EntityCategory.DIAGNOSTIC, "buffer_attribute": "events"},

    # Tariff in use (1 = tariff 1, ...). The number of tariffs depends on the meter and the
    # contract, so there is no device class (ENUM needs a fixed list); shown as a whole number.
    "0-0:96.14.0": {"as_integer": True},

    # Messages
    "0-0:96.13.0": {},  # Message text
    "0-0:96.13.1": {},  # Message code

    # Last reading of an M-Bus sub-meter (0-n:24.2.1). Unit and device class depend on the
    # connected meter, so the unit is taken from the telegram and the class from mbus_device_types.
    "0-0:24.2.1": {"state_class": SensorStateClass.TOTAL_INCREASING, "unit_from_payload": True},
}

# M-Bus sub-meters in DSMR telegrams: channel B of 0-B:24.1.0 (device type), 0-B:24.2.1 (reading)
# and 0-B:96.1.0 (equipment identifier). B is 1 or higher; B = 0 is the meter itself.
MBUS_CHANNEL_OBIS = {
    "device_type": "24.1.0",
    "reading": "24.2.1",
    "identifier": "96.1.0",
}

_MBUS_OBIS = re.compile(r"^0-([1-9]\d*):(\d+\.\d+\.\d+)$")


def mbus_channel(obis_code: str, measurement: str) -> int | None:
    """Return the M-Bus channel (1 or higher) if the code is `measurement` of a sub-meter."""
    match = _MBUS_OBIS.match(obis_code)
    if match and match.group(2) == MBUS_CHANNEL_OBIS[measurement]:
        return int(match.group(1))
    return None


# Attribute that holds the identifier of a sub-meter whose type is unknown.
MBUS_FALLBACK_ATTRIBUTE_KEY = "mbus"

# Format-specific: M-Bus device types (EN 13757-3), keyed by the decimal value that a DSMR
# telegram sends in 0-B:24.1.0 (format F3(0,0), so hex 0C is sent as 012). Only types that
# are cumulative consumption meters are listed; others get a generic sensor name.
# "key" names the translation and the identifier attribute; "device_class" is only applied
# when the unit of the telegram is valid for it.
mbus_device_types = {
    1: {"key": "oil", "device_class": SensorDeviceClass.VOLUME},
    2: {"key": "electricity", "device_class": SensorDeviceClass.ENERGY},
    3: {"key": "gas", "device_class": SensorDeviceClass.GAS},
    4: {"key": "heat", "device_class": SensorDeviceClass.ENERGY},            # 0x04 outlet
    5: {"key": "steam"},
    6: {"key": "hot_water", "device_class": SensorDeviceClass.WATER},
    7: {"key": "water", "device_class": SensorDeviceClass.WATER},
    8: {"key": "heat_cost_allocator"},
    9: {"key": "compressed_air", "device_class": SensorDeviceClass.VOLUME},
    10: {"key": "cooling", "device_class": SensorDeviceClass.ENERGY},        # 0x0A outlet
    11: {"key": "cooling", "device_class": SensorDeviceClass.ENERGY},        # 0x0B inlet
    12: {"key": "heat", "device_class": SensorDeviceClass.ENERGY},           # 0x0C inlet
    13: {"key": "heat_cooling", "device_class": SensorDeviceClass.ENERGY},   # 0x0D load
    22: {"key": "cold_water", "device_class": SensorDeviceClass.WATER},      # 0x16
    23: {"key": "dual_water", "device_class": SensorDeviceClass.WATER},      # 0x17
}

# Spellings in telegrams mapped to the unit symbol Home Assistant uses.
unit_aliases = {
    "m3": "m³",
}

# Format-specific: field names of the entries in an event buffer, keyed by the OBIS code that
# the buffer names as the value of its entries (the second group of 1-0:99.97.0). "unit" is the
# unit the field name stands for; entries in another unit, and buffers of an unknown value code,
# keep the generic names timestamp, value and unit.
buffer_entry_fields = {
    "0-0:96.7.19": {"unit": "s", "timestamp": "ended", "value": "duration_s"},  # long power failure
}

# DLMS format-specific value scales, keyed by OBIS measurement code.
flat_dlms_scales = {
    "31.7.0": 0.01,
    "51.7.0": 0.01,
    "71.7.0": 0.01,
}

# Positional DLMS list layouts. Entries reference OBIS definitions above; scales
# here are specific to the raw positional values and do not duplicate OBIS units.
positional_dlms_lists = [
    {
        "list_id": "KFM_001",
        "member_count": 9,
        "members": {
            1: "0-0:96.1.0", 2: "0-0:96.1.7", 3: "1-0:1.7.0",
            4: "1-0:2.7.0", 5: "1-0:3.7.0", 6: "1-0:4.7.0",
            7: "1-0:31.7.0", 8: "1-0:32.7.0",
        },
        "scales": {7: 0.001, 8: 0.1},
    },
    {
        "list_id": "KFM_001",
        "member_count": 13,
        "members": {
            1: "0-0:96.1.0", 2: "0-0:96.1.7", 3: "1-0:1.7.0",
            4: "1-0:2.7.0", 5: "1-0:3.7.0", 6: "1-0:4.7.0",
            7: "1-0:31.7.0", 8: "1-0:51.7.0", 9: "1-0:71.7.0",
            10: "1-0:32.7.0", 11: "1-0:52.7.0", 12: "1-0:72.7.0",
        },
        "scales": {7: 0.001, 8: 0.001, 9: 0.001, 10: 0.1, 11: 0.1, 12: 0.1},
    },
    {
        "list_id": "KFM_001",
        "member_count": 14,
        "members": {
            1: "0-0:96.1.0", 2: "0-0:96.1.7", 3: "1-0:1.7.0",
            4: "1-0:2.7.0", 5: "1-0:3.7.0", 6: "1-0:4.7.0",
            7: "1-0:31.7.0", 8: "1-0:32.7.0",
            10: "1-0:1.8.0", 11: "1-0:2.8.0",
            12: "1-0:3.8.0", 13: "1-0:4.8.0",
        },
        "scales": {7: 0.001, 8: 0.1},
    },
    {
        "list_id": "KFM_001",
        "member_count": 18,
        "members": {
            1: "0-0:96.1.0", 2: "0-0:96.1.7", 3: "1-0:1.7.0",
            4: "1-0:2.7.0", 5: "1-0:3.7.0", 6: "1-0:4.7.0",
            7: "1-0:31.7.0", 8: "1-0:51.7.0", 9: "1-0:71.7.0",
            10: "1-0:32.7.0", 11: "1-0:52.7.0", 12: "1-0:72.7.0",
            14: "1-0:1.8.0", 15: "1-0:2.8.0", 16: "1-0:3.8.0",
            17: "1-0:4.8.0",
        },
        "scales": {7: 0.001, 8: 0.001, 9: 0.001, 10: 0.1, 11: 0.1, 12: 0.1},
    },
    {"list_id": None, "member_count": 1, "members": {0: "1-0:1.7.0"}},
]


def get_positional_dlms_list(
    list_id: str | None, member_count: int
) -> dict[str, Any] | None:
    """Return an exact positional-list definition, if one is registered."""
    return next(
        (
            layout
            for layout in positional_dlms_lists
            if layout["list_id"] == list_id and layout["member_count"] == member_count
        ),
        None,
    )
