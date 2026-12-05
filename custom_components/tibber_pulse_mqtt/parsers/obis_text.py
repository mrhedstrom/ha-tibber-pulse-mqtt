import re
from datetime import datetime
from typing import Dict, Any, List

# An OBIS code followed by one or more parenthesised groups, e.g.
# 0-1:24.2.1(261108192009W)(02045.886*m3)
_OBIS_LINE = re.compile(r"(\d+-\d+:\d+\.\d+\.\d+)((?:\([^)]*\))+)")
_GROUP = re.compile(r"\(([^)]*)\)")
# DSMR timestamp: YYMMDDhhmmss followed by W (winter time) or S (summer time).
_TIMESTAMP = re.compile(r"\d{12}[WS]")
# Longest run of digits that a float holds exactly
_MAX_EXACT_DIGITS = 15
# OBIS code that names the value of each entry in an event buffer, e.g.
# 1-0:99.97.0(3)(0-0:96.7.19)(260625105122S)(0000029644*s)(251111062835W)(0000000496*s)
_OBIS_ID = re.compile(r"\d+-\d+:\d+\.\d+\.\d+")


def _select_value_group(groups: List[str]) -> str:
    """
    Return the group that holds the value.

    A leading timestamp group qualifies the value that follows it (e.g. the capture
    time of an M-Bus reading), so it is skipped when a non-empty group comes after it.
    A timestamp that is the only group is the value itself.
    """
    index = 0
    while (
        index + 1 < len(groups)
        and _TIMESTAMP.fullmatch(groups[index].strip())
        and groups[index + 1].strip()
    ):
        index += 1
    return groups[index]


def _decode_timestamp(text: str) -> tuple[str, bool | None]:
    """
    Return (ISO local time, summer time flag) for a DSMR timestamp such as 260625105122S.

    The meter sends local time without a zone, so no offset is added; the W/S marker is
    returned separately. Text that is not a valid timestamp is returned unchanged with None.
    """
    text = text.strip()
    if _TIMESTAMP.fullmatch(text):
        try:
            moment = datetime.strptime(text[:12], "%y%m%d%H%M%S")
        except ValueError:
            return text, None
        return moment.isoformat(), text[12] == "S"
    return text, None


def _parse_buffer(groups: List[str]) -> Dict[str, Any] | None:
    """
    Decode an event buffer: (count)(OBIS id)(timestamp)(value*unit)(timestamp)(value*unit)...

    Returns {"obis": id of the value, "entries": [...]}, or None if the groups do not
    have that structure. The entries that are present are returned even if there are
    fewer or more than the count says.
    """
    if len(groups) < 2 or not _OBIS_ID.fullmatch(groups[1].strip()):
        return None
    entries: List[Dict[str, Any]] = []
    for index in range(2, len(groups) - 1, 2):
        timestamp, summer_time = _decode_timestamp(groups[index])
        raw_value = groups[index + 1]
        value_text, _star, unit = raw_value.partition("*")
        try:
            value: Any = float(value_text.strip())
        except ValueError:
            value = value_text.strip()
        entry: Dict[str, Any] = {"timestamp": timestamp, "value": value}
        if summer_time is not None:
            entry["summer_time"] = summer_time
        if unit.strip():
            entry["unit"] = unit.strip()
        entries.append(entry)
    return {"obis": groups[1].strip(), "entries": entries}


def parse_obis_text(text: str) -> Dict[str, Any]:
    """
    Parsing OBIS-text to { code: value } where value is float if possible, else string.
    """
    values: Dict[str, Any] = {}
    units: Dict[str, str] = {}
    buffers: Dict[str, Dict[str, Any]] = {}

    for line in text.splitlines():
        m = _OBIS_LINE.search(line)
        if not m:
            continue

        code, groups_text = m.groups()
        groups = _GROUP.findall(groups_text)
        if not groups[0]:
            continue

        buffer = _parse_buffer(groups)
        if buffer is not None:
            # The first group stays the value of the code (the entry count); the entries
            # are returned separately.
            buffers[code] = buffer

        raw = _select_value_group(groups)

        if "*" in raw:
            val, unit = raw.split("*", 1)
            unit = unit.strip()
            if unit:
                units[code] = unit
        else:
            val, unit = raw, None

        val = val.strip()

        # fix number format
        if "," in val and "." not in val:
            val = val.replace(",", ".")

        if val.isdigit() and len(val) > _MAX_EXACT_DIGITS:
            # An identifier, not a number: a float would drop digits
            values[code] = val
            continue

        try:
            f = float(val)
            values[code] = f
        except ValueError:
            values[code] = val

    if units:
        values["_units"] = units
    if buffers:
        values["_buffers"] = buffers

    return values
