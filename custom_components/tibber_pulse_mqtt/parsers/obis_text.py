import re
from typing import Dict, Any, List

# An OBIS code followed by one or more parenthesised groups, e.g.
# 0-1:24.2.1(261108192009W)(02045.886*m3)
_OBIS_LINE = re.compile(r"(\d+-\d+:\d+\.\d+\.\d+)((?:\([^)]*\))+)")
_GROUP = re.compile(r"\(([^)]*)\)")
# DSMR timestamp: YYMMDDhhmmss followed by W (winter time) or S (summer time).
_TIMESTAMP = re.compile(r"\d{12}[WS]")
# Longest run of digits that a float holds exactly
_MAX_EXACT_DIGITS = 15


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


def parse_obis_text(text: str) -> Dict[str, Any]:
    """
    Parsing OBIS-text to { code: value } where value is float if possible, else string.
    """
    values: Dict[str, Any] = {}
    units: Dict[str, str] = {}

    for line in text.splitlines():
        m = _OBIS_LINE.search(line)
        if not m:
            continue

        code, groups_text = m.groups()
        groups = _GROUP.findall(groups_text)
        if not groups[0]:
            continue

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

    return values
